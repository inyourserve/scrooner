"""Where the approver's verdicts live (data-team/strategy/approvals/registry.csv). The rule that reads them is
certification/cert_state.py.

Import-light on purpose: `orchestrator report` runs with DATABASE_URL alone, and importing mapper.top100_coverage builds
Settings (SUPABASE_*, SEC_USER_AGENT), which crashed that job (review of 472c0649b, 2026-12-26).
"""

from __future__ import annotations

from pathlib import Path

CERT_REGISTRY = Path("data-team/strategy/approvals/registry.csv")
