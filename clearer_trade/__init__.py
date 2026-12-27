'''clearer.trade post-trade execution auditing, telemetry, and forensic dyno primitives.'''

from .diagnostics import (
    LEAK_ADVERSE_MARKOUT,
    LEAK_BAGHOLD_ASYMMETRY,
    LEAK_FUNDING_DRAG,
    LEAK_REVENGE_SIZING,
    LEAK_TAKER_SWEEP,
    compute_funding_alignment,
    compute_hold_time_decay,
    compute_revenge_sizing,
    grade_execution_dyno,
    run_forensic_audit,
)
from .markout import compute_post_fill_markout
from .telemetry import (
    anonymize_baskets,
    build_telemetry_payload,
    compute_attestation_sha256,
    compute_execution_hygiene,
    compute_twr_series,
    compute_twr_summary,
    validate_telemetry_payload,
    verify_attestation,
)
from .waterfall import compute_pnl_waterfall

__version__ = '0.2.0'

__all__ = [
    '__version__',
    'LEAK_ADVERSE_MARKOUT',
    'LEAK_BAGHOLD_ASYMMETRY',
    'LEAK_FUNDING_DRAG',
    'LEAK_REVENGE_SIZING',
    'LEAK_TAKER_SWEEP',
    'anonymize_baskets',
    'build_telemetry_payload',
    'compute_attestation_sha256',
    'compute_execution_hygiene',
    'compute_funding_alignment',
    'compute_hold_time_decay',
    'compute_pnl_waterfall',
    'compute_post_fill_markout',
    'compute_revenge_sizing',
    'compute_twr_series',
    'compute_twr_summary',
    'grade_execution_dyno',
    'run_forensic_audit',
    'validate_telemetry_payload',
    'verify_attestation',
]