'''True PnL Waterfall attribution: Gross Strategy PnL -> Fees/Rebates -> Funding -> Net.'''

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

TAKER_TAGS = frozenset({'taker', 'ioc', 'market', 'cross', 'crossed', 'remove'})
MAKER_TAGS = frozenset({'maker', 'alo', 'post_only', 'post-only', 'add', 'limit_maker'})


def to_float(value: Any, default: float = 0.0) -> float:
    '''Convert string/numeric fields safely to finite floats.'''
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
        return num if math.isfinite(num) else default
    except (TypeError, ValueError):
        return default


def has_numeric_field(record: Mapping[str, Any], keys: Sequence[str]) -> bool:
    for key in keys:
        val = record.get(key)
        if val is not None and val != '' and not isinstance(val, bool):
            try:
                if math.isfinite(float(val)):
                    return True
            except (TypeError, ValueError):
                continue
    return False


def classify_fill_is_taker(fill: Mapping[str, Any]) -> bool | None:
    '''Return True for taker, False for maker, or None if unclassified.'''
    if 'crossed' in fill and fill['crossed'] is not None:
        raw = fill['crossed']
        if isinstance(raw, bool):
            return raw
        s = str(raw).strip().lower()
        if s in {'true', '1', 'yes', 'taker'}:
            return True
        if s in {'false', '0', 'no', 'maker'}:
            return False

    if 'is_maker' in fill and fill['is_maker'] is not None:
        raw = fill['is_maker']
        if isinstance(raw, bool):
            return not raw
        s = str(raw).strip().lower()
        if s in {'true', '1', 'yes'}:
            return False
        if s in {'false', '0', 'no'}:
            return True

    for key in ('liquidity', 'role', 'order_type', 'maker_taker'):
        val = fill.get(key)
        if isinstance(val, str):
            norm = val.strip().lower()
            if norm in TAKER_TAGS:
                return True
            if norm in MAKER_TAGS:
                return False

    # Negative fee is an exchange maker rebate
    fee_val = to_float(fill.get('fee', fill.get('commission')), 0.0)
    if fee_val < 0.0:
        return False
    return None


def extract_fill_notional(fill: Mapping[str, Any]) -> float:
    if has_numeric_field(fill, ('notional', 'notional_usd', 'ntl')):
        for k in ('notional', 'notional_usd', 'ntl'):
            if fill.get(k) is not None:
                return abs(to_float(fill.get(k)))
    px = abs(to_float(fill.get('px', fill.get('price', fill.get('entry_price'))), 0.0))
    sz = abs(to_float(fill.get('sz', fill.get('size', fill.get('qty'))), 0.0))
    return px * sz


def compute_pnl_waterfall(
    fills: Sequence[Mapping[str, Any]],
    funding: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    '''Decompose execution PnL into gross alpha, taker fee bleed, maker rebates, and funding drag.'''
    gross_pnl = 0.0
    taker_fee_bleed = 0.0
    maker_fee_paid = 0.0
    maker_rebates = 0.0
    builder_fee_bleed = 0.0

    total_fills = len(fills)
    maker_fills = 0
    taker_fills = 0
    total_notional = 0.0
    maker_notional = 0.0
    taker_notional = 0.0

    fees_available = any(
        has_numeric_field(f, ('fee', 'commission', 'trading_fee', 'builderFee', 'builder_fee'))
        for f in fills
    )
    inline_funding_present = any(
        has_numeric_field(f, ('funding', 'funding_fee', 'funding_pnl'))
        for f in fills
    )
    inline_funding_net = 0.0

    for fill in fills:
        # Hyperliquid closedPnl is gross of fees; CSVs may provide closedPnl, gross_pnl, or pnl.
        if has_numeric_field(fill, ('closedPnl', 'gross_pnl')):
            raw_pnl = to_float(
                fill.get('closedPnl') if fill.get('closedPnl') is not None else fill.get('gross_pnl')
            )
        else:
            raw_pnl = to_float(fill.get('pnl'), 0.0)
        gross_pnl += raw_pnl

        ntl = extract_fill_notional(fill)
        total_notional += ntl

        is_taker = classify_fill_is_taker(fill)
        if is_taker is True:
            taker_fills += 1
            taker_notional += ntl
        elif is_taker is False:
            maker_fills += 1
            maker_notional += ntl

        fee_raw = to_float(
            fill.get('fee')
            if fill.get('fee') is not None
            else fill.get('commission', fill.get('trading_fee')),
            0.0,
        )
        builder_raw = abs(to_float(fill.get('builderFee', fill.get('builder_fee')), 0.0))

        if fee_raw < 0.0:
            maker_rebates += abs(fee_raw)
        elif fee_raw > 0.0:
            if is_taker is False:
                maker_fee_paid += fee_raw
            else:
                taker_fee_bleed += fee_raw

        if builder_raw > 0.0:
            builder_fee_bleed += builder_raw
            taker_fee_bleed += builder_raw

        if inline_funding_present:
            if fill.get('funding_pnl') is not None:
                inline_funding_net += to_float(fill.get('funding_pnl'))
            elif fill.get('funding') is not None:
                inline_funding_net += to_float(fill.get('funding'))
            elif fill.get('funding_fee') is not None:
                # Convention: positive funding_fee in CSV means fee paid
                inline_funding_net -= to_float(fill.get('funding_fee'))

    funding_available = funding is not None or inline_funding_present
    funding_paid_usd = 0.0
    funding_received_usd = 0.0
    net_funding_pnl: float | None = None
    hourly_funding_drag: float | None = None

    if funding is not None:
        net_f = 0.0
        for rec in funding:
            delta = rec.get('delta') if isinstance(rec.get('delta'), Mapping) else rec
            usdc = to_float(delta.get('usdc', delta.get('funding_pnl', delta.get('amount'))), 0.0)
            net_f += usdc
            if usdc < 0.0:
                funding_paid_usd += abs(usdc)
            elif usdc > 0.0:
                funding_received_usd += usdc
        net_funding_pnl = round(net_f, 4)
        hourly_funding_drag = round(-net_f, 4)
    elif inline_funding_present:
        net_funding_pnl = round(inline_funding_net, 4)
        hourly_funding_drag = round(-inline_funding_net, 4)
        if inline_funding_net < 0:
            funding_paid_usd = round(abs(inline_funding_net), 4)
        else:
            funding_received_usd = round(inline_funding_net, 4)

    classified_fills = maker_fills + taker_fills
    maker_ratio: float | None = (
        round(maker_fills / classified_fills, 4) if classified_fills > 0 else None
    )
    taker_ratio: float | None = (
        round(taker_fills / classified_fills, 4) if classified_fills > 0 else None
    )

    total_fee_paid = taker_fee_bleed + maker_fee_paid
    net_fee_drag = total_fee_paid - maker_rebates
    funding_drag_num = hourly_funding_drag if hourly_funding_drag is not None else 0.0
    net_realized_pnl = gross_pnl - net_fee_drag - funding_drag_num
    fee_drag_bps = (net_fee_drag / total_notional * 10_000.0) if total_notional > 0 else 0.0

    return {
        'gross_strategy_pnl': round(gross_pnl, 4),
        'taker_fee_bleed': round(taker_fee_bleed, 4),
        'maker_fee_paid': round(maker_fee_paid, 4),
        'builder_fee_bleed': round(builder_fee_bleed, 4),
        'maker_rebates': round(maker_rebates, 4),
        'net_fee_drag': round(net_fee_drag, 4),
        'hourly_funding_drag': hourly_funding_drag,
        'net_funding_pnl': net_funding_pnl,
        'funding_paid_usd': round(funding_paid_usd, 4) if funding_available else None,
        'funding_received_usd': round(funding_received_usd, 4) if funding_available else None,
        'net_realized_pnl': round(net_realized_pnl, 4),
        'fees_available': fees_available,
        'funding_available': funding_available,
        'total_fills': total_fills,
        'classified_fills': classified_fills,
        'maker_fills': maker_fills,
        'taker_fills': taker_fills,
        'maker_fill_ratio': maker_ratio,
        'taker_fill_ratio': taker_ratio,
        'total_notional_usd': round(total_notional, 2),
        'maker_notional_usd': round(maker_notional, 2),
        'taker_notional_usd': round(taker_notional, 2),
        'fee_drag_bps': round(fee_drag_bps, 3),
    }