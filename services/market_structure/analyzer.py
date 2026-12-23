"""Deterministic market-structure analysis engine (HH/HL/LH/LL, BOS, CHoCH, FVG, Sweeps)."""

from __future__ import annotations

from core.contracts.schemas import MarketStructureResult, OHLCVCandle, StructureEvent, Zone


def analyze_market_structure(
    candles: list[OHLCVCandle],
    pivot_window: int = 2,
    higher_tf_regime: str | None = None,
) -> MarketStructureResult:
    """Detect deterministic swing pivots, HH/HL/LH/LL, BOS, CHoCH, liquidity sweeps, and FVGs.

    Never forces a trend label onto ambiguous or insufficient price action.
    """
    n = len(candles)
    if n < pivot_window * 2 + 5:
        return MarketStructureResult(
            regime="ambiguous",
            warnings=[f"Insufficient candles ({n}) to confirm market structure pivots."],
        )

    swing_highs: list[tuple[int, float]] = []
    swing_lows: list[tuple[int, float]] = []
    for i in range(pivot_window, n - pivot_window):
        h = candles[i].high
        low_val = candles[i].low
        if all(h >= candles[j].high for j in range(i - pivot_window, i + pivot_window + 1) if j != i):
            if not swing_highs or i - swing_highs[-1][0] > pivot_window:
                swing_highs.append((i, round(h, 5)))
        if all(low_val <= candles[j].low for j in range(i - pivot_window, i + pivot_window + 1) if j != i):
            if not swing_lows or i - swing_lows[-1][0] > pivot_window:
                swing_lows.append((i, round(low_val, 5)))

    sequence_labels: list[str] = []
    for k in range(1, len(swing_highs)):
        sequence_labels.append("HH" if swing_highs[k][1] > swing_highs[k - 1][1] else "LH")
    for k in range(1, len(swing_lows)):
        sequence_labels.append("HL" if swing_lows[k][1] > swing_lows[k - 1][1] else "LL")

    events: list[StructureEvent] = []
    zones: list[Zone] = []

    # Fair Value Gaps (3-candle imbalance)
    for i in range(2, n):
        c0, c2 = candles[i - 2], candles[i]
        if c2.low > c0.high:
            zones.append(
                Zone(
                    zone_type="fvg_bullish",
                    low=round(c0.high, 5),
                    high=round(c2.low, 5),
                    candle_index=i - 1,
                )
            )
        elif c2.high < c0.low:
            zones.append(
                Zone(
                    zone_type="fvg_bearish",
                    low=round(c2.high, 5),
                    high=round(c0.low, 5),
                    candle_index=i - 1,
                )
            )

    # Supply / demand zones from latest confirmed swings
    for idx, price in swing_highs[-3:]:
        zones.append(
            Zone(
                zone_type="supply",
                low=round(candles[idx].open if candles[idx].open < price else price * 0.999, 5),
                high=price,
                candle_index=idx,
            )
        )
    for idx, price in swing_lows[-3:]:
        zones.append(
            Zone(
                zone_type="demand",
                low=price,
                high=round(candles[idx].open if candles[idx].open > price else price * 1.001, 5),
                candle_index=idx,
            )
        )

    # Determine regime from recent swing progression
    hh_count = sum(1 for lbl in sequence_labels if lbl == "HH")
    hl_count = sum(1 for lbl in sequence_labels if lbl == "HL")
    lh_count = sum(1 for lbl in sequence_labels if lbl == "LH")
    ll_count = sum(1 for lbl in sequence_labels if lbl == "LL")

    regime: str = "ambiguous"
    if len(swing_highs) >= 2 and len(swing_lows) >= 2:
        if hh_count >= 1 and hl_count >= 1 and (hh_count + hl_count) > (lh_count + ll_count):
            regime = "uptrend"
        elif lh_count >= 1 and ll_count >= 1 and (lh_count + ll_count) > (hh_count + hl_count):
            regime = "downtrend"
        elif (hh_count + ll_count) > 0 and abs((hh_count + hl_count) - (lh_count + ll_count)) <= 1:
            regime = "range"

    # BOS / CHoCH / Liquidity Sweep detection on latest bars against last confirmed swing
    last_candle = candles[-1]
    last_idx = n - 1
    if swing_highs:
        last_sh_idx, last_sh_price = swing_highs[-1]
        if last_candle.close > last_sh_price:
            ev_type = "BOS" if regime == "uptrend" else "CHoCH"
            events.append(
                StructureEvent(
                    event_type=ev_type,
                    direction="bullish",
                    price=round(last_candle.close, 5),
                    candle_index=last_idx,
                    description=(
                        f"Bullish {ev_type}: close {last_candle.close:.5f} broke swing high "
                        f"{last_sh_price:.5f} (bar {last_sh_idx})."
                    ),
                )
            )
        elif last_candle.high > last_sh_price and last_candle.close < last_sh_price:
            events.append(
                StructureEvent(
                    event_type="LIQUIDITY_SWEEP",
                    direction="bearish",
                    price=round(last_candle.high, 5),
                    candle_index=last_idx,
                    description=(
                        f"Bearish liquidity sweep above swing high {last_sh_price:.5f} "
                        f"(wick to {last_candle.high:.5f}, closed below)."
                    ),
                )
            )

    if swing_lows:
        last_sl_idx, last_sl_price = swing_lows[-1]
        if last_candle.close < last_sl_price:
            ev_type = "BOS" if regime == "downtrend" else "CHoCH"
            events.append(
                StructureEvent(
                    event_type=ev_type,
                    direction="bearish",
                    price=round(last_candle.close, 5),
                    candle_index=last_idx,
                    description=(
                        f"Bearish {ev_type}: close {last_candle.close:.5f} broke swing low "
                        f"{last_sl_price:.5f} (bar {last_sl_idx})."
                    ),
                )
            )
        elif last_candle.low < last_sl_price and last_candle.close > last_sl_price:
            events.append(
                StructureEvent(
                    event_type="LIQUIDITY_SWEEP",
                    direction="bullish",
                    price=round(last_candle.low, 5),
                    candle_index=last_idx,
                    description=(
                        f"Bullish liquidity sweep below swing low {last_sl_price:.5f} "
                        f"(wick to {last_candle.low:.5f}, closed above)."
                    ),
                )
            )

    mtf_alignment = "not_evaluated"
    if higher_tf_regime:
        if higher_tf_regime == regime and regime in ("uptrend", "downtrend"):
            mtf_alignment = f"aligned_{regime}"
        else:
            mtf_alignment = f"divergent (HTF={higher_tf_regime}, LTF={regime})"

    return MarketStructureResult(
        regime=regime,  # type: ignore[arg-type]
        swing_highs=swing_highs[-8:],
        swing_lows=swing_lows[-8:],
        sequence_labels=sequence_labels[-10:],
        events=events,
        zones=zones[-12:],
        multi_timeframe_alignment=mtf_alignment,
        warnings=[] if regime != "ambiguous" else ["Price action structure is ambiguous."],
    )
