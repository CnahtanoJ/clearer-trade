'''Behavioral pathology diagnostics & deterministic Execution Dyno Grading Engine.'''

from __future__ import annotations

from bisect import bisect_left
from statistics import median
from typing import Any, Mapping, Sequence

from .markout import compute_post_fill_markout, parse_timestamp_ms, resolve_fill_coin, resolve_fill_is_buy
from .waterfall import compute_pnl_waterfall, extract_fill_notional, has_numeric_field, to_float

LEAK_TAKER_SWEEP = 'LEAK_01_TAKER_SWEEP'
LEAK_FUNDING_DRAG = 'LEAK_02_FUNDING_DRAG'
LEAK_ADVERSE_MARKOUT = 'LEAK_03_ADVERSE_MARKOUT'
LEAK_REVENGE_SIZING = 'LEAK_04_REVENGE_SIZING'
LEAK_BAGHOLD_ASYMMETRY = 'LEAK_05_BAGHOLD_ASYMMETRY'


def _extract_realized_pnl(fill: Mapping[str, Any]) -> float:
    if fill.get('closedPnl') is not None:
        return to_float(fill.get('closedPnl'), 0.0)
    return to_float(fill.get('pnl'), 0.0)


def _is_opening_fill(fill: Mapping[str, Any]) -> bool:
    '''Determine if a fill opens or adds to exposure (vs purely closing an open position).'''
    dir_raw = fill.get('dir')
    if isinstance(dir_raw, str):
        d = dir_raw.strip().lower()
        if d.startswith('open') or '>' in d:
            return True
        if d.startswith('close'):
            return False
    # Consolidated CSV trade rows represent full round-trip entries
    if fill.get('closedPnl') is None and has_numeric_field(fill, ('pnl',)):
        return True
    return _extract_realized_pnl(fill) == 0.0


def compute_hold_time_decay(fills: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    '''Compare median/mean hold duration on winning trades vs. losing trades.'''
    win_holds_sec: list[float] = []
    loss_holds_sec: list[float] = []

    # Path 1: Pre-consolidated trade rows carrying duration_minutes / duration_ms / hold_seconds
    has_explicit_duration = any(
        has_numeric_field(f, ('duration_seconds', 'hold_seconds', 'duration_minutes', 'duration_ms'))
        for f in fills
    )
    if has_explicit_duration:
        for f in fills:
            if f.get('is_open') is True:
                continue
            pnl = _extract_realized_pnl(f)
            if pnl == 0.0:
                continue
            if f.get('duration_seconds') is not None or f.get('hold_seconds') is not None:
                sec = to_float(f.get('duration_seconds', f.get('hold_seconds')), 0.0)
            elif f.get('duration_ms') is not None:
                sec = to_float(f.get('duration_ms'), 0.0) / 1000.0
            else:
                sec = to_float(f.get('duration_minutes'), 0.0) * 60.0
            if sec > 0.0:
                if pnl > 0.0:
                    win_holds_sec.append(sec)
                else:
                    loss_holds_sec.append(sec)
    else:
        # Path 2: Reconstruct position lifecycles from chronological L1 fills (Hyperliquid userFillsByTime)
        timed_fills: list[tuple[int, int, Mapping[str, Any]]] = []
        for idx, f in enumerate(fills):
            t_ms = parse_timestamp_ms(f.get('time', f.get('timestamp', f.get('date'))))
            if t_ms is not None:
                timed_fills.append((t_ms, idx, f))
        timed_fills.sort(key=lambda item: (item[0], item[1]))

        open_state: dict[str, tuple[int, float]] = {} # coin -> (entry_ts_ms, signed_pos)
        for t_ms, _, f in timed_fills:
            coin = resolve_fill_coin(f) or 'UNKNOWN'
            sz = abs(to_float(f.get('sz', f.get('size', f.get('qty'))), 0.0))
            is_buy = resolve_fill_is_buy(f)
            signed_delta = sz if is_buy is not False else -sz
            pnl = _extract_realized_pnl(f)
            dir_str = str(f.get('dir') or '').strip().lower()

            if f.get('startPosition') is not None:
                start_pos = to_float(f.get('startPosition'), 0.0)
            else:
                start_pos = open_state.get(coin, (t_ms, 0.0))[1]

            end_pos = start_pos + signed_delta
            prev_entry = open_state.get(coin)

            is_closing = (
                dir_str.startswith('close')
                or '>' in dir_str
                or (abs(start_pos) > 1e-12 and (abs(end_pos) < abs(start_pos) or start_pos * end_pos < 0))
                or pnl != 0.0
            )

            if is_closing and prev_entry is not None and pnl != 0.0:
                hold_sec = max(0.0, (t_ms - prev_entry[0]) / 1000.0)
                if hold_sec > 0.0:
                    if pnl > 0.0:
                        win_holds_sec.append(hold_sec)
                    else:
                        loss_holds_sec.append(hold_sec)

            if abs(end_pos) <= 1e-12:
                open_state.pop(coin, None)
            elif abs(start_pos) <= 1e-12 or (start_pos * end_pos < 0) or prev_entry is None:
                open_state[coin] = (t_ms, end_pos)
            else:
                open_state[coin] = (prev_entry[0], end_pos)

    med_win = round(float(median(win_holds_sec)), 2) if win_holds_sec else None
    med_loss = round(float(median(loss_holds_sec)), 2) if loss_holds_sec else None
    mean_win = round(sum(win_holds_sec) / len(win_holds_sec), 2) if win_holds_sec else None
    mean_loss = round(sum(loss_holds_sec) / len(loss_holds_sec), 2) if loss_holds_sec else None

    ratio: float | None = None
    if med_win is not None and med_loss is not None and med_win > 0:
        ratio = round(med_loss / med_win, 3)

    return {
        'available': bool(win_holds_sec or loss_holds_sec),
        'winning_closes': len(win_holds_sec),
        'losing_closes': len(loss_holds_sec),
        'median_win_hold_sec': med_win,
        'median_loss_hold_sec': med_loss,
        'mean_win_hold_sec': mean_win,
        'mean_loss_hold_sec': mean_loss,
        'baghold_asymmetry_ratio': ratio,
    }


def compute_revenge_sizing(
    fills: Sequence[Mapping[str, Any]],
    window_ms: int = 15 * 60 * 1000,
    spike_threshold: float = 1.5,
) -> dict[str, Any]:
    '''Flag fill clusters where notional size spikes >= 1.5x within 15 minutes of a realized loss.'''
    timed: list[tuple[int, int, Mapping[str, Any]]] = []
    for idx, f in enumerate(fills):
        t_ms = parse_timestamp_ms(f.get('time', f.get('timestamp', f.get('date'))))
        if t_ms is not None:
            timed.append((t_ms, idx, f))
    timed.sort(key=lambda item: (item[0], item[1]))

    prior_notionals: list[float] = []
    last_loss_ts: int | None = None
    last_loss_notional: float = 0.0
    active_cluster_loss_ts: int | None = None

    cluster_count = 0
    flagged_fill_count = 0
    revenge_notional = 0.0
    max_multiplier = 0.0
    events: list[dict[str, Any]] = []

    for t_ms, _, f in timed:
        ntl = extract_fill_notional(f)
        if ntl <= 0.0:
            ntl = abs(to_float(f.get('sz', f.get('size', f.get('qty'))), 0.0))
        pnl = _extract_realized_pnl(f)
        is_entry = _is_opening_fill(f)

        if (
            is_entry
            and ntl > 0.0
            and last_loss_ts is not None
            and 0 <= (t_ms - last_loss_ts) <= window_ms
        ):
            window_hist = prior_notionals[-20:] if prior_notionals else []
            baseline = float(median(window_hist)) if window_hist else last_loss_notional
            if baseline > 0.0:
                mult = ntl / baseline
                if mult >= spike_threshold:
                    flagged_fill_count += 1
                    revenge_notional += ntl
                    if mult > max_multiplier:
                        max_multiplier = mult
                    if active_cluster_loss_ts != last_loss_ts:
                        cluster_count += 1
                        active_cluster_loss_ts = last_loss_ts
                        if len(events) < 10:
                            events.append(
                                {
                                    'coin': resolve_fill_coin(f) or 'UNKNOWN',
                                    'spike_multiplier': round(mult, 2),
                                    'seconds_after_loss': int((t_ms - last_loss_ts) / 1000),
                                    'notional_usd': round(ntl, 2),
                                }
                            )

        if pnl < 0.0:
            last_loss_ts = t_ms
            last_loss_notional = ntl if ntl > 0.0 else last_loss_notional

        if ntl > 0.0 and (active_cluster_loss_ts != last_loss_ts or pnl < 0.0):
            # Keep baseline unpolluted by the revenge spike itself
            prior_notionals.append(ntl)
        elif ntl > 0.0 and not prior_notionals:
            prior_notionals.append(ntl)

    return {
        'available': len(timed) >= 2,
        'revenge_cluster_count': cluster_count,
        'revenge_fill_count': flagged_fill_count,
        'revenge_notional_usd': round(revenge_notional, 2),
        'max_spike_multiplier': round(max_multiplier, 2),
        'events': events,
    }


def compute_funding_alignment(
    fills: Sequence[Mapping[str, Any]],
    funding: Sequence[Mapping[str, Any]] | None = None,
    adverse_rate_threshold: float = 0.0001,
) -> dict[str, Any]:
    '''Percentage of entry notional volume opened while paying >0.01%/hr adverse funding.'''
    if funding is None:
        return {
            'available': False,
            'crowded_notional_pct': None,
            'crowded_epoch_pct': None,
            'evaluated_notional_usd': 0.0,
            'crowded_notional_usd': 0.0,
            'threshold_hourly_pct': round(adverse_rate_threshold * 100.0, 4),
        }

    rates_by_coin: dict[str, tuple[list[int], list[float]]] = {}
    raw_by_coin: dict[str, list[tuple[int, float]]] = {}
    crowded_epochs = 0
    total_epochs = 0

    for rec in funding:
        t_ms = parse_timestamp_ms(rec.get('time', rec.get('timestamp')))
        delta = rec.get('delta') if isinstance(rec.get('delta'), Mapping) else rec
        coin = str(delta.get('coin') or '').strip().upper()
        if not has_numeric_field(delta, ('fundingRate', 'funding_rate')):
            continue
        rate = to_float(delta.get('fundingRate', delta.get('funding_rate')), 0.0)
        usdc = to_float(delta.get('usdc', delta.get('amount')), 0.0)
        total_epochs += 1
        if usdc < 0.0 and abs(rate) > adverse_rate_threshold:
            crowded_epochs += 1
        if t_ms is not None and coin:
            raw_by_coin.setdefault(coin, []).append((t_ms, rate))

    for coin, items in raw_by_coin.items():
        items.sort(key=lambda r: r[0])
        rates_by_coin[coin] = ([r[0] for r in items], [r[1] for r in items])

    evaluated_notional = 0.0
    crowded_notional = 0.0
    max_gap_ms = 2 * 3600 * 1000 # 2h tolerance around hourly funding settlement

    for f in fills:
        if not _is_opening_fill(f):
            continue
        coin = resolve_fill_coin(f).replace('-PERP', '').upper()
        series = rates_by_coin.get(coin)
        t_ms = parse_timestamp_ms(f.get('time', f.get('timestamp', f.get('date'))))
        is_buy = resolve_fill_is_buy(f)
        ntl = extract_fill_notional(f)
        if not series or t_ms is None or is_buy is None or ntl <= 0.0:
            continue

        times, rates = series
        idx = bisect_left(times, t_ms)
        best_rate: float | None = None
        best_dist = max_gap_ms + 1
        for cand in (idx - 1, idx):
            if 0 <= cand < len(times):
                dist = abs(times[cand] - t_ms)
                if dist <= max_gap_ms and dist < best_dist:
                    best_dist = dist
                    best_rate = rates[cand]

        if best_rate is not None:
            evaluated_notional += ntl
            is_adverse_crowded = (is_buy and best_rate > adverse_rate_threshold) or (
                (not is_buy) and best_rate < -adverse_rate_threshold
            )
            if is_adverse_crowded:
                crowded_notional += ntl

    crowded_epoch_pct = round((crowded_epochs / total_epochs) * 100.0, 2) if total_epochs > 0 else 0.0
    if evaluated_notional > 0.0:
        crowded_notional_pct = round((crowded_notional / evaluated_notional) * 100.0, 2)
    else:
        crowded_notional_pct = crowded_epoch_pct

    return {
        'available': True,
        'crowded_notional_pct': crowded_notional_pct,
        'crowded_epoch_pct': crowded_epoch_pct,
        'evaluated_notional_usd': round(evaluated_notional, 2),
        'crowded_notional_usd': round(crowded_notional, 2),
        'threshold_hourly_pct': round(adverse_rate_threshold * 100.0, 4),
    }


def grade_execution_dyno(
    waterfall: Mapping[str, Any],
    markout: Mapping[str, Any],
    hold_time: Mapping[str, Any],
    revenge: Mapping[str, Any],
    funding_alignment: Mapping[str, Any],
) -> dict[str, Any]:
    '''Emit deterministic leak codes and assign an Execution Dyno Grade.'''
    leaks: list[dict[str, Any]] = []

    gross = to_float(waterfall.get('gross_strategy_pnl'), 0.0)
    net_pnl = to_float(waterfall.get('net_realized_pnl'), 0.0)
    taker_bleed = to_float(waterfall.get('taker_fee_bleed'), 0.0)
    total_ntl = to_float(waterfall.get('total_notional_usd'), 0.0)
    maker_ratio = waterfall.get('maker_fill_ratio')
    taker_bleed_bps = (taker_bleed / total_ntl * 10_000.0) if total_ntl > 0 else 0.0
    taker_bleed_of_gross = (taker_bleed / abs(gross)) if abs(gross) > 0 else 0.0

    # LEAK_01: Taker Sweep / Fee Bleed
    if (
        (maker_ratio is not None and maker_ratio < 0.55)
        or (taker_bleed > 0 and abs(gross) > 0 and taker_bleed_of_gross > 0.25)
        or taker_bleed_bps > 3.2
    ):
        maker_pct_str = f'{maker_ratio * 100:.1f}% maker' if maker_ratio is not None else 'heavy fee drag'
        leaks.append(
            {
                'code': LEAK_TAKER_SWEEP,
                'severity': 'CRITICAL',
                'title': 'Aggressive Taker Fee Bleed',
                'detail': f'Spread-crossing execution ({maker_pct_str}) bled ${taker_bleed:,.2f} in taker fees ({taker_bleed_bps:.2f} bps).',
                'impact_usd': round(taker_bleed, 2),
                'impact_bps': round(taker_bleed_bps, 2),
            }
        )

    # LEAK_02: Hourly Funding Drag
    funding_drag = waterfall.get('hourly_funding_drag')
    funding_ratio_of_gross = (
        (float(funding_drag) / abs(gross))
        if (funding_drag is not None and float(funding_drag) > 0 and abs(gross) > 0)
        else 0.0
    )
    crowded_pct = funding_alignment.get('crowded_notional_pct')
    if funding_drag is not None and float(funding_drag) > 0 and (
        funding_ratio_of_gross > 0.25
        or (crowded_pct is not None and float(crowded_pct) > 40.0)
    ):
        leaks.append(
            {
                'code': LEAK_FUNDING_DRAG,
                'severity': 'CRITICAL' if funding_ratio_of_gross > 0.25 else 'WARNING',
                'title': 'Crowded Hourly Funding Drag',
                'detail': f'Net hourly funding bled ${float(funding_drag):,.2f} ({funding_ratio_of_gross * 100:.1f}% of gross PnL).',
                'impact_usd': round(float(funding_drag), 2),
                'impact_bps': None,
            }
        )

    # LEAK_03: Post-Fill Adverse Markout
    horizons = markout.get('horizons') or {}
    m1 = horizons.get('+1m')
    m5 = horizons.get('+5m')
    if markout.get('available') and (
        (m1 is not None and float(m1) < -3.0)
        or (m5 is not None and float(m5) < -4.0)
    ):
        worst = m5 if (m5 is not None and (m1 is None or float(m5) < float(m1))) else m1
        leaks.append(
            {
                'code': LEAK_ADVERSE_MARKOUT,
                'severity': 'CRITICAL',
                'title': 'Toxic Queue / Post-Fill Adverse Markout',
                'detail': f'Fills immediately decayed against entry (+1m: {m1} bps, +5m: {m5} bps).',
                'impact_usd': None,
                'impact_bps': round(abs(float(worst or 0.0)), 2),
            }
        )

    # LEAK_04: Revenge Sizing
    rev_clusters = int(revenge.get('revenge_cluster_count') or 0)
    rev_max_mult = to_float(revenge.get('max_spike_multiplier'), 0.0)
    if rev_clusters >= 2 or (rev_clusters >= 1 and rev_max_mult >= 2.2):
        leaks.append(
            {
                'code': LEAK_REVENGE_SIZING,
                'severity': 'CRITICAL' if rev_clusters >= 2 else 'WARNING',
                'title': 'Post-Loss Revenge Sizing Spike',
                'detail': f'Detected {rev_clusters} post-loss size spike(s) up to {rev_max_mult:.2f}x within 15 minutes of a loss.',
                'impact_usd': round(to_float(revenge.get('revenge_notional_usd')), 2),
                'impact_bps': None,
            }
        )

    # LEAK_05: Hold-Time Baghold Asymmetry
    asym = hold_time.get('baghold_asymmetry_ratio')
    if asym is not None and float(asym) >= 1.8:
        leaks.append(
            {
                'code': LEAK_BAGHOLD_ASYMMETRY,
                'severity': 'WARNING' if float(asym) < 3.0 else 'CRITICAL',
                'title': 'Loss-Aversion Baghold Asymmetry',
                'detail': f'Losing positions are held {float(asym):.2f}x longer at median than winning positions.',
                'impact_usd': None,
                'impact_bps': None,
            }
        )

    leak_codes = [item['code'] for item in leaks]
    code_set = set(leak_codes)
    critical_count = sum(1 for item in leaks if item['severity'] == 'CRITICAL')

    if len(code_set) >= 3 or (critical_count >= 2 and net_pnl < 0.0):
        grade = 'BLOWN ENGINE'
    elif LEAK_FUNDING_DRAG in code_set and funding_ratio_of_gross > 0.25:
        grade = 'FUNDING VICTIM'
    elif LEAK_TAKER_SWEEP in code_set:
        grade = 'TAKER DONOR'
    elif (
        len(code_set) == 0
        and maker_ratio is not None
        and float(maker_ratio) >= 0.85
        and (not markout.get('available') or (m5 is None or float(m5) >= -1.5))
    ):
        grade = 'S-CLASS'
    else:
        grade = 'STREET SPEC'

    total_bleed_usd = round(taker_bleed + max(0.0, to_float(funding_drag, 0.0)), 2)

    return {
        'dyno_grade': grade,
        'leak_codes': leak_codes,
        'leaks': leaks,
        'total_execution_bleed_usd': total_bleed_usd,
    }


def run_forensic_audit(
    fills: Sequence[Mapping[str, Any]],
    funding: Sequence[Mapping[str, Any]] | None = None,
    candles_by_coin: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    '''Run the complete clearer.trade forensic suite on raw L1 fills or normalized CSV trades.'''
    waterfall = compute_pnl_waterfall(fills, funding=funding)
    markout = compute_post_fill_markout(fills, candles_by_coin=candles_by_coin)
    hold_time = compute_hold_time_decay(fills)
    revenge = compute_revenge_sizing(fills)
    funding_alignment = compute_funding_alignment(fills, funding=funding)
    verdict = grade_execution_dyno(
        waterfall=waterfall,
        markout=markout,
        hold_time=hold_time,
        revenge=revenge,
        funding_alignment=funding_alignment,
    )
    return {
        'dyno_grade': verdict['dyno_grade'],
        'leak_codes': verdict['leak_codes'],
        'leaks': verdict['leaks'],
        'total_execution_bleed_usd': verdict['total_execution_bleed_usd'],
        'waterfall': waterfall,
        'markout': markout,
        'diagnostics': {
            'hold_time_decay': hold_time,
            'revenge_sizing': revenge,
            'funding_alignment': funding_alignment,
        },
    }