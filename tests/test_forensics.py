import unittest

from clearer_trade import (
    LEAK_ADVERSE_MARKOUT,
    LEAK_BAGHOLD_ASYMMETRY,
    LEAK_FUNDING_DRAG,
    LEAK_REVENGE_SIZING,
    LEAK_TAKER_SWEEP,
    compute_funding_alignment,
    compute_hold_time_decay,
    compute_pnl_waterfall,
    compute_post_fill_markout,
    compute_revenge_sizing,
    run_forensic_audit,
)

BASE_TS = 1_760_000_000_000  # Epoch ms anchor


def _make_1m_candles(start_ms: int, closes: list[float]) -> list[dict]:
    bars = []
    for idx, px in enumerate(closes):
        bars.append(
            {
                't': start_ms + idx * 60_000,
                'o': str(px),
                'h': str(px * 1.001),
                'l': str(px * 0.998),
                'c': str(px),
            }
        )
    return bars


class TestForensics(unittest.TestCase):
    def test_pnl_waterfall_reconciles_hl_fills_and_funding(self) -> None:
        fills = [
            {
                'coin': 'ETH',
                'px': '2500.0',
                'sz': '4.0',
                'side': 'B',
                'dir': 'Open Long',
                'time': BASE_TS,
                'startPosition': '0.0',
                'closedPnl': '0.0',
                'crossed': True,
                'fee': '3.50',
                'builderFee': '0.50',
            },
            {
                'coin': 'ETH',
                'px': '2550.0',
                'sz': '4.0',
                'side': 'A',
                'dir': 'Close Long',
                'time': BASE_TS + 600_000,
                'startPosition': '4.0',
                'closedPnl': '200.0',
                'crossed': False,
                'fee': '-0.30',
            },
        ]
        funding = [
            {'time': BASE_TS + 300_000, 'delta': {'type': 'funding', 'coin': 'ETH', 'usdc': '-12.20', 'fundingRate': '0.0002'}},
            {'time': BASE_TS + 500_000, 'delta': {'type': 'funding', 'coin': 'ETH', 'usdc': '2.00', 'fundingRate': '-0.00005'}},
        ]

        wf = compute_pnl_waterfall(fills, funding=funding)
        self.assertEqual(wf['gross_strategy_pnl'], 200.0)
        self.assertEqual(wf['taker_fee_bleed'], 4.0)
        self.assertEqual(wf['maker_rebates'], 0.3)
        self.assertEqual(wf['hourly_funding_drag'], 10.2)
        # 200.0 - 4.0 + 0.3 - 10.2 = 186.1
        self.assertAlmostEqual(wf['net_realized_pnl'], 186.1, places=4)
        self.assertEqual(wf['maker_fill_ratio'], 0.5)
        self.assertTrue(wf['funding_available'])

    def test_pnl_waterfall_csv_without_funding_marks_na(self) -> None:
        wf = compute_pnl_waterfall([{'pnl': '120.0', 'px': '100', 'sz': '1'}], funding=None)
        self.assertFalse(wf['funding_available'])
        self.assertIsNone(wf['hourly_funding_drag'])
        self.assertEqual(wf['net_realized_pnl'], 120.0)

    def test_post_fill_markout_directional_bps(self) -> None:
        # Price drops from 100.0 -> 99.90 (-10 bps for buy) at +1m, 99.50 (-50 bps) at +5m, 99.00 (-100 bps) at +15m
        closes = [100.0] * 20
        closes[1] = 99.90
        closes[5] = 99.50
        closes[15] = 99.00
        candles = {'SOL': _make_1m_candles(BASE_TS, closes)}

        buy_fill = [{'coin': 'SOL', 'time': BASE_TS, 'px': '100.0', 'sz': '10', 'side': 'B', 'crossed': True}]
        mo_buy = compute_post_fill_markout(buy_fill, candles_by_coin=candles)
        self.assertTrue(mo_buy['available'])
        self.assertAlmostEqual(mo_buy['horizons']['+1m'], -10.0, places=2)
        self.assertAlmostEqual(mo_buy['horizons']['+5m'], -50.0, places=2)
        self.assertAlmostEqual(mo_buy['horizons']['+15m'], -100.0, places=2)
        self.assertAlmostEqual(mo_buy['adverse_drift_bps'], 50.0, places=2)

        # Selling at 100.0 before a drop to 99.50 is +50 bps favorable markout
        sell_fill = [{'coin': 'SOL', 'time': BASE_TS, 'px': '100.0', 'sz': '10', 'side': 'A', 'crossed': False}]
        mo_sell = compute_post_fill_markout(sell_fill, candles_by_coin=candles)
        self.assertAlmostEqual(mo_sell['horizons']['+5m'], 50.0, places=2)
        self.assertEqual(mo_sell['adverse_drift_bps'], 0.0)

    def test_hold_time_revenge_and_funding_diagnostics(self) -> None:
        fills = [
            # Winner held 60s
            {'coin': 'BTC', 'time': BASE_TS, 'px': '100000', 'sz': '0.1', 'side': 'B', 'dir': 'Open Long', 'startPosition': '0', 'closedPnl': '0'},
            {'coin': 'BTC', 'time': BASE_TS + 60_000, 'px': '100200', 'sz': '0.1', 'side': 'A', 'dir': 'Close Long', 'startPosition': '0.1', 'closedPnl': '20'},
            # Loser held 300s (5x winner duration -> baghold asymmetry = 5.0)
            {'coin': 'BTC', 'time': BASE_TS + 120_000, 'px': '100000', 'sz': '0.1', 'side': 'B', 'dir': 'Open Long', 'startPosition': '0', 'closedPnl': '0'},
            {'coin': 'BTC', 'time': BASE_TS + 420_000, 'px': '99500', 'sz': '0.1', 'side': 'A', 'dir': 'Close Long', 'startPosition': '0.1', 'closedPnl': '-50'},
            # Revenge spike: 3 minutes after loss, opens 0.3 BTC (3.0x normal 0.1 BTC notional)
            {'coin': 'BTC', 'time': BASE_TS + 600_000, 'px': '100000', 'sz': '0.3', 'side': 'B', 'dir': 'Open Long', 'startPosition': '0', 'closedPnl': '0'},
        ]
        funding = [
            {'time': BASE_TS + 50_000, 'delta': {'coin': 'BTC', 'usdc': '-15.0', 'fundingRate': '0.00025'}},
        ]

        ht = compute_hold_time_decay(fills)
        self.assertEqual(ht['baghold_asymmetry_ratio'], 5.0)

        rev = compute_revenge_sizing(fills)
        self.assertEqual(rev['revenge_cluster_count'], 1)
        self.assertGreaterEqual(rev['max_spike_multiplier'], 3.0)

        fa = compute_funding_alignment(fills, funding=funding)
        self.assertTrue(fa['available'])
        self.assertEqual(fa['crowded_notional_pct'], 100.0)

    def test_deterministic_dyno_grades(self) -> None:
        # 1. S-CLASS: 100% maker, positive PnL, zero leaks
        s_fills = [
            {'coin': 'ETH', 'time': BASE_TS, 'px': '3000', 'sz': '1', 'side': 'B', 'dir': 'Open Long', 'startPosition': '0', 'closedPnl': '0', 'crossed': False, 'fee': '-0.3'},
            {'coin': 'ETH', 'time': BASE_TS + 120_000, 'px': '3030', 'sz': '1', 'side': 'A', 'dir': 'Close Long', 'startPosition': '1', 'closedPnl': '30', 'crossed': False, 'fee': '-0.3'},
        ]
        res_s = run_forensic_audit(s_fills, funding=[])
        self.assertEqual(res_s['dyno_grade'], 'S-CLASS')
        self.assertEqual(res_s['leak_codes'], [])

        # 2. TAKER DONOR: 100% taker sweep bleeding fees
        t_fills = [
            {'coin': 'ETH', 'time': BASE_TS, 'px': '3000', 'sz': '10', 'side': 'B', 'dir': 'Open Long', 'startPosition': '0', 'closedPnl': '0', 'crossed': True, 'fee': '12.0'},
            {'coin': 'ETH', 'time': BASE_TS + 120_000, 'px': '3005', 'sz': '10', 'side': 'A', 'dir': 'Close Long', 'startPosition': '10', 'closedPnl': '50', 'crossed': True, 'fee': '12.0'},
        ]
        res_t = run_forensic_audit(t_fills, funding=[])
        self.assertEqual(res_t['dyno_grade'], 'TAKER DONOR')
        self.assertIn(LEAK_TAKER_SWEEP, res_t['leak_codes'])

        # 3. FUNDING VICTIM: maker execution, but funding drag > 25% of gross PnL
        f_funding = [{'time': BASE_TS + 60_000, 'delta': {'coin': 'ETH', 'usdc': '-15.0', 'fundingRate': '0.0003'}}]
        res_f = run_forensic_audit(s_fills, funding=f_funding)
        self.assertEqual(res_f['dyno_grade'], 'FUNDING VICTIM')
        self.assertIn(LEAK_FUNDING_DRAG, res_f['leak_codes'])

        # 4. BLOWN ENGINE: multiple simultaneous leaks (taker + adverse markout + revenge + baghold)
        closes = [100.0] * 20
        closes[1] = 99.4
        closes[5] = 99.0
        b_fills = [
            {'coin': 'WLD', 'time': BASE_TS, 'px': '100', 'sz': '10', 'side': 'B', 'dir': 'Open Long', 'startPosition': '0', 'closedPnl': '0', 'crossed': True, 'fee': '5.0'},
            {'coin': 'WLD', 'time': BASE_TS + 60_000, 'px': '101', 'sz': '10', 'side': 'A', 'dir': 'Close Long', 'startPosition': '10', 'closedPnl': '10', 'crossed': True, 'fee': '5.0'},
            {'coin': 'WLD', 'time': BASE_TS + 120_000, 'px': '100', 'sz': '10', 'side': 'B', 'dir': 'Open Long', 'startPosition': '0', 'closedPnl': '0', 'crossed': True, 'fee': '5.0'},
            {'coin': 'WLD', 'time': BASE_TS + 420_000, 'px': '98', 'sz': '10', 'side': 'A', 'dir': 'Close Long', 'startPosition': '10', 'closedPnl': '-20', 'crossed': True, 'fee': '5.0'},
            {'coin': 'WLD', 'time': BASE_TS + 480_000, 'px': '100', 'sz': '30', 'side': 'B', 'dir': 'Open Long', 'startPosition': '0', 'closedPnl': '0', 'crossed': True, 'fee': '15.0'},
        ]
        res_b = run_forensic_audit(b_fills, funding=[], candles_by_coin={'WLD': _make_1m_candles(BASE_TS, closes)})
        self.assertEqual(res_b['dyno_grade'], 'BLOWN ENGINE')
        self.assertIn(LEAK_TAKER_SWEEP, res_b['leak_codes'])
        self.assertIn(LEAK_ADVERSE_MARKOUT, res_b['leak_codes'])
        self.assertIn(LEAK_REVENGE_SIZING, res_b['leak_codes'])
        self.assertIn(LEAK_BAGHOLD_ASYMMETRY, res_b['leak_codes'])


if __name__ == '__main__':
    unittest.main()
