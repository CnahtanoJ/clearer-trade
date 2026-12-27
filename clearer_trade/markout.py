'''Post-fill directional markout (+1m, +5m, +15m) and short-horizon MAE/MFE from candleSnapshot.'''

from __future__ import annotations

from bisect import bisect_left
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .waterfall import classify_fill_is_taker, extract_fill_notional, to_float

HORIZON_LABELS: dict[int, str] = {
    60: '+1m',
    300: '+5m',
    900: '+15m',
}


def parse_timestamp_ms(value: Any) -> int | None:
    '''Normalize epoch ms, epoch sec, or ISO-8601 timestamp into epoch milliseconds.'''
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        fval = float(value)
        if fval <= 0:
            return None
        return int(fval) if fval > 1e11 else int(fval * 1000.0)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            fval = float(s)
            if fval > 0:
                return int(fval) if fval > 1e11 else int(fval * 1000.0)
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp() * 1000.0)
        except ValueError:
            return None
    return None


def resolve_fill_is_buy(fill: Mapping[str, Any]) -> bool | None:
    '''Return True if the fill bought base asset, False if it sold, None if ambiguous.'''
    side_raw = fill.get('side')
    if isinstance(side_raw, str):
        s = side_raw.strip().lower()
        if s in {'b', 'buy', 'bid', 'long', 'open long', 'close short', 'short > long', 'spot', 'spot (buy)'}:
            return True
        if s in {'a', 'sell', 'ask', 'short', 'open short', 'close long', 'long > short'}:
            return False

    dir_raw = fill.get('dir')
    if isinstance(dir_raw, str):
        d = dir_raw.strip().lower()
        if d in {'open long', 'close short', 'buy', 'short > long'}:
            return True
        if d in {'open short', 'close long', 'sell', 'long > short'}:
            return False
    return None


def resolve_fill_coin(fill: Mapping[str, Any]) -> str:
    raw = fill.get('coin') or fill.get('asset') or fill.get('symbol') or ''
    s = str(raw).strip()
    if not s:
        return ''
    # Keep Hyperliquid spot ids (@107) intact; strip -PERP / USDT suffixes only when needed by caller
    return s


def _index_candles(
    candles_by_coin: Mapping[str, Sequence[Mapping[str, Any]]] | None,
) -> dict[str, tuple[list[int], list[tuple[float, float, float]]]]:
    indexed: dict[str, tuple[list[int], list[tuple[float, float, float]]]] = {}
    if not candles_by_coin:
        return indexed

    for coin, bars in candles_by_coin.items():
        rows: list[tuple[int, float, float, float]] = []
        for bar in bars or ():
            t_ms = parse_timestamp_ms(bar.get('t', bar.get('time', bar.get('timestamp'))))
            close_px = to_float(bar.get('c', bar.get('close')), 0.0)
            high_px = to_float(bar.get('h', bar.get('high')), close_px)
            low_px = to_float(bar.get('l', bar.get('low')), close_px)
            if t_ms is not None and close_px > 0:
                rows.append((t_ms, high_px, low_px, close_px))
        if rows:
            rows.sort(key=lambda r: r[0])
            times = [r[0] for r in rows]
            hlc = [(r[1], r[2], r[3]) for r in rows]
            indexed[coin] = (times, hlc)
            indexed[coin.upper()] = (times, hlc)
    return indexed


def _lookup_close_at(
    times: list[int],
    hlc: list[tuple[float, float, float]],
    target_ms: int,
    max_tolerance_ms: int = 90_000,
) -> float | None:
    idx = bisect_left(times, target_ms)
    best_px: float | None = None
    best_dist = max_tolerance_ms + 1
    for cand in (idx - 1, idx):
        if 0 <= cand < len(times):
            # A 1m candle starting at t covers [t, t + 60_000]; prefer candle containing target_ms
            dist = abs(times[cand] - target_ms)
            if dist <= max_tolerance_ms and dist < best_dist:
                best_dist = dist
                best_px = hlc[cand][2]
    return best_px


def compute_post_fill_markout(
    fills: Sequence[Mapping[str, Any]],
    candles_by_coin: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    horizons_sec: Sequence[int] = (60, 300, 900),
) -> dict[str, Any]:
    '''Compute average directional markout in bps at +1m, +5m, and +15m post-fill.'''
    indexed = _index_candles(candles_by_coin)
    labels = [HORIZON_LABELS.get(h, f'+{h}s') for h in horizons_sec]

    samples: dict[str, list[tuple[float, float]]] = {lbl: [] for lbl in labels}
    maker_samples: dict[str, list[float]] = {lbl: [] for lbl in labels}
    taker_samples: dict[str, list[float]] = {lbl: [] for lbl in labels}
    mae_bps_list: list[float] = []
    mfe_bps_list: list[float] = []
    evaluated_fills = 0

    for fill in fills:
        # Respect pre-computed MAE/MFE on CSV trades even if candles_by_coin is empty
        if fill.get('mae_bps') is not None:
            mae_bps_list.append(max(0.0, to_float(fill.get('mae_bps'))))
        elif fill.get('mae_pct') is not None:
            mae_bps_list.append(max(0.0, to_float(fill.get('mae_pct')) * 100.0))

        if fill.get('mfe_bps') is not None:
            mfe_bps_list.append(max(0.0, to_float(fill.get('mfe_bps'))))
        elif fill.get('mfe_pct') is not None:
            mfe_bps_list.append(max(0.0, to_float(fill.get('mfe_pct')) * 100.0))

        coin = resolve_fill_coin(fill)
        if not coin:
            continue
        series = indexed.get(coin) or indexed.get(coin.upper()) or indexed.get(coin.replace('-PERP', '').upper())
        if not series:
            continue

        t_ms = parse_timestamp_ms(fill.get('time', fill.get('timestamp', fill.get('date'))))
        fill_px = to_float(fill.get('px', fill.get('price', fill.get('entry_price'))), 0.0)
        is_buy = resolve_fill_is_buy(fill)
        if t_ms is None or fill_px <= 0.0 or is_buy is None:
            continue

        times, hlc = series
        sign = 1.0 if is_buy else -1.0
        ntl = max(1.0, extract_fill_notional(fill))
        is_taker = classify_fill_is_taker(fill)

        matched_any = False
        for h_sec, lbl in zip(horizons_sec, labels):
            ref_px = _lookup_close_at(times, hlc, t_ms + h_sec * 1000)
            if ref_px is not None and ref_px > 0:
                bps = sign * ((ref_px - fill_px) / fill_px) * 10_000.0
                samples[lbl].append((bps, ntl))
                if is_taker is True:
                    taker_samples[lbl].append(bps)
                elif is_taker is False:
                    maker_samples[lbl].append(bps)
                matched_any = True

        # Short-horizon 15m excursion from 1m candle high/low if fill didn't already carry MAE/MFE
        if matched_any:
            evaluated_fills += 1
            if fill.get('mae_bps') is None and fill.get('mae_pct') is None:
                max_h = max(horizons_sec) * 1000 if horizons_sec else 900_000
                lo_idx = bisect_left(times, t_ms)
                hi_idx = bisect_left(times, t_ms + max_h + 60_000)
                window = hlc[lo_idx:hi_idx]
                if window:
                    win_high = max(w[0] for w in window)
                    win_low = min(w[1] for w in window)
                    if is_buy:
                        mae = max(0.0, (fill_px - win_low) / fill_px * 10_000.0)
                        mfe = max(0.0, (win_high - fill_px) / fill_px * 10_000.0)
                    else:
                        mae = max(0.0, (win_high - fill_px) / fill_px * 10_000.0)
                        mfe = max(0.0, (fill_px - win_low) / fill_px * 10_000.0)
                    mae_bps_list.append(mae)
                    mfe_bps_list.append(mfe)

    horizons_out: dict[str, float | None] = {}
    weighted_out: dict[str, float | None] = {}
    maker_out: dict[str, float | None] = {}
    taker_out: dict[str, float | None] = {}

    for lbl in labels:
        pts = samples[lbl]
        if pts:
            horizons_out[lbl] = round(sum(p[0] for p in pts) / len(pts), 3)
            w_sum = sum(p[1] for p in pts)
            weighted_out[lbl] = round(sum(p[0] * p[1] for p in pts) / w_sum, 3) if w_sum > 0 else horizons_out[lbl]
        else:
            horizons_out[lbl] = None
            weighted_out[lbl] = None

        m_pts = maker_samples[lbl]
        t_pts = taker_samples[lbl]
        maker_out[lbl] = round(sum(m_pts) / len(m_pts), 3) if m_pts else None
        taker_out[lbl] = round(sum(t_pts) / len(t_pts), 3) if t_pts else None

    available = any(v is not None for v in horizons_out.values())
    m5 = horizons_out.get('+5m')
    m1 = horizons_out.get('+1m')
    ref_markout = m5 if m5 is not None else m1
    # Positive adverse_drift_bps indicates unfavorable post-fill price movement (matching telemetry.schema.json)
    adverse_drift_bps = round(max(0.0, -ref_markout), 3) if ref_markout is not None else None

    return {
        'available': available,
        'evaluated_fills': evaluated_fills,
        'total_fills': len(fills),
        'horizons': horizons_out,
        'notional_weighted_horizons': weighted_out,
        'maker_horizons': maker_out,
        'taker_horizons': taker_out,
        'adverse_drift_bps': adverse_drift_bps,
        'avg_mae_bps': round(sum(mae_bps_list) / len(mae_bps_list), 3) if mae_bps_list else None,
        'avg_mfe_bps': round(sum(mfe_bps_list) / len(mfe_bps_list), 3) if mfe_bps_list else None,
    }