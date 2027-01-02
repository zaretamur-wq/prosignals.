import unittest

from ai_review import AGENT_ROLES
from agent_replay import compare_replay


def snapshot(minute=0):
    stamp = f"2026-11-28T12:{minute:02d}:00Z"
    return {
        "instrument": "EURUSD", "timeframe": "M15",
        "decision_timestamp": stamp, "market_data_timestamp": stamp,
        "candidate": {"side": "BUY", "entry": 1.1, "stop": 1.09,
                      "target": 1.12, "timestamp": stamp},
        "risk_context": {"gate_pass": True, "equity": 100.0,
                         "risk_pct": 3.0, "daily_realized_pnl": 0.0,
                         "spread_pass": True, "margin_pass": True,
                         "minimum_lot_feasible": True},
        "news_context": {"status": "VERIFIED", "source_timestamp": stamp,
                         "events": []},
    }


def reviewers(assessment="bullish"):
    result = {}
    for role in AGENT_ROLES:
        def reviewer(data, sid, role=role):
            return {
                "agent": role, "snapshot_id": sid, "timestamp": data["decision_timestamp"],
                "assessment": assessment, "evidence": [], "risks": [],
                "invalidation": "scanner setup invalidated", "missing_data": [],
                "confidence": "uncalibrated", "recommendation": "advisory only",
                "recommendation_conditions": [],
            }
        result[role] = reviewer
    return result


class AgentReplayTests(unittest.TestCase):
    def test_identical_rows_and_costs(self):
        report = compare_replay(
            [snapshot(0), snapshot(1)],
            [{"decision_timestamp": snapshot(0)["decision_timestamp"], "gross_pnl": 4.0, "total_cost": 0.5},
             {"decision_timestamp": snapshot(1)["decision_timestamp"], "gross_pnl": -2.0, "total_cost": 0.5}], reviewers())
        self.assertEqual(report["baseline"]["trade_count"], 2)
        self.assertEqual(report["baseline"]["net_pnl"], 1.0)
        self.assertEqual(report["advisory"]["trade_count"], 2)
        self.assertAlmostEqual(report["baseline"]["total_cost"], 1.0)
        self.assertAlmostEqual(report["baseline"]["mean_cost_per_trade"], 0.5)
        self.assertAlmostEqual(report["advisory"]["total_cost"], 1.0)

    def test_conflict_counts_missed_winner_and_false_block(self):
        report = compare_replay([snapshot(0)],
            [{"decision_timestamp": snapshot(0)["decision_timestamp"], "gross_pnl": 3.0, "total_cost": 0.2}], reviewers("neutral"))
        self.assertEqual(report["advisory"]["trade_count"], 0)
        self.assertEqual(report["missed_winners"], 1)
        self.assertEqual(report["false_blocks"], 1)

    def test_hard_risk_gate_block_counts_avoided_loser(self):
        data = snapshot(0)
        data["risk_context"]["daily_realized_pnl"] = -6.0
        report = compare_replay([data],
            [{"decision_timestamp": snapshot(0)["decision_timestamp"], "gross_pnl": -2.0, "total_cost": 0.2}], reviewers())
        self.assertEqual(report["advisory"]["trade_count"], 0)
        self.assertEqual(report["avoided_losers"], 1)

    def test_chronology_and_cost_validation(self):
        with self.assertRaisesRegex(ValueError, "strictly chronological"):
            compare_replay([snapshot(1), snapshot(0)],
                [{"decision_timestamp": snapshot(1)["decision_timestamp"], "gross_pnl": 1, "total_cost": 0},
                 {"decision_timestamp": snapshot(0)["decision_timestamp"], "gross_pnl": 1, "total_cost": 0}], reviewers())
        with self.assertRaisesRegex(ValueError, "invalid gross_pnl"):
            compare_replay([snapshot(0)],
                [{"decision_timestamp": snapshot(0)["decision_timestamp"], "gross_pnl": 1, "total_cost": -1}], reviewers())

    def test_outcome_timestamp_must_match_snapshot(self):
        with self.assertRaisesRegex(ValueError, "timestamp does not match"):
            compare_replay([snapshot(0)],
                [{"decision_timestamp": snapshot(1)["decision_timestamp"],
                  "gross_pnl": 1.0, "total_cost": 0.1}], reviewers())

    def test_outcome_timestamp_is_required_and_timezone_aware(self):
        with self.assertRaisesRegex(ValueError, "timestamp"):
            compare_replay([snapshot(0)],
                [{"gross_pnl": 1.0, "total_cost": 0.1}], reviewers())
        with self.assertRaisesRegex(ValueError, "timezone"):
            compare_replay([snapshot(0)],
                [{"decision_timestamp": "2026-11-28T12:00:00",
                  "gross_pnl": 1.0, "total_cost": 0.1}], reviewers())

    def test_role_and_ledger_validation(self):
        with self.assertRaisesRegex(ValueError, "all advisory roles"):
            compare_replay([snapshot()], [], {})
        with self.assertRaisesRegex(ValueError, "lengths differ"):
            compare_replay([snapshot()], [], reviewers())

    def test_non_boolean_hard_gate_configuration_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "hard_gates_pass must be boolean"):
            compare_replay([snapshot()], [{"gross_pnl": 1, "total_cost": 0}],
                           reviewers(), hard_gates_pass="false")

    def test_non_callable_reviewer_fails_closed(self):
        agents = reviewers()
        agents["news"] = None
        with self.assertRaisesRegex(ValueError, "every advisory role must be callable"):
            compare_replay([snapshot()], [{"gross_pnl": 1, "total_cost": 0}], agents)

    def test_external_hard_gate_blocks_profitable_candidate(self):
        row = snapshot(0)
        report = compare_replay(
            [row],
            [{"decision_timestamp": row["decision_timestamp"],
              "gross_pnl": 2.0, "total_cost": 0.1}],
            reviewers(),
            hard_gates_pass=False,
        )
        self.assertEqual(report["advisory"]["trade_count"], 0)
        self.assertEqual(report["missed_winners"], 1)
        self.assertEqual(report["false_blocks"], 1)


    def test_daily_realized_loss_halt_applies_to_baseline_and_advisory(self):
        rows = [snapshot(0), snapshot(1), snapshot(2)]
        outcomes = [
            {"decision_timestamp": rows[0]["decision_timestamp"], "gross_pnl": -4.0, "total_cost": 0.0},
            {"decision_timestamp": rows[1]["decision_timestamp"], "gross_pnl": -3.0, "total_cost": 0.0},
            {"decision_timestamp": rows[2]["decision_timestamp"], "gross_pnl": 5.0, "total_cost": 0.0},
        ]
        report = compare_replay(rows, outcomes, reviewers(), daily_loss_limit=6.0)
        self.assertEqual(report["baseline"]["trade_count"], 2)
        self.assertEqual(report["advisory"]["trade_count"], 2)
        self.assertEqual(report["baseline_daily_halt_skips"], 1)
        self.assertEqual(report["advisory_daily_halt_skips"], 1)
        self.assertEqual(report["baseline"]["net_pnl"], -7.0)
        self.assertEqual(report["advisory"]["net_pnl"], -7.0)

    def test_daily_loss_halt_resets_at_utc_midnight_across_offsets(self):
        first = snapshot(0)
        first["decision_timestamp"] = "2026-11-28T23:30:00Z"
        first["market_data_timestamp"] = first["decision_timestamp"]
        first["candidate"]["timestamp"] = first["decision_timestamp"]
        first["news_context"]["source_timestamp"] = first["decision_timestamp"]
        second = snapshot(1)
        second["decision_timestamp"] = "2026-11-28T19:30:00-05:00"
        second["market_data_timestamp"] = second["decision_timestamp"]
        second["candidate"]["timestamp"] = second["decision_timestamp"]
        second["news_context"]["source_timestamp"] = second["decision_timestamp"]
        outcomes = [
            {"decision_timestamp": first["decision_timestamp"], "gross_pnl": -7.0, "total_cost": 0.0},
            {"decision_timestamp": second["decision_timestamp"], "gross_pnl": 2.0, "total_cost": 0.0},
        ]
        report = compare_replay([first, second], outcomes, reviewers(), daily_loss_limit=6.0)
        self.assertEqual(report["baseline"]["trade_count"], 2)
        self.assertEqual(report["advisory"]["trade_count"], 2)
        self.assertEqual(report["baseline_daily_halt_skips"], 0)
        self.assertEqual(report["advisory_daily_halt_skips"], 0)

    def test_daily_loss_halt_uses_configured_broker_timezone(self):
        first = snapshot(0)
        first["decision_timestamp"] = "2026-11-28T23:30:00Z"
        first["market_data_timestamp"] = first["decision_timestamp"]
        first["candidate"]["timestamp"] = first["decision_timestamp"]
        first["news_context"]["source_timestamp"] = first["decision_timestamp"]
        second = snapshot(1)
        second["decision_timestamp"] = "2026-11-28T19:30:00-05:00"
        second["market_data_timestamp"] = second["decision_timestamp"]
        second["candidate"]["timestamp"] = second["decision_timestamp"]
        second["news_context"]["source_timestamp"] = second["decision_timestamp"]
        outcomes = [
            {"decision_timestamp": first["decision_timestamp"], "gross_pnl": -7.0, "total_cost": 0.0},
            {"decision_timestamp": second["decision_timestamp"], "gross_pnl": 2.0, "total_cost": 0.0},
        ]
        report = compare_replay([first, second], outcomes, reviewers(),
                                daily_loss_limit=6.0, daily_loss_timezone="America/New_York")
        self.assertEqual(report["baseline"]["trade_count"], 1)
        self.assertEqual(report["baseline_daily_halt_skips"], 1)
        self.assertEqual(report["daily_loss_timezone"], "America/New_York")

    def test_invalid_daily_loss_timezone_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "daily_loss_timezone must be a valid IANA timezone"):
            compare_replay([snapshot(0)],
                [{"decision_timestamp": snapshot(0)["decision_timestamp"],
                  "gross_pnl": 1.0, "total_cost": 0.0}], reviewers(),
                daily_loss_timezone="Not/A_Real_Zone")

    def test_invalid_daily_loss_limit_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "daily_loss_limit must be finite and positive"):
            compare_replay([snapshot(0)],
                [{"decision_timestamp": snapshot(0)["decision_timestamp"],
                  "gross_pnl": 1.0, "total_cost": 0.0}], reviewers(), daily_loss_limit=0)

    def test_unknown_news_abstains_and_is_counted_separately(self):
        row = snapshot(0)
        row["news_context"] = {"status": "UNKNOWN", "events": []}
        report = compare_replay(
            [row],
            [{"decision_timestamp": row["decision_timestamp"],
              "gross_pnl": -1.0, "total_cost": 0.1}],
            reviewers(),
        )
        self.assertEqual(report["abstentions"], 1)
        self.assertEqual(report["advisory"]["trade_count"], 0)
        self.assertEqual(report["avoided_losers"], 1)
        self.assertEqual(report["false_blocks"], 0)
        self.assertIsNotNone(report["review_latency_ms_mean"])


    def test_daily_loss_halt_uses_net_pnl_after_costs(self):
        rows = [snapshot(0), snapshot(1)]
        outcomes = [
            {"decision_timestamp": rows[0]["decision_timestamp"],
             "gross_pnl": -5.8, "total_cost": 0.3},
            {"decision_timestamp": rows[1]["decision_timestamp"],
             "gross_pnl": 4.0, "total_cost": 0.1},
        ]
        report = compare_replay(rows, outcomes, reviewers(), daily_loss_limit=6.0)
        self.assertAlmostEqual(report["baseline"]["net_pnl"], -6.1)
        self.assertEqual(report["baseline"]["trade_count"], 1)
        self.assertEqual(report["baseline_daily_halt_skips"], 1)
        self.assertEqual(report["advisory"]["trade_count"], 1)
        self.assertEqual(report["advisory_daily_halt_skips"], 1)


    def test_future_decision_timestamp_is_rejected_against_independent_replay_clock(self):
        row = snapshot(0)
        with self.assertRaisesRegex(ValueError, "after replay validation clock"):
            compare_replay(
                [row],
                [{"decision_timestamp": row["decision_timestamp"],
                  "gross_pnl": 1.0, "total_cost": 0.1}],
                reviewers(),
                replay_now="2026-11-28T11:59:59Z",
            )

    def test_historical_candidate_passes_independent_replay_clock(self):
        row = snapshot(0)
        report = compare_replay(
            [row],
            [{"decision_timestamp": row["decision_timestamp"],
              "gross_pnl": 1.0, "total_cost": 0.1}],
            reviewers(),
            replay_now="2026-11-28T12:01:00Z",
        )
        self.assertEqual(report["baseline"]["trade_count"], 1)


if __name__ == "__main__":
    unittest.main()
