import unittest
from datetime import datetime, timezone, timedelta

from liquidity_sweep_strategy import (
    Bar, LiquidityPool, detect_sweep, is_displacement, find_fvg,
    find_order_block, build_trade_plan, quality_score, confirmed_pivots,
)


def bar(i, o, h, l, c, atr=1.0):
    return Bar(datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=15*i),
               o, h, l, c, atr)


class LiquiditySweepTests(unittest.TestCase):
    def test_bsl_sweep_requires_close_back_below(self):
        pool = LiquidityPool("BSL", 100, "PDH", 1, 5)
        self.assertIsNotNone(detect_sweep(bar(6, 99, 100.2, 98, 99.5), 6, pool))
        self.assertIsNone(detect_sweep(bar(6, 100, 102, 99, 101), 6, pool))

    def test_ssl_sweep_is_mirror(self):
        pool = LiquidityPool("SSL", 100, "PDL", 1, 5)
        self.assertEqual(detect_sweep(bar(6, 101, 102, 99.8, 100.5), 6, pool).side, "BUY")

    def test_displacement_single_body_and_three_candle(self):
        bars = [bar(0, 10, 10.2, 9.8, 10.1),
                bar(1, 10, 12, 9.9, 11.6)]
        self.assertTrue(is_displacement(bars, 1, "BUY"))
        three = [bar(0, 10, 10.8, 9.9, 10.7),
                 bar(1, 10.7, 11.5, 10.6, 11.4),
                 bar(2, 11.4, 12.2, 11.3, 12.1)]
        self.assertTrue(is_displacement(three, 2, "BUY"))

    def test_fvg_minimum_size(self):
        bars = [bar(0, 10, 10.5, 9.8, 10.2),
                bar(1, 10.2, 11.2, 10.1, 11.0),
                bar(2, 11.0, 11.8, 10.8, 11.5)]
        self.assertEqual(find_fvg(bars, 2, "BUY"), (10.5, 10.8))

    def test_order_block_is_last_opposing_candle_range(self):
        bars = [bar(0, 10, 10.5, 9.5, 9.8),
                bar(1, 9.8, 10.1, 9.7, 10.0),
                bar(2, 10, 12, 9.9, 11.8)]
        self.assertEqual(find_order_block(bars, 0, 2, "BUY"), (9.5, 10.5))

    def test_news_clearance_is_mandatory(self):
        self.assertEqual(quality_score(True, True, True, True, True, True, True, False), 0)
        self.assertGreaterEqual(quality_score(True, True, True, True, True, True, True, True), 7)

    def test_trade_plan_rejects_low_quality_and_bad_timing(self):
        sweep = detect_sweep(bar(3, 99, 100.3, 98, 99.2), 3,
                             LiquidityPool("BSL", 100, "EQH", 2, 2))
        self.assertIsNotNone(sweep)
        self.assertIsNone(build_trade_plan([bar(i, 99, 100, 98, 99) for i in range(8)],
            sweep, 4, 5, (98.8, 99.0), (98.7, 99.1), 0.05, 95, 6))
        self.assertIsNone(build_trade_plan([bar(i, 99, 100, 98, 99) for i in range(8)],
            sweep, 4, 12, (98.8, 99.0), (98.7, 99.1), 0.05, 95, 8))

if __name__ == "__main__":
    unittest.main()
