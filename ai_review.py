"""Offline, advisory-only multi-module desk review for ProSignals research.

Market candidates are supplied by the existing scanner. This module adds offline
review roles, a deterministic risk gate, a deterministic Desk Lead, and structured
audit records. It has no broker, order, Telegram, or live-LLM connections.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import math
from types import MappingProxyType
from typing import Any, Callable, Mapping

ASSESSMENTS = {"bullish", "bearish", "neutral", "unknown"}
AGENT_ROLES = ("strategy", "news", "bull_case", "skeptic")
DESK_MODULES = ("market_scanner", "news", "strategy", "bull_case", "risk", "skeptic", "desk_lead")
VERIFIED_NEWS_STATES = {"VERIFIED", "CLEAR", "CHECKED"}
TIMEFRAME_MAX_AGE_SECONDS = {
    "M1": 120, "M5": 900, "M15": 2700, "M30": 5400,
    "H1": 10800, "H4": 43200, "D1": 172800,
}
MAX_RISK_PCT = 3.0
BASELINE_RR = 2.0
DAILY_LOSS_LIMIT = 6.0
_logger = logging.getLogger("prosignals.ai_review")


def _parse_time(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp must be ISO-8601 text")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _is_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError):
        return False


def _is_json_value(value: Any) -> bool:
    """Accept strict JSON values only; reject tuples, custom objects, and NaN/Inf."""
    if value is None or isinstance(value, (str, bool, int)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, Mapping):
        return all(isinstance(key, str) and _is_json_value(item)
                   for key, item in value.items())
    return False


def snapshot_fingerprint(snapshot: Mapping[str, Any]) -> str:
    """Stable fingerprint for a strict-JSON decision snapshot, excluding its supplied ID."""
    if not isinstance(snapshot, Mapping) or not _is_json_value(snapshot):
        raise ValueError("snapshot must contain strict JSON values only")
    payload = {k: v for k, v in snapshot.items() if k != "snapshot_id"}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, tuple):
        return tuple(_freeze(v) for v in value)
    return value


def validate_snapshot(snapshot: Mapping[str, Any], now: str | None = None) -> list[str]:
    errors: list[str] = []
    if not isinstance(snapshot, Mapping):
        return ["snapshot must be an object"]
    if not _is_json_value(snapshot):
        errors.append("snapshot must contain strict JSON values only")
    required = ("instrument", "timeframe", "decision_timestamp", "market_data_timestamp",
                "candidate", "risk_context", "news_context")
    for key in required:
        if key not in snapshot:
            errors.append(f"missing field: {key}")
    if any(error.startswith("missing field: ") for error in errors):
        return errors

    try:
        decision = _parse_time(snapshot["decision_timestamp"])
        market_time = _parse_time(snapshot["market_data_timestamp"])
        current = _parse_time(now) if now else datetime.now(timezone.utc)
        if market_time > decision:
            errors.append("market data timestamp is after decision timestamp")
        if decision > current:
            errors.append("decision timestamp is in the future")
        tf = str(snapshot["timeframe"]).upper()
        max_age = snapshot.get("market_data_max_age_seconds", TIMEFRAME_MAX_AGE_SECONDS.get(tf))
        if not _is_number(max_age) or max_age <= 0:
            errors.append("market-data freshness threshold is unknown or invalid")
        elif (decision - market_time).total_seconds() > max_age:
            errors.append("market data is stale at decision timestamp")
        candidate = snapshot["candidate"]
        risk = snapshot["risk_context"]
        news = snapshot["news_context"]
        if not isinstance(candidate, Mapping):
            errors.append("candidate must be an object")
        if not isinstance(risk, Mapping):
            errors.append("risk_context must be an object")
        if not isinstance(news, Mapping):
            errors.append("news_context must be an object; unavailable news must be explicit")
        if isinstance(candidate, Mapping) and "timestamp" in candidate:
            if _parse_time(candidate["timestamp"]) > decision:
                errors.append("candidate timestamp is after decision timestamp")
        if isinstance(news, Mapping):
            status = str(news.get("status", "UNKNOWN")).upper()
            if status not in VERIFIED_NEWS_STATES:
                errors.append("news/event context status is unknown or unverified")
            else:
                source_time = news.get("source_timestamp")
                max_news_age = news.get("max_age_seconds", 3600)
                if not source_time:
                    errors.append("verified news context missing source timestamp")
                if not _is_number(max_news_age) or max_news_age <= 0:
                    errors.append("news freshness threshold is invalid")
                if source_time:
                    source_dt = _parse_time(source_time)
                    if source_dt > decision:
                        errors.append("news source timestamp is after decision timestamp")
                    elif _is_number(max_news_age) and max_news_age > 0 and (decision - source_dt).total_seconds() > max_news_age:
                        errors.append("news/event data is stale")
            events = news.get("events")
            if not isinstance(events, list):
                errors.append("news/event context events must be a list")
            else:
                for index, event in enumerate(events):
                    if not isinstance(event, Mapping):
                        errors.append(f"news/event context event {index} must be an object")
                        continue
                    for field in ("source_timestamp", "published_at", "retrieved_at"):
                        value = event.get(field)
                        if value is None:
                            continue
                        event_dt = _parse_time(value)
                        if event_dt > decision:
                            errors.append(f"news/event {index} {field} is after decision timestamp")
                        elif field in ("source_timestamp", "published_at") and _is_number(max_news_age) and max_news_age > 0 and (decision - event_dt).total_seconds() > max_news_age:
                            errors.append(f"news/event {index} {field} is stale")
        if isinstance(risk, Mapping):
            for key in ("gate_pass", "spread_pass", "margin_pass", "minimum_lot_feasible"):
                if key not in risk or not isinstance(risk.get(key), bool):
                    errors.append(f"risk_context missing/invalid boolean: {key}")
            for key in ("equity", "risk_pct", "daily_realized_pnl"):
                if key not in risk or not _is_number(risk.get(key)):
                    errors.append(f"risk_context missing/invalid number: {key}")
    except (ValueError, TypeError, OverflowError) as exc:
        errors.append(str(exc))

    supplied_id = snapshot.get("snapshot_id")
    if supplied_id and supplied_id != snapshot_fingerprint(snapshot):
        errors.append("snapshot fingerprint mismatch")
    return errors


def validate_agent_output(output: Mapping[str, Any], expected_role: str,
                         snapshot_id: str, decision_timestamp: str,
                         now: str | None = None) -> list[str]:
    errors: list[str] = []
    required = ("agent", "snapshot_id", "timestamp", "assessment", "evidence", "risks",
                "invalidation", "missing_data", "confidence", "recommendation",
                "recommendation_conditions")
    allowed_fields = set(required)
    for key in output:
        if not isinstance(key, str) or key not in allowed_fields:
            errors.append(f"unexpected output field: {key!r}")
    for key in required:
        if key not in output:
            errors.append(f"missing output field: {key}")
    if errors:
        return errors
    if not isinstance(output["agent"], str) or not output["agent"]:
        errors.append("agent must be non-empty text")
    elif output["agent"] != expected_role:
        errors.append("agent role mismatch")
    if not isinstance(output["snapshot_id"], str) or not output["snapshot_id"]:
        errors.append("snapshot_id must be non-empty text")
    elif output["snapshot_id"] != snapshot_id:
        errors.append("snapshot ID mismatch")
    if not isinstance(output["assessment"], str) or output["assessment"] not in ASSESSMENTS:
        errors.append("invalid assessment")
    for field in ("evidence", "risks", "missing_data", "recommendation_conditions"):
        if not isinstance(output[field], list):
            errors.append(f"{field} must be a list")
        else:
            for index, item in enumerate(output[field]):
                if field in ("missing_data", "recommendation_conditions"):
                    if not isinstance(item, str):
                        errors.append(f"{field}[{index}] must be text")
                elif not isinstance(item, (str, Mapping)):
                    errors.append(f"{field}[{index}] must be text or object")
                if not _is_json_value(item):
                    errors.append(f"{field}[{index}] must be strict JSON")
    for field in ("invalidation", "recommendation", "confidence"):
        if not isinstance(output[field], str) or not output[field].strip():
            errors.append(f"{field} must be non-empty text")
    if not _is_json_value(output):
        errors.append("agent output must contain strict JSON values only")
    try:
        stamp = _parse_time(output["timestamp"])
        decision = _parse_time(decision_timestamp)
        current = _parse_time(now) if now else datetime.now(timezone.utc)
        if stamp > decision:
            errors.append("agent output timestamp is after decision timestamp")
        if stamp > current:
            errors.append("agent output timestamp is in the future")
    except (ValueError, TypeError) as exc:
        errors.append(str(exc))
    return errors


def validate_desk_lead_output(output: Mapping[str, Any], snapshot_id: str,
                              decision_timestamp: str, now: str | None = None) -> list[str]:
    """Validate deterministic Desk Lead output independently; reject schema drift."""
    required = {"agent", "snapshot_id", "timestamp", "assessment", "evidence",
                "risks", "invalidation", "missing_data", "confidence",
                "recommendation", "recommendation_conditions", "preserved_dissent",
                "hard_gate_blocked", "validation_errors", "module_assessments"}
    errors: list[str] = []
    if not isinstance(output, Mapping):
        return ["Desk Lead output must be an object"]
    for key in output:
        if key not in required:
            errors.append(f"Desk Lead unexpected field: {key!r}")
    for key in required:
        if key not in output:
            errors.append(f"Desk Lead missing field: {key}")
    if errors:
        return errors
    if output["agent"] != "desk_lead":
        errors.append("Desk Lead role mismatch")
    if output["snapshot_id"] != snapshot_id:
        errors.append("Desk Lead snapshot ID mismatch")
    if not isinstance(output["assessment"], str) or output["assessment"] not in ASSESSMENTS:
        errors.append("Desk Lead assessment invalid")
    for field in ("invalidation", "confidence"):
        if not isinstance(output[field], str) or not output[field].strip():
            errors.append(f"Desk Lead {field} must be non-empty text")
    if not isinstance(output["hard_gate_blocked"], bool):
        errors.append("Desk Lead hard_gate_blocked must be boolean")
    for field in ("evidence", "risks", "missing_data", "recommendation_conditions"):
        if not isinstance(output[field], list) or not _is_json_value(output[field]):
            errors.append(f"Desk Lead {field} must be a strict JSON list")
        elif field in ("evidence", "risks") and any(
                not isinstance(item, (str, Mapping)) for item in output[field]):
            errors.append(f"Desk Lead {field} entries must be text or objects")
    for field in ("missing_data", "recommendation_conditions"):
        if isinstance(output[field], list) and not all(
                isinstance(item, str) and item.strip() for item in output[field]):
            errors.append(f"Desk Lead {field} must contain non-empty text items")
    for field in ("preserved_dissent", "validation_errors"):
        if not isinstance(output[field], list) or not all(
                isinstance(item, str) and item.strip() for item in output[field]):
            errors.append(f"Desk Lead {field} must contain non-empty text items")
    assessments = output["module_assessments"]
    if not isinstance(assessments, Mapping):
        errors.append("Desk Lead module_assessments must be an object")
    else:
        expected_modules = {"strategy", "bull_case", "skeptic", "news", "risk", "market_scanner"}
        if set(assessments) != expected_modules:
            errors.append("Desk Lead module_assessments keys mismatch")
        if any(not isinstance(value, str) or value not in ASSESSMENTS for value in assessments.values()):
            errors.append("Desk Lead module assessment invalid")
    recommendation = output["recommendation"]
    allowed_recommendations = {"BUY_CANDIDATE", "SELL_CANDIDATE", "WAIT", "ABSTAIN"}
    if not isinstance(recommendation, str):
        errors.append("Desk Lead recommendation must be text")
    elif recommendation not in allowed_recommendations:
        errors.append("Desk Lead recommendation invalid")
    elif output["hard_gate_blocked"] and recommendation in {"BUY_CANDIDATE", "SELL_CANDIDATE"}:
        errors.append("Desk Lead cannot recommend a candidate when hard risk gate is blocked")
    try:
        stamp = _parse_time(output["timestamp"])
        decision = _parse_time(decision_timestamp)
        current = _parse_time(now) if now else datetime.now(timezone.utc)
        if stamp > decision:
            errors.append("Desk Lead timestamp is after decision timestamp")
        if stamp > current:
            errors.append("Desk Lead timestamp is in the future")
    except (ValueError, TypeError) as exc:
        errors.append(str(exc))
    if not _is_json_value(output):
        errors.append("Desk Lead output must contain strict JSON values only")
    return errors


@dataclass(frozen=True)
class ReviewResult:
    snapshot_id: str
    status: str
    verdict: str
    agent_outputs: dict[str, dict[str, Any]]
    dissent: tuple[str, ...]
    hard_gate_blocked: bool
    validation_errors: tuple[str, ...]
    module_outputs: dict[str, dict[str, Any]]
    audit_log: tuple[dict[str, Any], ...]


Agent = Callable[[Mapping[str, Any], str], Mapping[str, Any]]


def _structured(role: str, sid: str, stamp: str, assessment: str,
               evidence: list[Any] | None = None, risks: list[Any] | None = None,
               invalidation: str = "", missing_data: list[Any] | None = None,
               confidence: str = "uncalibrated",
               recommendation: str = "advisory only",
               conditions: list[Any] | None = None,
               extra: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {
        "agent": role, "snapshot_id": sid, "timestamp": stamp,
        "assessment": assessment, "evidence": evidence or [], "risks": risks or [],
        "invalidation": invalidation, "missing_data": missing_data or [],
        "confidence": confidence, "recommendation": recommendation,
        "recommendation_conditions": conditions or [],
    }
    if extra:
        out.update(extra)
    return out


def _market_scanner(snapshot: Mapping[str, Any], sid: str) -> dict[str, Any]:
    candidate = snapshot.get("candidate", {})
    side = str(candidate.get("side", "")).upper() if isinstance(candidate, Mapping) else ""
    assessment = {"BUY": "bullish", "SELL": "bearish"}.get(side, "unknown")
    return _structured("market_scanner", sid, snapshot.get("decision_timestamp", ""),
        assessment, evidence=[{"source": "existing_candidate", "side": side}],
        recommendation="candidate supplied by deterministic scanner" if assessment != "unknown" else "WAIT",
        conditions=["scanner is the source of candidate signals; no signal is invented here"])


def _risk_gate(snapshot: Mapping[str, Any], external_pass: bool, sid: str) -> tuple[dict[str, Any], list[str]]:
    risk = snapshot.get("risk_context", {})
    candidate = snapshot.get("candidate", {})
    reasons: list[str] = []
    metrics: dict[str, Any] = {}
    if not isinstance(risk, Mapping):
        risk = {}
    if not isinstance(candidate, Mapping):
        candidate = {}
    if external_pass is not True:
        reasons.append("external deterministic risk gates failed")
    if risk.get("gate_pass") is not True:
        reasons.append("aggregate risk gate not passed")
    for key in ("spread_pass", "margin_pass", "minimum_lot_feasible"):
        if risk.get(key) is not True:
            reasons.append(f"{key} hard gate failed or unknown")
    equity = risk.get("equity")
    risk_pct = risk.get("risk_pct")
    daily_pnl = risk.get("daily_realized_pnl")
    if not _is_number(equity) or equity <= 0:
        reasons.append("equity unknown or invalid")
    if not _is_number(risk_pct) or risk_pct <= 0:
        reasons.append("risk percentage unknown or invalid")
    elif risk_pct > MAX_RISK_PCT:
        reasons.append(f"planned risk exceeds {MAX_RISK_PCT:.1f}% maximum")
    if not _is_number(daily_pnl):
        reasons.append("daily realized P&L unknown")
    elif daily_pnl <= -DAILY_LOSS_LIMIT:
        reasons.append(f"daily realized loss halt reached ({DAILY_LOSS_LIMIT:.2f})")
    risk_amount = risk.get("risk_amount")
    if risk_amount is not None:
        if not _is_number(risk_amount) or risk_amount <= 0:
            reasons.append("risk amount unknown or invalid")
        elif _is_number(equity) and risk_amount > equity * MAX_RISK_PCT / 100.0:
            reasons.append("risk amount exceeds 3% equity cap")
        elif _is_number(equity) and _is_number(risk_pct):
            expected_amount = equity * risk_pct / 100.0
            tolerance = max(0.01, expected_amount * 0.01)
            if abs(risk_amount - expected_amount) > tolerance:
                reasons.append("risk amount does not match equity and risk percentage")
    if _is_number(equity) and _is_number(risk_pct):
        calculated_risk = equity * risk_pct / 100.0
        metrics["calculated_risk_amount"] = calculated_risk
    side = str(candidate.get("side", "")).upper()
    entry, stop, target = candidate.get("entry"), candidate.get("stop"), candidate.get("target")
    if side not in {"BUY", "SELL"} or not all(_is_number(v) for v in (entry, stop, target)):
        reasons.append("candidate side/entry/stop/target unknown or invalid")
    else:
        if side == "BUY":
            stop_distance, target_distance = entry - stop, target - entry
            if not (stop < entry < target):
                reasons.append("BUY prices do not satisfy stop < entry < target")
        else:
            stop_distance, target_distance = stop - entry, entry - target
            if not (target < entry < stop):
                reasons.append("SELL prices do not satisfy target < entry < stop")
        if stop_distance <= 0 or target_distance <= 0:
            reasons.append("candidate stop/target distances must be positive")
        else:
            rr = target_distance / stop_distance
            metrics["risk_reward"] = rr
            if rr + 1e-12 < BASELINE_RR:
                reasons.append(f"risk/reward below {BASELINE_RR:.1f}R baseline")
    blocked = bool(reasons)
    output = _structured("risk", sid,
        snapshot.get("decision_timestamp", ""), "unknown" if blocked else "neutral",
        evidence=[{"source": "risk_context", "gate_pass": risk.get("gate_pass")}],
        risks=reasons, recommendation="BLOCK" if blocked else "PASS",
        conditions=["deterministic risk gate is authoritative; agents cannot override"],
        extra={"hard_gate_blocked": blocked, "risk_metrics": metrics,
               "daily_loss_limit_usd": DAILY_LOSS_LIMIT, "max_risk_pct": MAX_RISK_PCT})
    return output, reasons


def _desk_lead(snapshot: Mapping[str, Any], sid: str, stamp: str, verdict: str,
               dissent: list[str], errors: list[str], hard_block: bool,
               module_outputs: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    assessments = {role: module_outputs.get(role, {}).get("assessment", "unknown")
                   for role in ("strategy", "bull_case", "skeptic", "news", "risk", "market_scanner")}
    conditions: list[str] = []
    for role in ("strategy", "bull_case", "skeptic", "news"):
        out = module_outputs.get(role, {})
        conditions.extend(str(x) for x in out.get("recommendation_conditions", []))
        conditions.extend(f"{role} risk: {x}" for x in out.get("risks", []))
    conditions.extend(errors)
    return _structured("desk_lead", sid, stamp,
        {"BUY_CANDIDATE": "bullish", "SELL_CANDIDATE": "bearish",
         "WAIT": "neutral", "ABSTAIN": "unknown"}.get(verdict, "unknown"),
        evidence=[{"module": role, "assessment": value} for role, value in assessments.items()],
        risks=dissent, recommendation=verdict,
        conditions=conditions, invalidation="candidate invalidation remains defined by the strategy and scanner",
        extra={"preserved_dissent": list(dissent), "hard_gate_blocked": hard_block,
               "validation_errors": list(errors), "module_assessments": assessments})


def _finish(snapshot: Mapping[str, Any], sid: str, status: str, verdict: str,
            agents: dict[str, dict[str, Any]], dissent: list[str], hard_block: bool,
            errors: list[str], modules: dict[str, dict[str, Any]], now: str | None) -> ReviewResult:
    try:
        evaluated_at = _iso(_parse_time(now)) if now else _iso(datetime.now(timezone.utc))
    except (ValueError, TypeError):
        evaluated_at = _iso(datetime.now(timezone.utc))
    event = {"event": "desk_review", "snapshot_id": sid, "evaluated_at": evaluated_at,
              "status": status, "verdict": verdict, "hard_gate_blocked": hard_block,
              "modules_present": [role for role in DESK_MODULES if role in modules],
              "dissent": list(dissent), "validation_errors": list(errors)}
    _logger.info(json.dumps(event, sort_keys=True, separators=(",", ":")))
    return ReviewResult(sid, status, verdict, agents, tuple(dissent), hard_block,
                       tuple(errors), modules, (event,))


def run_review(snapshot: Mapping[str, Any], agents: Mapping[str, Agent],
              hard_gates_pass: bool, now: str | None = None) -> ReviewResult:
    """Run injected offline/mock advisory agents and deterministic hard gates."""
    if not isinstance(snapshot, Mapping):
        snapshot = {}
        snapshot_errors = ["snapshot must be an object"]
    else:
        snapshot_errors = validate_snapshot(snapshot, now=now)
    try:
        sid = snapshot_fingerprint(snapshot)
    except ValueError:
        sid = "invalid-snapshot"
    stamp = snapshot.get("decision_timestamp", "")
    scanner = _market_scanner(snapshot, sid)
    risk_output, risk_errors = _risk_gate(snapshot, hard_gates_pass, sid)
    modules: dict[str, dict[str, Any]] = {
        "market_scanner": scanner, "risk": risk_output,
    }
    dissent: list[str] = []
    errors: list[str] = []
    if snapshot_errors:
        errors.extend(snapshot_errors)
        dissent.extend(snapshot_errors)
        if risk_errors:
            errors.extend(risk_errors)
            dissent.extend(f"risk gate: {reason}" for reason in risk_errors)
        lead = _desk_lead(snapshot, sid, stamp, "ABSTAIN", dissent,
                           errors, bool(risk_errors), modules)
        lead_errors = validate_desk_lead_output(lead, sid, stamp, now=now)
        if lead_errors:
            errors.extend(f"desk_lead: {item}" for item in lead_errors)
            dissent.extend(f"desk_lead: {item}" for item in lead_errors)
            lead = _desk_lead(snapshot, sid, stamp, "ABSTAIN", dissent,
                              errors, bool(risk_errors), modules)
        modules["desk_lead"] = lead
        return _finish(snapshot, sid, "ABSTAIN", "WAIT", {}, dissent,
                       bool(risk_errors), errors, modules, now)

    frozen_snapshot = _freeze(snapshot)
    outputs: dict[str, dict[str, Any]] = {}
    for role in AGENT_ROLES:
        agent = agents.get(role)
        if agent is None:
            errors.append(f"{role}: agent not configured")
            continue
        try:
            raw = dict(agent(frozen_snapshot, sid))
            problems = validate_agent_output(raw, role, sid, stamp, now=now)
            if problems:
                errors.extend(f"{role}: {problem}" for problem in problems)
                continue
            outputs[role] = raw
            modules[role] = raw
        except Exception as exc:
            errors.append(f"{role}: agent failed ({type(exc).__name__})")

    modules["risk"] = risk_output
    if risk_errors:
        errors.extend(risk_errors)
        dissent.extend(f"risk gate: {reason}" for reason in risk_errors)
    for role, output in outputs.items():
        if output.get("missing_data"):
            missing = ", ".join(str(x) for x in output["missing_data"])
            errors.append(f"{role}: missing data ({missing})")
            dissent.append(f"{role} abstained on missing data: {missing}")
    if outputs.get("news", {}).get("assessment") == "unknown":
        errors.append("news analyst assessment is unknown")
        dissent.append("news analyst assessment is unknown")

    side = str(snapshot["candidate"].get("side", "")).upper()
    expected = {"BUY": "bullish", "SELL": "bearish"}.get(side, "unknown")
    strategy = outputs.get("strategy", {}).get("assessment", "unknown")
    bull_case = outputs.get("bull_case", {}).get("assessment", "unknown")
    skeptic = outputs.get("skeptic", {}).get("assessment", "unknown")
    if strategy != expected:
        dissent.append("strategy assessment does not align with scanner candidate")
    if bull_case != expected:
        dissent.append("Bull Case did not substantiate the scanner candidate direction")
    if strategy != bull_case:
        dissent.append("strategy and Bull Case disagree")
    if (strategy == "bullish" and skeptic == "bearish") or (strategy == "bearish" and skeptic == "bullish"):
        dissent.append("strategy and skeptic conflict")
    if not outputs or len(outputs) != len(AGENT_ROLES):
        errors.append("one or more advisory roles missing or invalid")
    hard_block = bool(risk_errors)
    blocked = bool(errors or hard_block or dissent)
    verdict = "WAIT"
    if not blocked and expected == "bullish":
        verdict = "BUY_CANDIDATE"
    elif not blocked and expected == "bearish":
        verdict = "SELL_CANDIDATE"
    status = "ABSTAIN" if errors or hard_block else "COMPLETE"
    lead = _desk_lead(snapshot, sid, stamp, verdict, dissent, errors,
                       hard_block, modules)
    lead_errors = validate_desk_lead_output(lead, sid, stamp, now=now)
    if lead_errors:
        errors.extend(f"desk_lead: {item}" for item in lead_errors)
        dissent.extend(f"desk_lead: {item}" for item in lead_errors)
        status, verdict = "ABSTAIN", "WAIT"
        lead = _desk_lead(snapshot, sid, stamp, "ABSTAIN", dissent, errors,
                          hard_block, modules)
        second_pass = validate_desk_lead_output(lead, sid, stamp, now=now)
        if second_pass:
            errors.extend(f"desk_lead: {item}" for item in second_pass)
    modules["desk_lead"] = lead
    return _finish(snapshot, sid, status, verdict, outputs, dissent, hard_block,
                   errors, modules, now)
