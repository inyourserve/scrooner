"""A full re-prove from OLDER proof code must not rewrite verdicts a newer rule fixed (M1, 2026-11-29).

ORCL cost_of_revenue FY2024: PROVEN at 08:08Z by the orchestrator re-prove on main (record carries
identity_costs_and_expenses v1), then rewritten DISAGREE identity_break at 08:10Z with the record {identities: 1,
text_stated: 1}. No main-code run wrote it (the orchestrator's ORCL shard finished 08:08:59Z, and current main re-proves
it PROVEN), so the 08:10 write came from a checkout without the rule. The full-run path (runner.run, write, not
scoped) now refuses a company whose stored rows name a rule this registry does not know. Mutation: drop
refuse_older_code from run() and the stale write happens."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.proof import rules, runner
from scrooner_pipeline.proof.prove import DISAGREE, Proof, Shown


class _Cur:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        return self

    def fetchall(self):
        return [("0001341439", 5203, "3571")]


class _Conn:
    autocommit = False

    def __init__(self, stored_rule_ids):
        self.stored = stored_rule_ids

    def commit(self):
        pass

    def rollback(self):
        pass

    def cursor(self):
        return _Cur(self)

    def execute(self, sql, *a, **k):
        self.last = sql
        return self

    def fetchall(self):
        if "jsonb_object_keys" in getattr(self, "last", ""):
            return [(r,) for r in self.stored]
        return []


def _orcl_proof() -> Proof:
    s = Shown(5203, "cost_of_revenue_resolved", "FY", date(2023, 6, 1), date(2024, 5, 31), Decimal(15_143_000_000), (), "acc", ())
    return Proof(shown=s, verdict=DISAGREE, reason_code="identity_break")


@pytest.fixture
def full_run(monkeypatch):
    written: list = []
    monkeypatch.setattr(runner, "require_zstd", lambda: None)
    monkeypatch.setattr(runner, "table_exists", lambda c: True)
    monkeypatch.setattr(runner, "StructureCache", lambda *a, **k: type("C", (), {"loaded": {}, "fallbacks": [], "missing_quarters": set(), "company": None})())
    monkeypatch.setattr(runner, "prove_company", lambda *a, **k: [_orcl_proof()])
    monkeypatch.setattr(runner, "apply_identities", lambda *a, **k: {})
    monkeypatch.setattr(runner, "apply_perimeter", lambda *a, **k: 0)
    monkeypatch.setattr(runner, "load_printed", lambda *a, **k: {})
    monkeypatch.setattr(runner, "load_filing_checks", lambda *a, **k: {})
    monkeypatch.setattr(runner, "write_proofs", lambda c, ps: written.extend(ps) or len(ps))
    monkeypatch.setattr(runner, "purge_unserved", lambda *a, **k: 0)
    # run() refreshes the serving rows after a write (0143, cell_display_state.refresh_shown_cell_store); recorded here so
    # the tests also state that a refused company's serving rows are left alone
    from scrooner_pipeline.mapper import cell_display_state as cds

    served: list = []
    monkeypatch.setattr(cds, "refresh_shown_cell_store", lambda c, ids: served.append(list(ids)) or {})

    def go(stored):
        totals = runner.run(_Conn(stored), {"0001341439"}, fsn_root=Path("."), write=True)
        return totals, written

    go.served = served

    return go


def test_older_code_never_writes_over_rows_a_newer_rule_judged(full_run, monkeypatch):
    # this checkout predates identity_costs_and_expenses (the 08:10Z writer)
    older = {k: v for k, v in rules.RULES.items() if k != "identity_costs_and_expenses"}
    monkeypatch.setattr(runner, "RULES", older)
    totals, written = full_run(["identities", "text_stated", "identity_costs_and_expenses"])
    assert written == [] and totals["errored"] == 1
    assert full_run.served == []  # nothing written, so the serving rows are not rebuilt either


def test_current_code_writes(full_run):
    totals, written = full_run(["identities", "text_stated", "identity_costs_and_expenses"])
    assert len(written) == 1 and totals["errored"] == 0
    assert full_run.served == [[5203]]  # the serving rows follow the new proofs, for this company only


def test_every_check_key_only_rule_added_for_m1_has_a_stored_cell_selector():
    r = rules.RULES["identity_costs_and_expenses"]
    assert rules.has_stored_cell_selector(r) and r.selects("cost_of_revenue_resolved")
    assert r.selects("revenue_sanity_resolved") and not r.selects("total_debt_resolved")
    p = rules.RULES["perimeter_family_total"]
    assert rules.has_stored_cell_selector(p) and p.selects("total_debt_resolved")

