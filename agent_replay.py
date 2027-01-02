"""Chronological, cost-inclusive comparison of scanner baseline vs advisory desk.

The outcome ledger is deliberately separate from decision snapshots: reviewers
receive only point-in-time snapshots, never realized outcomes. This module is
research-only and does not place or prepare orders.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import math
from time import perf_counter
from typing import Any, Callable, Iterable, Mapping

from ai_review import AGENT_ROLES, run_review


def _timestamp(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp must be ISO-8601 text")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed


def _metrics(pnls: list[float], starting_capital: float,
             costs: list[float] | None = None) -> dict[str, Any]:
    equity = float(starting_capital)
    peak = equity
    max_drawdown = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)
    gains = sum(p for p in pnls if p > 0)
    losses = -sum(p for p in pnls if p < 0)
    cost_values = costs or []
    return {
        "trade_count": len(pnls),
        "total_cost": sum(cost_values),
        "mean_cost_per_trade": sum(cost_values) / len(cost_values) if cost_values else None,
        "win_rate": sum(p > 0 for p in pnls) / len(pnls) if pnls else None,
        "net_pnl": sum(pnls),
        "net_expectancy": sum(pnls) / len(pnls) if pnls else None,
        "profit_factor": gains / losses if losses else None,
        "no_gross_losses": losses == 0,
        "max_drawdown_pct": 100 * max_drawdown,
        "ending_equity": equity,
    }


def compare_replay(
    snapshots: Iterable[Mapping[str, Any]],
    outcome_ledger: Iterable[Mapping[str, Any]],
    agents: Mapping[str, Callable],
    *,
    starting_capital: float = 100.0,
    hard_gates_pass: bool = True,
    daily_loss_limit: float = 6.0,
    daily_loss_timezone: str = "UTC",
    replay_now: str | None = None,
) -> dict[str, Any]:
    """Compare scanner baseline with desk-filtered candidates on identical rows.

    Each outcome-ledger row must contain gross_pnl and total_cost in account
    currency. Costs are subtracted once. The ledger is never passed to agents.
    Rows must be pre-aligned to snapshots and ordered chronologically.
    """
    if (isinstance(starting_capital, bool) or not isinstance(starting_capital, (int, float))
            or not math.isfinite(starting_capital) or starting_capital <= 0):
        raise ValueError("starting_capital must be finite and positive")
    if not isinstance(hard_gates_pass, bool):
        raise ValueError("hard_gates_pass must be boolean")
    if (isinstance(daily_loss_limit, bool) or not isinstance(daily_loss_limit, (int, float))
            or not math.isfinite(daily_loss_limit) or daily_loss_limit <= 0):
        raise ValueError("daily_loss_limit must be finite and positive")
    if not isinstance(agents, Mapping) or set(agents) != set(AGENT_ROLES):
        raise ValueError("all advisory roles must be supplied exactly once")
    if any(not callable(agents[role]) for role in AGENT_ROLES):
        raise ValueError("every advisory role must be callable")
    if not isinstance(daily_loss_timezone, str) or not daily_loss_timezone.strip():
        raise ValueError("daily_loss_timezone must be a valid IANA timezone")
    try:
        loss_timezone = ZoneInfo(daily_loss_timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("daily_loss_timezone must be a valid IANA timezone") from None
    # Keep the validation clock independent from each candidate's decision time.
    # A caller replaying historical data may provide a fixed, timezone-aware cutoff.
    replay_cutoff = _timestamp(replay_now) if replay_now is not None else datetime.now(timezone.utc)
    replay_cutoff_iso = replay_cutoff.isoformat().replace("+00:00", "Z")
    decisions = list(snapshots)
    outcomes = list(outcome_ledger)
    if len(decisions) != len(outcomes):
        raise ValueError("snapshot and outcome-ledger lengths differ")

    baseline: list[float] = []
    baseline_costs: list[float] = []
    reviewed: list[float] = []
    reviewed_costs: list[float] = []
    avoided_losers = missed_winners = false_blocks = 0
    latencies: list[float] = []
    abstentions = 0
    previous = None
    active_day = None
    baseline_daily_pnl = 0.0
    advisory_daily_pnl = 0.0
    baseline_halted = False
    advisory_halted = False
    baseline_daily_halt_skips = 0
    advisory_daily_halt_skips = 0

    for index, (snapshot, outcome) in enumerate(zip(decisions, outcomes)):
        if not isinstance(snapshot, Mapping) or not isinstance(outcome, Mapping):
            raise ValueError(f"row {index} must contain objects")
        stamp = _timestamp(snapshot.get("decision_timestamp"))
        if previous is not None and stamp <= previous:
            raise ValueError("snapshots must be strictly chronological")
        if stamp > replay_cutoff:
            raise ValueError(f"snapshot row {index} decision timestamp is after replay validation clock")
        previous = stamp
        outcome_stamp = _timestamp(outcome.get("decision_timestamp"))
        if outcome_stamp != stamp:
            raise ValueError(
                f"outcome row {index} timestamp does not match snapshot decision_timestamp"
            )
        gross, cost = outcome.get("gross_pnl"), outcome.get("total_cost")
        if (isinstance(gross, bool) or not isinstance(gross, (int, float))
                or isinstance(cost, bool) or not isinstance(cost, (int, float))
                or not all(math.isfinite(x) for x in (gross, cost))
                or cost < 0):
            raise ValueError(f"outcome row {index} has invalid gross_pnl/total_cost")
        # Daily loss accounting uses an explicit IANA trading-day timezone.
        # UTC remains the default; callers can select the broker's calendar zone.
        day = stamp.astimezone(loss_timezone).date()
        if day != active_day:
            active_day = day
            baseline_daily_pnl = advisory_daily_pnl = 0.0
            baseline_halted = advisory_halted = False
        net = float(gross) - float(cost)

        if baseline_halted:
            baseline_daily_halt_skips += 1
        else:
            baseline.append(net)
            baseline_costs.append(float(cost))
            baseline_daily_pnl += net
            if baseline_daily_pnl <= -float(daily_loss_limit):
                baseline_halted = True

        started = perf_counter()
        result = run_review(snapshot, agents, hard_gates_pass, now=replay_cutoff_iso)
        latencies.append((perf_counter() - started) * 1000)
        accepted = result.status == "COMPLETE" and result.verdict in {
            "BUY_CANDIDATE", "SELL_CANDIDATE"
        } and not result.hard_gate_blocked
        if result.status == "ABSTAIN":
            abstentions += 1
        if advisory_halted:
            advisory_daily_halt_skips += 1
        elif accepted:
            reviewed.append(net)
            reviewed_costs.append(float(cost))
            advisory_daily_pnl += net
            if advisory_daily_pnl <= -float(daily_loss_limit):
                advisory_halted = True
        elif net < 0:
            avoided_losers += 1
        elif net > 0:
            missed_winners += 1
            false_blocks += 1

    return {
        "status": "RESEARCH_ONLY",
        "rows": len(decisions),
        "baseline": _metrics(baseline, starting_capital, baseline_costs),
        "advisory": _metrics(reviewed, starting_capital, reviewed_costs),
        "avoided_losers": avoided_losers,
        "missed_winners": missed_winners,
        "false_blocks": false_blocks,
        "abstentions": abstentions,
        "daily_loss_limit": float(daily_loss_limit),
        "daily_loss_timezone": daily_loss_timezone,
        "baseline_daily_halt_skips": baseline_daily_halt_skips,
        "advisory_daily_halt_skips": advisory_daily_halt_skips,
        "review_latency_ms_mean": sum(latencies) / len(latencies) if latencies else None,
        "review_latency_ms_max": max(latencies) if latencies else None,
        "cost_model": "per-row total_cost subtracted once from gross_pnl",
        "limitations": [
            "Outcome ledger is assumed independently generated by a cost-inclusive execution simulator.",
            "One aligned candidate per row; overlapping position and portfolio constraints are not simulated here.",
            "Latency measures local advisory harness execution, not remote LLM latency.",
            "No profitability claim or live execution is implied.",
        ],
    }
