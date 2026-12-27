---
name: clearer-trade
description: Audit post-trade execution quality, verify SHA-256 attested telemetry payloads, and detect fee/funding/markout/behavioral leaks using the zero-dependency clearer-trade library, CLI, and MCP server.
---

# clearer-trade Agent Skill

Use `clearer-trade` for post-trade execution auditing, Hyperliquid/perp fill diagnostics, cashflow-adjusted TWR benchmarking, and zero-leakage SHA-256 telemetry attestation.

## Installation

```bash
pip install clearer-trade
```

## CLI Verification (for auditors)

Verify that a published `telemetry.json` payload matches raw `ledger.json` records and the shared salt:

```bash
clearer-trade verify ledger.json telemetry.json --salt "$LEDGER_SALT"
```

Add `--json` for machine-readable output or `--no-strict-anonymization` for internal non-anonymized reports.

## MCP Server

Configure any MCP client to launch the zero-dependency stdio server:

```json
{
  "mcpServers": {
    "clearer-trade": {
      "command": "clearer-trade-mcp"
    }
  }
}
```

### Available Tools
- `verify_attestation` — Constant-time SHA-256 verification of raw ledger records + salt against a digest or full payload.
- `validate_telemetry_payload` — Validate a `v1.0.0` telemetry payload for schema invariants, `T+24h` delay, and zero `0x...` address leaks.
- `build_telemetry_payload` — Assemble and validate a zero-leakage `v1.0.0` telemetry payload.
- `run_forensic_audit` — Run PnL waterfall, post-fill markout (`+1m`, `+5m`, `+15m`), hold-time decay, revenge sizing, funding alignment, and deterministic execution grading.
- `compute_twr_summary` — Compute total return, max drawdown, annualized Sharpe, and Sortino from a TWR curve or daily records.
