import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from clearer_trade import build_telemetry_payload
from clearer_trade.cli import main as cli_main
from clearer_trade.mcp_server import handle_message, serve_stdio


class TestCliVerify(unittest.TestCase):
    def setUp(self) -> None:
        self.daily = [{'date': '2026-11-15', 'daily_return_pct': 0.5}]
        self.fills = [{'symbol': 'BTC-PERP', 'is_maker': True, 'mae_bps': 3.2, 'mfe_bps': 12.4, 'adverse_drift_bps': 0.8}]
        self.ledger = {'daily_records': self.daily, 'fills': self.fills}
        self.salt = 'auditor-secret-salt'
        self.payload = build_telemetry_payload(
            node_id='clear-alpha-ref-01',
            daily_records=self.daily,
            fills=self.fills,
            salt=self.salt,
        )

    def test_verify_success_and_json_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = Path(tmp) / 'ledger.json'
            telemetry_path = Path(tmp) / 'telemetry.json'
            ledger_path.write_text(json.dumps(self.ledger), encoding='utf-8')
            telemetry_path.write_text(json.dumps(self.payload), encoding='utf-8')

            out = io.StringIO()
            with redirect_stdout(out):
                code = cli_main(['verify', str(ledger_path), str(telemetry_path), '--salt', self.salt, '--json'])
            self.assertEqual(code, 0)
            data = json.loads(out.getvalue())
            self.assertTrue(data['verified'])
            self.assertTrue(data['schema_valid'])
            self.assertTrue(data['attestation_valid'])
            self.assertEqual(data['node_id'], 'clear-alpha-ref-01')

    def test_verify_env_salt_and_wrong_salt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = Path(tmp) / 'ledger.json'
            telemetry_path = Path(tmp) / 'telemetry.json'
            ledger_path.write_text(json.dumps(self.ledger), encoding='utf-8')
            telemetry_path.write_text(json.dumps(self.payload), encoding='utf-8')

            out = io.StringIO()
            with mock.patch.dict(os.environ, {'LEDGER_SALT': self.salt}):
                with redirect_stdout(out):
                    code = cli_main(['verify', str(ledger_path), str(telemetry_path)])
            self.assertEqual(code, 0)
            self.assertIn('[VERIFIED]', out.getvalue())

            out_fail = io.StringIO()
            with redirect_stdout(out_fail):
                code = cli_main(['verify', str(ledger_path), str(telemetry_path), '--salt', 'wrong-salt'])
            self.assertEqual(code, 1)
            self.assertIn('[FAILED]', out_fail.getvalue())

    def test_verify_missing_salt_and_missing_file(self) -> None:
        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with redirect_stderr(err):
                code = cli_main(['verify', 'missing_ledger.json', 'missing_telemetry.json'])
        self.assertEqual(code, 2)
        self.assertIn('--salt is required', err.getvalue())

        err2 = io.StringIO()
        with redirect_stderr(err2):
            code = cli_main(['verify', 'missing_ledger.json', 'missing_telemetry.json', '--salt', 'abc'])
        self.assertEqual(code, 2)
        self.assertIn('File not found', err2.getvalue())

    def test_verify_no_strict_anonymization_flag(self) -> None:
        raw_payload = build_telemetry_payload(
            node_id='internal-01',
            daily_records=self.daily,
            fills=self.fills,
            salt=self.salt,
            anonymize_symbols=False,
        )
        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = Path(tmp) / 'ledger.json'
            telemetry_path = Path(tmp) / 'telemetry.json'
            ledger_path.write_text(json.dumps(self.ledger), encoding='utf-8')
            telemetry_path.write_text(json.dumps(raw_payload), encoding='utf-8')

            with redirect_stdout(io.StringIO()):
                code_strict = cli_main(['verify', str(ledger_path), str(telemetry_path), '--salt', self.salt])
            self.assertEqual(code_strict, 1)

            with redirect_stdout(io.StringIO()):
                code_relaxed = cli_main(
                    ['verify', str(ledger_path), str(telemetry_path), '--salt', self.salt, '--no-strict-anonymization']
                )
            self.assertEqual(code_relaxed, 0)


class TestMcpServer(unittest.TestCase):
    def test_initialize_list_and_call_tools(self) -> None:
        init_resp = handle_message(
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2024-11-05'}}
        )
        self.assertIsNotNone(init_resp)
        self.assertEqual(init_resp['result']['serverInfo']['name'], 'clearer-trade')

        # Notification returns None
        self.assertIsNone(handle_message({'jsonrpc': '2.0', 'method': 'notifications/initialized'}))

        list_resp = handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        tool_names = {t['name'] for t in list_resp['result']['tools']}
        self.assertEqual(
            tool_names,
            {
                'verify_attestation',
                'validate_telemetry_payload',
                'build_telemetry_payload',
                'run_forensic_audit',
                'compute_twr_summary',
            },
        )

        daily = [{'date': '2026-11-15', 'daily_return_pct': 1.0}]
        fills = [{'symbol': 'BTC-PERP', 'is_maker': True, 'mae_bps': 2.0, 'mfe_bps': 8.0, 'adverse_drift_bps': 0.5}]
        build_resp = handle_message(
            {
                'jsonrpc': '2.0',
                'id': 3,
                'method': 'tools/call',
                'params': {
                    'name': 'build_telemetry_payload',
                    'arguments': {
                        'node_id': 'mcp-node-01',
                        'daily_records': daily,
                        'fills': fills,
                        'salt': 'mcp-salt',
                    },
                },
            }
        )
        self.assertFalse(build_resp['result']['isError'])
        payload = json.loads(build_resp['result']['content'][0]['text'])

        verify_resp = handle_message(
            {
                'jsonrpc': '2.0',
                'id': 4,
                'method': 'tools/call',
                'params': {
                    'name': 'verify_attestation',
                    'arguments': {
                        'raw_records': {'daily_records': daily, 'fills': fills},
                        'salt': 'mcp-salt',
                        'expected': payload,
                    },
                },
            }
        )
        self.assertFalse(verify_resp['result']['isError'])
        self.assertTrue(json.loads(verify_resp['result']['content'][0]['text'])['verified'])

    def test_stdio_stream_and_error_handling(self) -> None:
        requests = '\n'.join(
            [
                '{invalid json',
                json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}),
                json.dumps({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'nope'}}),
                '',
            ]
        ) + '\n'
        stdin = io.StringIO(requests)
        stdout = io.StringIO()
        code = serve_stdio(stdin=stdin, stdout=stdout)
        self.assertEqual(code, 0)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]['error']['code'], -32700)
        self.assertEqual(lines[1]['result'], {})
        self.assertEqual(lines[2]['error']['code'], -32601)


if __name__ == '__main__':
    unittest.main()
