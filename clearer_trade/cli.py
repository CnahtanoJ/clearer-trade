'''Command-line interface for clearer-trade verification and telemetry checks.'''

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__
from .telemetry import validate_telemetry_payload, verify_attestation


def _load_json(path_str: str) -> Any:
    path = Path(path_str)
    if not path.is_file():
        raise FileNotFoundError(f'File not found: {path}')
    with path.open('r', encoding='utf-8') as handle:
        return json.load(handle)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='clearer-trade',
        description='Post-trade execution auditing and zero-leakage telemetry verification.',
    )
    parser.add_argument(
        '--version',
        action='version',
        version=f'%(prog)s {__version__}',
    )
    subparsers = parser.add_subparsers(dest='command', required=True)

    verify_parser = subparsers.add_parser(
        'verify',
        help='Verify a ledger.json + salt against a telemetry.json payload.',
    )
    verify_parser.add_argument(
        'ledger',
        help='Path to raw ledger JSON file used to compute the attestation digest.',
    )
    verify_parser.add_argument(
        'telemetry',
        help='Path to published telemetry.json payload.',
    )
    verify_parser.add_argument(
        '--salt',
        default=None,
        help='Attestation salt (falls back to LEDGER_SALT environment variable).',
    )
    verify_parser.add_argument(
        '--no-strict-anonymization',
        action='store_true',
        help='Allow non-anonymized asset aliases when validating internal/client reports.',
    )
    verify_parser.add_argument(
        '--json',
        action='store_true',
        dest='as_json',
        help='Emit machine-readable JSON output.',
    )
    return parser


def _run_verify(args: argparse.Namespace) -> int:
    salt = args.salt if args.salt is not None else os.environ.get('LEDGER_SALT')
    if not isinstance(salt, str) or not salt.strip():
        print('Error: --salt is required (or set LEDGER_SALT environment variable).', file=sys.stderr)
        return 2

    try:
        ledger = _load_json(args.ledger)
        telemetry = _load_json(args.telemetry)
    except (OSError, json.JSONDecodeError) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 2

    if not isinstance(telemetry, dict):
        print('Error: telemetry JSON must be an object.', file=sys.stderr)
        return 2

    strict_anonymization = not bool(args.no_strict_anonymization)
    schema_error: str | None = None
    try:
        validate_telemetry_payload(telemetry, strict_anonymization=strict_anonymization)
        schema_valid = True
    except (ValueError, TypeError, KeyError) as exc:
        schema_valid = False
        schema_error = str(exc)

    attestation_valid = False
    attestation_error: str | None = None
    try:
        attestation_valid = verify_attestation(ledger, salt, telemetry)
        if not attestation_valid:
            attestation_error = 'SHA-256 attestation digest mismatch.'
    except ValueError as exc:
        attestation_error = str(exc)

    verified = schema_valid and attestation_valid
    meta = telemetry.get('meta') if isinstance(telemetry.get('meta'), dict) else {}

    result: dict[str, Any] = {
        'verified': verified,
        'schema_valid': schema_valid,
        'attestation_valid': attestation_valid,
        'node_id': meta.get('node_id'),
        'schema_version': meta.get('schema_version'),
        'attestation_sha256': meta.get('attestation_sha256'),
    }
    if schema_error:
        result['schema_error'] = schema_error
    if attestation_error:
        result['attestation_error'] = attestation_error

    if args.as_json:
        print(json.dumps(result, indent=2))
    else:
        status = 'VERIFIED' if verified else 'FAILED'
        print(f'[{status}] clearer-trade attestation check')
        if result['node_id']:
            print(f"  node_id:            {result['node_id']}")
        if result['schema_version']:
            print(f"  schema_version:     {result['schema_version']}")
        print(f"  schema_valid:       {schema_valid}")
        if schema_error:
            print(f"  schema_error:       {schema_error}")
        print(f"  attestation_valid:  {attestation_valid}")
        if attestation_error:
            print(f"  attestation_error:  {attestation_error}")

    return 0 if verified else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == 'verify':
        return _run_verify(args)
    parser.error(f'Unknown command: {args.command}')
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
