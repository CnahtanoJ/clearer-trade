'''Minimal zero-dependency stdio MCP server for clearer-trade.

Run via `clearer-trade-mcp` or `python -m clearer_trade.mcp_server`.
Speaks newline-delimited JSON-RPC 2.0 over stdin/stdout (MCP stdio transport).
'''

from __future__ import annotations

import json
import sys
from typing import Any, Mapping, TextIO

from . import __version__
from .diagnostics import run_forensic_audit
from .telemetry import (
    build_telemetry_payload,
    compute_twr_series,
    compute_twr_summary,
    validate_telemetry_payload,
    verify_attestation,
)

SUPPORTED_PROTOCOL_VERSION = '2024-11-05'

TOOLS: list[dict[str, Any]] = [
    {
        'name': 'verify_attestation',
        'description': (
            'Verify raw ledger records + salt against a 64-char SHA-256 hex digest '
            'or a full clearer.trade telemetry.json payload.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'raw_records': {
                    'description': 'Raw ledger JSON records used to generate the attestation digest.',
                },
                'salt': {
                    'type': 'string',
                    'description': 'Secret LEDGER_SALT string.',
                },
                'expected': {
                    'description': 'Expected 64-char lowercase SHA-256 hex string or full telemetry payload object.',
                },
            },
            'required': ['raw_records', 'salt', 'expected'],
        },
    },
    {
        'name': 'validate_telemetry_payload',
        'description': (
            'Validate a clearer.trade v1.0.0 telemetry payload for schema compliance, '
            'T+24h delay invariants, finite bounds, and zero 0x... address leakage.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'payload': {
                    'type': 'object',
                    'description': 'Telemetry JSON object to validate.',
                },
                'strict_anonymization': {
                    'type': 'boolean',
                    'default': True,
                    'description': 'Enforce Asset_A/Asset_B alias format when true.',
                },
            },
            'required': ['payload'],
        },
    },
    {
        'name': 'build_telemetry_payload',
        'description': (
            'Build and validate a zero-leakage clearer.trade v1.0.0 telemetry payload '
            'from daily NAV/return records, fills, and salt.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'node_id': {'type': 'string'},
                'daily_records': {'type': 'array', 'items': {'type': 'object'}},
                'fills': {'type': 'array', 'items': {'type': 'object'}},
                'salt': {'type': 'string'},
                'anonymize_symbols': {'type': 'boolean', 'default': True},
                'bucket_size': {'type': 'integer', 'default': 50},
                'region': {'type': 'string'},
                'publication_delay_hours': {'type': 'integer', 'default': 24},
                'tick_stagger_bucket_ms': {'type': 'integer'},
                'decorrelation_cohort': {'type': 'string'},
            },
            'required': ['node_id', 'daily_records', 'fills', 'salt'],
        },
    },
    {
        'name': 'run_forensic_audit',
        'description': (
            'Run post-trade execution diagnostics (PnL waterfall, post-fill markout, '
            'hold-time decay, revenge sizing, funding alignment, and execution grade) '
            'on raw L1 fills or normalized trade rows.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'fills': {
                    'type': 'array',
                    'items': {'type': 'object'},
                    'description': 'Raw execution fills (e.g., Hyperliquid userFillsByTime) or CSV trade rows.',
                },
                'funding': {
                    'type': 'array',
                    'items': {'type': 'object'},
                    'description': 'Optional hourly funding payment records.',
                },
                'candles_by_coin': {
                    'type': 'object',
                    'description': 'Optional mapping of coin symbol to OHLC candle lists for markout computation.',
                },
            },
            'required': ['fills'],
        },
    },
    {
        'name': 'compute_twr_summary',
        'description': (
            'Compute trading days, total return %, max drawdown %, annualized Sharpe, '
            'and annualized Sortino from either an equity_curve or daily_records.'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'equity_curve': {
                    'type': 'array',
                    'items': {'type': 'object'},
                    'description': 'Existing TWR curve from compute_twr_series.',
                },
                'daily_records': {
                    'type': 'array',
                    'items': {'type': 'object'},
                    'description': 'Raw daily records (converted to a TWR curve if equity_curve is omitted).',
                },
                'periods_per_year': {
                    'type': 'integer',
                    'default': 365,
                },
            },
        },
    },
]


def _json_rpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {'jsonrpc': '2.0', 'id': req_id, 'result': result}


def _json_rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': message}}


def call_tool(name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
    '''Dispatch an MCP tool invocation and return structured data.'''
    args = dict(arguments or {})

    if name == 'verify_attestation':
        if 'raw_records' not in args or 'salt' not in args or 'expected' not in args:
            raise ValueError('raw_records, salt, and expected are required.')
        verified = verify_attestation(args['raw_records'], str(args['salt']), args['expected'])
        return {'verified': verified}

    if name == 'validate_telemetry_payload':
        payload = args.get('payload')
        if not isinstance(payload, Mapping):
            raise ValueError('payload must be an object.')
        strict = bool(args.get('strict_anonymization', True))
        validate_telemetry_payload(payload, strict_anonymization=strict)
        return {'valid': True, 'strict_anonymization': strict}

    if name == 'build_telemetry_payload':
        for req in ('node_id', 'daily_records', 'fills', 'salt'):
            if req not in args:
                raise ValueError(f'{req} is required.')
        kwargs: dict[str, Any] = {
            'node_id': str(args['node_id']),
            'daily_records': args['daily_records'],
            'fills': args['fills'],
            'salt': str(args['salt']),
            'anonymize_symbols': bool(args.get('anonymize_symbols', True)),
            'bucket_size': int(args.get('bucket_size', 50)),
            'publication_delay_hours': int(args.get('publication_delay_hours', 24)),
        }
        if args.get('region') is not None:
            kwargs['region'] = str(args['region'])
        if args.get('tick_stagger_bucket_ms') is not None:
            kwargs['tick_stagger_bucket_ms'] = int(args['tick_stagger_bucket_ms'])
        if args.get('decorrelation_cohort') is not None:
            kwargs['decorrelation_cohort'] = str(args['decorrelation_cohort'])
        return build_telemetry_payload(**kwargs)

    if name == 'run_forensic_audit':
        if 'fills' not in args:
            raise ValueError('fills is required.')
        return run_forensic_audit(
            args['fills'],
            funding=args.get('funding'),
            candles_by_coin=args.get('candles_by_coin'),
        )

    if name == 'compute_twr_summary':
        curve = args.get('equity_curve')
        if curve is None and args.get('daily_records') is not None:
            curve = compute_twr_series(args['daily_records'])
        if curve is None:
            raise ValueError('Either equity_curve or daily_records is required.')
        periods = int(args.get('periods_per_year', 365))
        return compute_twr_summary(curve, periods_per_year=periods)

    raise KeyError(f'Unknown tool: {name}')


def handle_message(message: Mapping[str, Any]) -> dict[str, Any] | None:
    '''Handle a single JSON-RPC 2.0 MCP message. Returns None for notifications.'''
    if message.get('jsonrpc') != '2.0' or not isinstance(message.get('method'), str):
        return _json_rpc_error(message.get('id'), -32600, 'Invalid JSON-RPC request.')

    method: str = message['method']
    has_id = 'id' in message
    req_id = message.get('id')
    params = message.get('params') if isinstance(message.get('params'), Mapping) else {}

    # Notifications (no id) never get a response.
    if not has_id or method.startswith('notifications/'):
        return None

    if method == 'initialize':
        client_version = params.get('protocolVersion')
        protocol_version = (
            str(client_version) if isinstance(client_version, str) and client_version else SUPPORTED_PROTOCOL_VERSION
        )
        return _json_rpc_result(
            req_id,
            {
                'protocolVersion': protocol_version,
                'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {
                    'name': 'clearer-trade',
                    'version': __version__,
                },
            },
        )

    if method == 'ping':
        return _json_rpc_result(req_id, {})

    if method == 'tools/list':
        return _json_rpc_result(req_id, {'tools': TOOLS})

    if method == 'tools/call':
        tool_name = params.get('name')
        tool_args = params.get('arguments')
        if not isinstance(tool_name, str) or not tool_name:
            return _json_rpc_error(req_id, -32602, 'tools/call requires a non-empty string "name".')
        if tool_args is not None and not isinstance(tool_args, Mapping):
            return _json_rpc_error(req_id, -32602, 'tools/call "arguments" must be an object.')
        try:
            output = call_tool(tool_name, tool_args)
        except KeyError as exc:
            return _json_rpc_error(req_id, -32601, str(exc))
        except Exception as exc:
            return _json_rpc_result(
                req_id,
                {
                    'content': [{'type': 'text', 'text': str(exc)}],
                    'isError': True,
                },
            )
        return _json_rpc_result(
            req_id,
            {
                'content': [{'type': 'text', 'text': json.dumps(output, indent=2)}],
                'isError': False,
            },
        )

    return _json_rpc_error(req_id, -32601, f'Method not found: {method}')


def serve_stdio(stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    '''Run the MCP server loop over stdio using newline-delimited JSON-RPC 2.0.'''
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout

    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            out_stream.write(json.dumps(_json_rpc_error(None, -32700, f'Parse error: {exc}')) + '\n')
            out_stream.flush()
            continue

        if not isinstance(message, Mapping):
            out_stream.write(json.dumps(_json_rpc_error(None, -32600, 'Request must be a JSON object.')) + '\n')
            out_stream.flush()
            continue

        response = handle_message(message)
        if response is not None:
            out_stream.write(json.dumps(response) + '\n')
            out_stream.flush()

    return 0


def main() -> int:
    return serve_stdio()


if __name__ == '__main__':
    raise SystemExit(main())
