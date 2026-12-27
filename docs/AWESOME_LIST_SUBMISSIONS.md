# Awesome-List Submission Drafts

Ready-to-submit entries and PR descriptions for listing [clearer.trade](https://clearer.trade) and [CnahtanoJ/clearer-trade](https://github.com/CnahtanoJ/clearer-trade).

---

## 1. `awesome-hyperliquid`

**One-line entry:**
```markdown
- [clearer.trade](https://clearer.trade) ([GitHub](https://github.com/CnahtanoJ/clearer-trade)) - Open-source, zero-dependency Python post-trade execution auditor and SHA-256 attested telemetry toolkit (PnL waterfall, maker/taker fee bleed, hourly funding drag, post-fill markout, and behavioral leak diagnostics).
```

**PR title:** `Add clearer.trade (post-trade execution audit & telemetry)`

**PR body:**
> Adds [clearer.trade](https://clearer.trade) and its MIT-licensed, zero-dependency Python package [`CnahtanoJ/clearer-trade`](https://github.com/CnahtanoJ/clearer-trade).
>
> Features relevant to Hyperliquid traders and builders:
> - Decomposes `userFillsByTime` and funding records into a True PnL Waterfall (gross PnL, taker fee bleed, maker rebates, hourly funding drag).
> - Computes directional post-fill markout (`+1m`, `+5m`, `+15m`) and behavioral leak diagnostics (baghold asymmetry, revenge sizing, crowded funding alignment).
> - Generates and verifies zero-leakage, SHA-256 attested `v1.0.0` telemetry payloads (`clearer-trade verify ledger.json telemetry.json --salt ...`).
> - Includes a zero-dependency stdio MCP server (`clearer-trade-mcp`).

---

## 2. `awesome-quant`

**One-line entry:**
```markdown
- [clearer-trade](https://github.com/CnahtanoJ/clearer-trade) - Pure-Python, zero-dependency post-trade execution auditing, cashflow-adjusted TWR benchmarking, markout analysis, and SHA-256 attested telemetry library with CLI and MCP server.
```

**PR title:** `Add clearer-trade (post-trade execution auditing & TWR telemetry)`

**PR body:**
> Adds [`clearer-trade`](https://github.com/CnahtanoJ/clearer-trade) (MIT, pure Python 3.11+, zero external dependencies).
>
> Provides primitives for cashflow-adjusted Time-Weighted Return (TWR) rebasing, Sharpe/Sortino/max drawdown summaries, maker/taker execution hygiene, directional post-fill markout, PnL waterfall attribution, and constant-time SHA-256 ledger attestation (`clearer-trade verify`). Companion web platform: https://clearer.trade.

---

## 3. `awesome-systematic-trading`

**One-line entry:**
```markdown
- [clearer-trade](https://github.com/CnahtanoJ/clearer-trade) - Zero-dependency Python toolkit for systematic post-trade execution auditing, TWR benchmarking, post-fill markout, funding drag attribution, and zero-leakage SHA-256 telemetry attestation. ([Platform](https://clearer.trade))
```

**PR title:** `Add clearer-trade for post-trade execution auditing`

**PR body:**
> Adds [`clearer-trade`](https://github.com/CnahtanoJ/clearer-trade) (MIT, pure Python 3.11+, zero external dependencies) and its reference platform [clearer.trade](https://clearer.trade).
>
> Helps systematic teams audit live execution quality (maker ratio, MAE/MFE, adverse markout, taker/funding drag, behavioral leak detection) and publish verifiable, zero-leakage TWR telemetry without exposing alpha signals, raw tickers, or wallet addresses.
