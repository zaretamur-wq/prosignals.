import unittest
import math
from ai_review import (AGENT_ROLES, DESK_MODULES, run_review, snapshot_fingerprint,
                       validate_desk_lead_output, validate_snapshot)


DECISION = "2026-11-28T12:00:00Z"
NOW = "2026-11-28T13:00:00Z"


def sample_snapshot():
    return {
        "instrument": "EURUSD",
        "timeframe": "M15",
        "decision_timestamp": DECISION,
        "market_data_timestamp": "2026-11-28T11:45:00Z",
        "candidate": {"side": "BUY", "score": 78, "entry": 1.1, "stop": 1.09,
                      "target": 1.12, "timestamp": "2026-11-28T11:45:00Z"},
        "risk_context": {
            "gate_pass": True, "equity": 100.0, "risk_pct": 3.0,
            "daily_realized_pnl": 0.0, "spread_pass": True,
            "margin_pass": True, "minimum_lot_feasible": True,
        },
        "news_context": {"status": "VERIFIED", "source_timestamp": "2026-11-28T11:50:00Z",
                         "events": []},
    }


def agent_for(role, assessment="neutral"):
    def fake(snapshot, sid):
        return {
            "agent": role, "snapshot_id": sid, "timestamp": DECISION,
            "assessment": assessment, "evidence": [], "risks": [],
            "invalidation": "candidate invalidated", "missing_data": [],
            "confidence": "uncalibrated", "recommendation": "advisory only",
            "recommendation_conditions": [],
        }
    return fake


def agents_all(assessment="neutral"):
    return {role: agent_for(role, assessment) for role in AGENT_ROLES}


class MultiAgentReviewTests(unittest.TestCase):
    def test_snapshot_fingerprint_stable_and_id_excluded(self):
        s = sample_snapshot()
        self.assertEqual(snapshot_fingerprint(s), snapshot_fingerprint(dict(s)))
        s["snapshot_id"] = "not part of payload"
        self.assertEqual(snapshot_fingerprint(s), snapshot_fingerprint(dict(s)))

    def test_non_json_snapshot_fails_closed_without_hashing(self):
        s = sample_snapshot()
        s["candidate"]["non_json"] = object()
        with self.assertRaises(ValueError):
            snapshot_fingerprint(s)
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertEqual(result.snapshot_id, "invalid-snapshot")
        self.assertIn("snapshot must contain strict JSON values only",
                      result.validation_errors)

    def test_future_market_data_rejected(self):
        s = sample_snapshot()
        s["market_data_timestamp"] = "2026-11-28T12:01:00Z"
        self.assertIn("market data timestamp is after decision timestamp",
                      validate_snapshot(s, now=NOW))

    def test_stale_market_data_abstains(self):
        s = sample_snapshot()
        s["market_data_timestamp"] = "2026-11-28T10:00:00Z"
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("market data is stale at decision timestamp", result.validation_errors)

    def test_future_decision_time_rejected(self):
        s = sample_snapshot()
        self.assertIn("decision timestamp is in the future",
                      validate_snapshot(s, now="2026-11-28T11:00:00Z"))

    def test_missing_snapshot_field_abstains(self):
        s = sample_snapshot()
        del s["news_context"]
        result = run_review(s, {}, hard_gates_pass=True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertEqual(result.verdict, "WAIT")
        self.assertIn("desk_lead", result.module_outputs)

    def test_unknown_news_abstains(self):
        s = sample_snapshot()
        s["news_context"] = {"status": "UNKNOWN", "events": []}
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertEqual(result.verdict, "WAIT")
        self.assertTrue(result.dissent)

    def test_stale_news_abstains(self):
        s = sample_snapshot()
        s["news_context"]["source_timestamp"] = "2026-11-28T08:00:00Z"
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("news/event data is stale", result.validation_errors)

    def test_future_candidate_timestamp_rejected(self):
        s = sample_snapshot()
        s["candidate"]["timestamp"] = "2026-11-28T12:05:00Z"
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("candidate timestamp is after decision timestamp", result.validation_errors)

    def test_snapshot_id_mismatch_abstains(self):
        s = sample_snapshot()
        s["snapshot_id"] = "bad-fingerprint"
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("snapshot fingerprint mismatch", result.validation_errors)

    def test_agent_output_snapshot_mismatch_abstains(self):
        s = sample_snapshot()
        a = agents_all()
        original = a["strategy"]
        def bad(snapshot, sid):
            out = dict(original(snapshot, sid))
            out["snapshot_id"] = "wrong"
            return out
        a["strategy"] = bad
        result = run_review(s, a, True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("strategy: snapshot ID mismatch", result.validation_errors)

    def test_agent_output_future_timestamp_abstains(self):
        s = sample_snapshot()
        a = agents_all()
        a["strategy"] = lambda snapshot, sid: {
            **agent_for("strategy")(snapshot, sid), "timestamp": "2026-11-28T12:01:00Z"}
        result = run_review(s, a, True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("strategy: agent output timestamp is after decision timestamp",
                      result.validation_errors)

    def test_frozen_snapshot_rejects_agent_mutation(self):
        s = sample_snapshot()
        a = agents_all()
        def mutator(snapshot, sid):
            snapshot["candidate"]["side"] = "SELL"
            return agent_for("strategy")(snapshot, sid)
        a["strategy"] = mutator
        result = run_review(s, a, True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertTrue(any("strategy: agent failed (TypeError)" in e for e in result.validation_errors))

    def test_hard_risk_gate_failure_forces_wait(self):
        s = sample_snapshot()
        s["risk_context"]["daily_realized_pnl"] = -6.0
        result = run_review(s, agents_all("bullish"), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertEqual(result.verdict, "WAIT")
        self.assertTrue(result.hard_gate_blocked)
        self.assertIn("daily realized loss halt reached (6.00)", result.validation_errors)

    def test_risk_percentage_above_cap_blocks(self):
        s = sample_snapshot()
        s["risk_context"]["risk_pct"] = 3.1
        result = run_review(s, agents_all("bullish"), True, now=NOW)
        self.assertTrue(result.hard_gate_blocked)
        self.assertIn("planned risk exceeds 3.0% maximum", result.validation_errors)

    def test_nonfinite_risk_inputs_fail_closed(self):
        for field, value in (("equity", math.nan), ("risk_pct", math.inf),
                             ("daily_realized_pnl", -math.inf)):
            with self.subTest(field=field):
                s = sample_snapshot()
                s["risk_context"][field] = value
                result = run_review(s, agents_all("bullish"), True, now=NOW)
                self.assertEqual(result.status, "ABSTAIN")
                self.assertTrue(result.hard_gate_blocked)
                self.assertTrue(any(f"risk_context missing/invalid number: {field}" in e
                                  for e in result.validation_errors))

    def test_supplied_risk_amount_must_match_equity_and_risk_percentage(self):
        s = sample_snapshot()
        s["risk_context"]["risk_amount"] = 2.0
        result = run_review(s, agents_all("bullish"), True, now=NOW)
        self.assertTrue(result.hard_gate_blocked)
        self.assertIn("risk amount does not match equity and risk percentage",
                      result.validation_errors)

    def test_supplied_risk_amount_is_validated_and_capped(self):
        for value in (math.nan, math.inf, -0.01):
            with self.subTest(value=value):
                s = sample_snapshot()
                s["risk_context"]["risk_amount"] = value
                result = run_review(s, agents_all("bullish"), True, now=NOW)
                self.assertTrue(result.hard_gate_blocked)
                self.assertIn("risk amount unknown or invalid", result.validation_errors)
        s = sample_snapshot()
        s["risk_context"]["risk_amount"] = 3.01
        result = run_review(s, agents_all("bullish"), True, now=NOW)
        self.assertTrue(result.hard_gate_blocked)
        self.assertIn("risk amount exceeds 3% equity cap", result.validation_errors)

    def test_nonfinite_candidate_prices_fail_closed(self):
        for field, value in (("entry", math.nan), ("stop", math.inf),
                             ("target", -math.inf)):
            with self.subTest(field=field):
                s = sample_snapshot()
                s["candidate"][field] = value
                result = run_review(s, agents_all("bullish"), True, now=NOW)
                self.assertEqual(result.status, "ABSTAIN")
                self.assertTrue(result.hard_gate_blocked)
                self.assertIn("candidate side/entry/stop/target unknown or invalid",
                              result.validation_errors)

    def test_nonfinite_market_freshness_threshold_abstains(self):
        s = sample_snapshot()
        s["market_data_max_age_seconds"] = math.inf
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertEqual(result.verdict, "WAIT")
        self.assertIn("market-data freshness threshold is unknown or invalid",
                      result.validation_errors)

    def test_rr_below_two_blocks(self):
        s = sample_snapshot()
        s["candidate"]["target"] = 1.115
        result = run_review(s, agents_all("bullish"), True, now=NOW)
        self.assertTrue(result.hard_gate_blocked)
        self.assertIn("risk/reward below 2.0R baseline", result.validation_errors)

    def test_min_lot_unknown_or_false_blocks(self):
        s = sample_snapshot()
        s["risk_context"]["minimum_lot_feasible"] = False
        result = run_review(s, agents_all("bullish"), True, now=NOW)
        self.assertTrue(result.hard_gate_blocked)
        self.assertIn("minimum_lot_feasible hard gate failed or unknown", result.validation_errors)

    def test_news_event_future_published_at_abstains(self):
        s = sample_snapshot()
        s["news_context"]["events"] = [{
            "title": "Scheduled event", "published_at": "2026-11-28T12:05:00Z"
        }]
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("news/event 0 published_at is after decision timestamp",
                      result.validation_errors)

    def test_news_event_stale_source_abstains(self):
        s = sample_snapshot()
        s["news_context"]["events"] = [{
            "title": "Old article", "source_timestamp": "2026-11-28T10:00:00Z"
        }]
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("news/event 0 source_timestamp is stale",
                      result.validation_errors)

    def test_news_events_must_be_explicit_list(self):
        s = sample_snapshot()
        s["news_context"]["events"] = "unknown"
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("news/event context events must be a list",
                      result.validation_errors)

    def test_agent_output_rejects_unexpected_fields(self):
        s = sample_snapshot()
        a = agents_all()
        a["strategy"] = lambda snapshot, sid: {
            **agent_for("strategy")(snapshot, sid),
            "provider_debug": {"raw": "must not pass through"},
        }
        result = run_review(s, a, True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("strategy: unexpected output field: 'provider_debug'",
                      result.validation_errors)

    def test_agent_output_rejects_non_text_conditions(self):
        s = sample_snapshot()
        a = agents_all()
        a["strategy"] = lambda snapshot, sid: {
            **agent_for("strategy")(snapshot, sid),
            "recommendation_conditions": [123],
        }
        result = run_review(s, a, True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertIn("strategy: recommendation_conditions[0] must be text",
                      result.validation_errors)

    def test_agent_output_rejects_nonfinite_nested_evidence(self):
        s = sample_snapshot()
        a = agents_all()
        a["strategy"] = lambda snapshot, sid: {
            **agent_for("strategy")(snapshot, sid),
            "evidence": [{"score": math.nan}],
        }
        result = run_review(s, a, True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertTrue(any("strict JSON" in e for e in result.validation_errors))

    def test_risk_module_uses_computed_fingerprint_when_supplied_id_is_bad(self):
        s = sample_snapshot()
        s["snapshot_id"] = "wrong-fingerprint"
        result = run_review(s, agents_all(), True, now=NOW)
        self.assertEqual(result.module_outputs["risk"]["snapshot_id"],
                         result.snapshot_id)

    def test_agent_exception_abstains(self):
        a = agents_all()
        a["news"] = lambda snapshot, sid: (_ for _ in ()).throw(TimeoutError("offline mock timeout"))
        result = run_review(sample_snapshot(), a, True, now=NOW)
        self.assertEqual(result.status, "ABSTAIN")
        self.assertTrue(any("news: agent failed" in e for e in result.validation_errors))

    def test_desk_lead_rejects_non_text_missing_data_and_conditions(self):
        from ai_review import validate_desk_lead_output
        s = sample_snapshot()
        sid = snapshot_fingerprint(s)
        result = run_review(s, agents_all(), True, now=NOW)
        lead = dict(result.module_outputs["desk_lead"])
        for field in ("missing_data", "recommendation_conditions"):
            for value in ([123], [""], ["   "]):
                with self.subTest(field=field, value=value):
                    bad = dict(lead)
                    bad[field] = value
                    errors = validate_desk_lead_output(bad, sid, DECISION, now=NOW)
                    self.assertTrue(any(
                        f"Desk Lead {field} must contain non-empty text items" in e
                        for e in errors))

    def test_strategy_skeptic_conflict_preserves_dissent(self):
        a = agents_all()
        a["strategy"] = agent_for("strategy", "bullish")
        a["bull_case"] = agent_for("bull_case", "bullish")
        a["skeptic"] = agent_for("skeptic", "bearish")
        result = run_review(sample_snapshot(), a, True, now=NOW)
        self.assertEqual(result.status, "COMPLETE")
        self.assertEqual(result.verdict, "WAIT")
        self.assertIn("strategy and skeptic conflict", result.dissent)

    def test_bull_case_must_support_candidate(self):
        a = agents_all()
        a["strategy"] = agent_for("strategy", "bullish")
        a["bull_case"] = agent_for("bull_case", "neutral")
        result = run_review(sample_snapshot(), a, True, now=NOW)
        self.assertEqual(result.verdict, "WAIT")
        self.assertTrue(any("Bull Case did not substantiate" in d for d in result.dissent))

    def test_desk_lead_and_audit_log_are_structured(self):
        a = agents_all("bullish")
        result = run_review(sample_snapshot(), a, True, now=NOW)
        self.assertEqual(result.verdict, "BUY_CANDIDATE")
        self.assertEqual(set(result.module_outputs), set(DESK_MODULES))
        self.assertEqual(result.module_outputs["risk"]["recommendation"], "PASS")
        self.assertEqual(result.module_outputs["desk_lead"]["recommendation"], "BUY_CANDIDATE")
        self.assertEqual(result.audit_log[0]["snapshot_id"], result.snapshot_id)
        self.assertEqual(result.audit_log[0]["verdict"], "BUY_CANDIDATE")
        self.assertEqual(len(result.agent_outputs), len(AGENT_ROLES))

    def test_desk_lead_output_passes_dedicated_schema(self):
        result = run_review(sample_snapshot(), agents_all("bullish"), True, now=NOW)
        lead = result.module_outputs["desk_lead"]
        self.assertEqual(validate_desk_lead_output(
            lead, result.snapshot_id, DECISION, now=NOW), [])

    def test_desk_lead_rejects_wrong_snapshot_fingerprint(self):
        result = run_review(sample_snapshot(), agents_all("bullish"), True, now=NOW)
        lead = dict(result.module_outputs["desk_lead"])
        lead["snapshot_id"] = "tampered"
        self.assertIn("Desk Lead snapshot ID mismatch",
                      validate_desk_lead_output(lead, result.snapshot_id, DECISION, now=NOW))

    def test_desk_lead_rejects_future_timestamp(self):
        result = run_review(sample_snapshot(), agents_all("bullish"), True, now=NOW)
        lead = dict(result.module_outputs["desk_lead"])
        lead["timestamp"] = "2026-11-28T12:01:00Z"
        self.assertIn("Desk Lead timestamp is after decision timestamp",
                      validate_desk_lead_output(lead, result.snapshot_id, DECISION, now=NOW))

    def test_desk_lead_rejects_scalar_evidence_and_risk_entries(self):
        from ai_review import validate_desk_lead_output
        result = run_review(sample_snapshot(), agents_all("bullish"), True, now=NOW)
        lead = dict(result.module_outputs["desk_lead"])
        for field in ("evidence", "risks"):
            bad = dict(lead)
            bad[field] = [123]
            with self.subTest(field=field):
                self.assertIn(
                    f"Desk Lead {field} entries must be text or objects",
                    validate_desk_lead_output(bad, result.snapshot_id, DECISION, now=NOW))

    def test_desk_lead_rejects_blank_dissent_and_validation_errors(self):
        from ai_review import validate_desk_lead_output
        result = run_review(sample_snapshot(), agents_all("bullish"), True, now=NOW)
        lead = dict(result.module_outputs["desk_lead"])
        for field in ("preserved_dissent", "validation_errors"):
            for value in ([""], ["   "], [123]):
                bad = dict(lead)
                bad[field] = value
                with self.subTest(field=field, value=value):
                    self.assertIn(
                        f"Desk Lead {field} must contain non-empty text items",
                        validate_desk_lead_output(bad, result.snapshot_id, DECISION, now=NOW))

    def test_desk_lead_preserves_dissent_and_cannot_override_hard_gate(self):
        s = sample_snapshot()
        s["risk_context"]["daily_realized_pnl"] = -6.0
        result = run_review(s, agents_all("bullish"), True, now=NOW)
        lead = result.module_outputs["desk_lead"]
        self.assertEqual(lead["recommendation"], "WAIT")
        self.assertTrue(lead["hard_gate_blocked"])
        self.assertTrue(lead["preserved_dissent"])
        self.assertEqual(validate_desk_lead_output(
            lead, result.snapshot_id, DECISION, now=NOW), [])

    def test_desk_lead_rejects_empty_confidence(self):
        result = run_review(sample_snapshot(), agents_all("bullish"), True, now=NOW)
        lead = dict(result.module_outputs["desk_lead"])
        lead["confidence"] = "   "
        errors = validate_desk_lead_output(lead, result.snapshot_id, DECISION, now=NOW)
        self.assertIn("Desk Lead confidence must be non-empty text", errors)

    def test_desk_lead_rejects_non_text_invalidation(self):
        result = run_review(sample_snapshot(), agents_all("bullish"), True, now=NOW)
        lead = dict(result.module_outputs["desk_lead"])
        lead["invalidation"] = None
        errors = validate_desk_lead_output(lead, result.snapshot_id, DECISION, now=NOW)
        self.assertIn("Desk Lead invalidation must be non-empty text", errors)

    def test_desk_lead_rejects_unhashable_recommendation(self):
        result = run_review(sample_snapshot(), agents_all("bullish"), True, now=NOW)
        lead = dict(result.module_outputs["desk_lead"])
        lead["recommendation"] = ["BUY_CANDIDATE"]
        errors = validate_desk_lead_output(lead, result.snapshot_id, DECISION, now=NOW)
        self.assertIn("Desk Lead recommendation must be text", errors)

    def test_desk_lead_rejects_schema_drift(self):
        result = run_review(sample_snapshot(), agents_all("bullish"), True, now=NOW)
        lead = dict(result.module_outputs["desk_lead"])
        lead["unreviewed_override"] = True
        self.assertIn("Desk Lead unexpected field: 'unreviewed_override'",
                      validate_desk_lead_output(lead, result.snapshot_id, DECISION, now=NOW))

    def test_external_hard_gate_blocks_even_if_agents_agree(self):
        result = run_review(sample_snapshot(), agents_all("bullish"), False, now=NOW)
        self.assertEqual(result.verdict, "WAIT")
        self.assertTrue(result.hard_gate_blocked)
        self.assertIn("external deterministic risk gates failed", result.validation_errors)


if __name__ == "__main__":
    unittest.main()
