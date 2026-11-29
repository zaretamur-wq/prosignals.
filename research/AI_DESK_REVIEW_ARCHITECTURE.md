# ProSignals Multi-Agent Trade Review — Research Design

Status: Offline advisory harness implemented; no live trading or production signal changes.
Target branch: `development/shared-backtesting-risk`
Purpose: Evaluate whether structured review improves signal quality, risk-adjusted outcomes, and decision discipline compared with the deterministic signal engine.

## Design principle
Reviewers provide independent evidence and challenge, not votes that manufacture confidence. The existing deterministic scanner supplies candidate setups. Deterministic risk gates are authoritative. Review modules must never override risk gates, invent market data, or place orders.

## Seven modules
1. **Market/Setup Scanner (existing engine):** supplies candidate side, score, entry, stop, target, timeframe, indicator/structure reasons, and timestamp. The review harness consumes it; it does not generate new signals.
2. **News & Event Analyst:** checks supplied news/calendar context and reports event risk. Missing, unknown, future-dated, or stale context causes abstention; it is never treated as clear.
3. **Strategy Analyst:** reviews trend, structure, session context, momentum, and setup-rule alignment using only frozen input fields.
4. **Bull Case:** articulates strongest evidence supporting the candidate and what must hold.
5. **Skeptic:** challenges the thesis, highlights invalidation, traps, and missing confirmation.
6. **Risk Analyst (deterministic hard gate):** validates aggregate gates, equity/risk percentage, the 3% cap, $6 daily realized-loss halt, baseline 2R reward/risk, spread, margin, and minimum-lot feasibility. Advisory reviewers cannot override it.
7. **Desk Lead / Synthesizer (deterministic):** combines module assessments, preserves dissent, records validation errors, and emits informational `BUY_CANDIDATE`, `SELL_CANDIDATE`, or `WAIT`. It is not an execution trigger.

## Implemented offline contract
`ai_review.py` currently uses four injected offline/mock reviewers (News, Strategy, Bull Case, Skeptic), plus deterministic Scanner, Risk, and Desk Lead outputs. It is not connected to live LLM APIs.

Each reviewer output requires:
- `agent`, `snapshot_id`, and an ISO-8601 `timestamp` no later than the frozen decision time
- `assessment` (bullish/bearish/neutral/unknown), `evidence[]), `risks[]), `invalidation`, `missing_data[])
- qualitative `confidence`, `recommendation`, and `recommendation_conditions[])

Snapshot fingerprints exclude only the supplied `snapshot_id`; reviewers receive a recursively frozen snapshot. Market/news freshness and future timestamps are checked. Invalid inputs/outputs, missing modules, unknown news, and risk-gate failures fail closed. Dissent and validation errors are returned and emitted as structured audit events.

## Hard gates (non-negotiable)
- No look-ahead: all inputs must be available at the decision timestamp; signals occur after candle close and simulated execution uses the next bar/open per existing backtest convention.
- No reviewer can bypass daily loss halt, maximum risk, sizing, spread, margin, minimum-lot, news-block, or instrument validation gates.
- Missing/stale/contradictory data yields `WAIT`/abstention; unknown news is not `CLEAR`.
- Same-bar stop/target ambiguity follows conservative existing backtest assumptions.
- Modules do not place, modify, or close live orders. Research/demo only.
- Store snapshot ID, raw structured outputs, and configured provider/model/prompt versions for audit; avoid secrets in logs.

## Evaluation plan
Run chronological, leakage-safe comparison on identical candidate trades and frozen inputs:
A. Deterministic baseline.
B. Baseline with advisory review.
C. Any predeclared agent filter only after evidence justifies testing it.

Report trade count, win rate, net expectancy after realistic spread/slippage/commission, profit factor, max drawdown, risk-adjusted metrics, missed winners, avoided losers, false blocks, latency, cost, and breakdowns by symbol/session/regime. Use chronological train/calibration/holdout splits; preserve the holdout until criteria are frozen. Include abstentions, disagreements, and reviewer outages.

## Implementation phases
1. **Offline harness:** implemented with schema, frozen snapshot, timestamp/freshness validation, deterministic risk gate, deterministic Desk Lead, dissent, audit event, and regression tests.
2. **Advisory replay integration:** next; analyze historical candidate snapshots without changing alerts or trade eligibility.
3. **Historical replay comparison:** compare baseline/advisory variants on identical chronological, cost-inclusive inputs, including failures and abstentions.
4. **Paper/shadow mode:** only after replay validation; log side-by-side reviews without execution.
5. **Promotion gate:** require repeatable cost-inclusive out-of-sample improvement and operational tests before considering signal-filter influence. Keep live/production isolated.

## Harness test coverage
- Structured-output and snapshot fingerprint checks
- Frozen-snapshot mutation rejection
- Future and stale market/news/candidate/agent timestamps
- Unknown news and missing inputs abstain
- Risk cap, daily loss halt, 2R, spread, margin, and minimum-lot gates
- Reviewer exceptions, snapshot mismatches, strategy/skeptic conflict, Bull Case disagreement, and structured Desk Lead/audit output

## Next technical task
Integrate the offline reviewers with historical candidate snapshots and implement a baseline-versus-advisory replay using identical chronological data and realistic costs. Do not claim LLM API connectivity or profitability improvement without evidence.
