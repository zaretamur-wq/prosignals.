"""Research-only mechanical liquidity-sweep reversal rules for XAUUSD.

Implements the user-supplied SMC build specification. This module emits
candidate setups only; it does not place orders or fetch data.
All inputs must be point-in-time completed candles.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Optional


@dataclass(frozen=True)
class Bar:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    atr: float

    def __post_init__(self):
        if self.timestamp.tzinfo is None:
            raise ValueError("bar timestamp must be timezone-aware")
        if not all(map(_finite, (self.open, self.high, self.low, self.close, self.atr))):
            raise ValueError("OHLC and ATR must be finite")
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close) or self.low > self.high:
            raise ValueError("invalid OHLC")
        if self.atr <= 0:
            raise ValueError("ATR must be positive")


@dataclass(frozen=True)
class LiquidityPool:
    side: str                 # BSL or SSL
    level: float
    kind: str                 # EQH/EQL/PDH/PDL/ASIA/WEEKLY/SWING
    touches: int
    last_touch_index: int


@dataclass(frozen=True)
class Sweep:
    side: str                 # SELL after BSL, BUY after SSL
    pool: LiquidityPool
    index: int
    extreme: float
    atr: float
    wick_ratio: float


@dataclass(frozen=True)
class TradePlan:
    side: str
    sweep_index: int
    entry: float
    stop: float
    tp1: float
    tp2: float
    risk_distance: float
    planned_rr: float
    entry_kind: str
    fvg: Optional[tuple[float, float]]
    order_block: tuple[float, float]
    expires_after_index: int
    quality_score: int


def _finite(value: float) -> bool:
    try:
        return value == value and abs(value) != float("inf")
    except (TypeError, ValueError):
        return False


def confirmed_pivots(bars: list[Bar], n: int = 3):
    """Return pivots only at the bar where their N right-hand bars have closed."""
    if n < 1:
        raise ValueError("pivot strength must be >= 1")
    highs, lows = [], []
    for confirmed_at in range(2 * n, len(bars)):
        pivot_at = confirmed_at - n
        window = bars[pivot_at - n:pivot_at + n + 1]
        p = bars[pivot_at]
        if p.high == max(x.high for x in window) and sum(x.high == p.high for x in window) == 1:
            highs.append((confirmed_at, pivot_at, p.high))
        if p.low == min(x.low for x in window) and sum(x.low == p.low for x in window) == 1:
            lows.append((confirmed_at, pivot_at, p.low))
    return highs, lows


def equal_level_pools(pivots, side: str, atr: float, current_index: int,
                      lookback: int = 100, min_separation: int = 6,
                      tolerance_atr: float = 0.1):
    """Create EQH/EQL pools from two or more confirmed pivots."""
    if side not in {"BSL", "SSL"} or atr <= 0:
        raise ValueError("invalid side or ATR")
    recent = [(confirmed, pivot, price) for confirmed, pivot, price in pivots
              if 0 <= current_index - pivot <= lookback and confirmed <= current_index]
    pools = []
    for i, a in enumerate(recent):
        matches = [b for b in recent[i + 1:]
                   if abs(a[2] - b[2]) <= tolerance_atr * atr
                   and abs(a[1] - b[1]) >= min_separation]
        if matches:
            group = [a] + matches
            level = sum(x[2] for x in group) / len(group)
            pools.append(LiquidityPool(side, level, "EQH" if side == "BSL" else "EQL",
                                       len(group), max(x[1] for x in group)))
    # Deduplicate nearby clusters deterministically.
    unique = {}
    for p in pools:
        key = round(p.level / max(atr * tolerance_atr, 1e-12))
        if key not in unique or p.touches > unique[key].touches:
            unique[key] = p
    return list(unique.values())


def detect_sweep(bar: Bar, index: int, pool: LiquidityPool,
                 min_penetration_atr: float = 0.1) -> Optional[Sweep]:
    """A sweep pierces a pool by >=0.1 ATR and closes back on the safe side."""
    if pool.side == "BSL":
        depth = bar.high - pool.level
        if depth < min_penetration_atr * bar.atr or bar.close >= pool.level:
            return None
        wick = bar.high - max(bar.open, bar.close)
        side = "SELL"
    elif pool.side == "SSL":
        depth = pool.level - bar.low
        if depth < min_penetration_atr * bar.atr or bar.close <= pool.level:
            return None
        wick = min(bar.open, bar.close) - bar.low
        side = "BUY"
    else:
        raise ValueError("pool side must be BSL or SSL")
    candle_range = max(bar.high - bar.low, 1e-12)
    return Sweep(side, pool, index, bar.high if side == "SELL" else bar.low,
                 bar.atr, max(0.0, wick / candle_range))


def is_displacement(bars: list[Bar], index: int, side: str) -> bool:
    """One body >=1.5 ATR, or 3 consecutive directional candles totaling >=2 ATR."""
    if index >= len(bars) or side not in {"BUY", "SELL"}:
        return False
    b = bars[index]
    body = abs(b.close - b.open)
    directional = b.close > b.open if side == "BUY" else b.close < b.open
    if directional and body >= 1.5 * b.atr:
        return True
    if index < 2:
        return False
    last = bars[index - 2:index + 1]
    same = all((x.close > x.open if side == "BUY" else x.close < x.open) for x in last)
    return same and sum(abs(x.close - x.open) for x in last) >= 2.0 * b.atr


def find_fvg(bars: list[Bar], index: int, side: str,
             min_gap_atr: float = 0.2) -> Optional[tuple[float, float]]:
    """Three-candle FVG ending at index; returns lower/upper bounds."""
    if index < 2:
        return None
    first, third = bars[index - 2], bars[index]
    if side == "BUY":
        gap = third.low - first.high
        zone = (first.high, third.low)
    elif side == "SELL":
        gap = first.low - third.high
        zone = (third.high, first.low)
    else:
        raise ValueError("side must be BUY or SELL")
    if gap < min_gap_atr * bars[index].atr:
        return None
    return zone


def find_order_block(bars: list[Bar], start_index: int, displacement_index: int,
                     side: str) -> Optional[tuple[float, float]]:
    """Full range of the last opposing candle before displacement."""
    if side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    for i in range(displacement_index - 1, start_index - 1, -1):
        b = bars[i]
        opposing = b.close < b.open if side == "BUY" else b.close > b.open
        if opposing:
            return (b.low, b.high)
    return None


def build_trade_plan(bars: list[Bar], sweep: Sweep, displacement_index: int,
                     mss_index: int, fvg: Optional[tuple[float, float]],
                     order_block: tuple[float, float], spread: float,
                     next_liquidity: float, quality_score: int,
                     max_entry_wait: int = 10):
    """Build exact limit-entry/SL/TP plan; caller handles fill and partial exits."""
    if spread < 0 or not _finite(spread):
        raise ValueError("spread must be finite and non-negative")
    if quality_score < 7:
        return None
    if not (sweep.index < displacement_index <= mss_index <= sweep.index + 8):
        return None
    side = sweep.side
    zone = fvg if fvg is not None else order_block
    entry = (zone[0] + zone[1]) / 2.0
    buffer = 0.2 * sweep.atr + spread
    stop = sweep.extreme + buffer if side == "SELL" else sweep.extreme - buffer
    risk = stop - entry if side == "SELL" else entry - stop
    if risk < 0.5 * sweep.atr or risk > 2.5 * sweep.atr:
        return None
    # TP2 is the nearer of next opposing liquidity and 2.5R.
    rr_target = entry - 2.5 * risk if side == "SELL" else entry + 2.5 * risk
    if side == "SELL":
        tp2 = max(next_liquidity, rr_target) if next_liquidity < entry else rr_target
        reward = entry - tp2
    else:
        tp2 = min(next_liquidity, rr_target) if next_liquidity > entry else rr_target
        reward = tp2 - entry
    rr = reward / risk if risk > 0 else 0
    if rr < 1.5:
        return None
    tp1 = entry - risk if side == "SELL" else entry + risk
    return TradePlan(side, sweep.index, entry, stop, tp1, tp2, risk, rr,
                     "FVG_50" if fvg is not None else "OB_ORIGIN_50",
                     fvg, order_block, mss_index + max_entry_wait, quality_score)


def quality_score(htf_aligned: bool, pool_multi_touch_or_daily: bool,
                  killzone: bool, displacement_ge_2atr: bool, has_fvg: bool,
                  sweep_wick_ge_60pct: bool, rr_ge_2_5: bool,
                  no_high_impact_news_within_60m: bool) -> int:
    """Specification score; high-impact news clearance is mandatory."""
    if not no_high_impact_news_within_60m:
        return 0
    return (2 * bool(htf_aligned) + 2 * bool(pool_multi_touch_or_daily)
            + bool(killzone) + bool(displacement_ge_2atr) + bool(has_fvg)
            + bool(sweep_wick_ge_60pct) + bool(rr_ge_2_5) + 1)
