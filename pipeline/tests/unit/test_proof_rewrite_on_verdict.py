"""A rule-scoped write re-judges every in-scope cell: a row whose result moved while its value and rules did not is
rewritten. The case: stale DISAGREE filer_arithmetic_fails rows, judged from fsn.filing_check rows that
`fsn_store.checks --apply` has since turned into passes, were kept forever (2026-12-25).
Mutation: drop result_moved from scope_proofs and the first and third tests fail."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from scrooner_pipeline.proof import runner
from scrooner_pipeline.proof.identities import (
    QUARANTINE_REASON,
    CheckRow,
    apply_identities,
    fsn_ddate,
)
from scrooner_pipeline.proof.prove import (
    DETECTOR_VERSION,
    DISAGREE,
    PROVEN,
    Proof,
    Shown,
)

START, END = date(2023, 1, 1), date(2023, 12, 31)


def _proofs(check_ok: bool) -> list[Proof]:
    """The proof of one cell as the pipeline builds it, over the filing's own check of its column."""
    s = Shown(
        1,
        "net_income_resolved",
        "FY",
        START,
        END,
        Decimal("900000000"),
        ("NetIncomeLoss",),
        "acc",
        (1,),
    )
    out = [Proof(shown=s, verdict=PROVEN, checks={"claim": {"status": "pass"}})]
    row = CheckRow(
        "CF", "calc:NetIncomeLoss", check_ok, Decimal("10"), Decimal("10" if check_ok else "12"), Decimal("1"),
        ("NetIncomeLoss",),
    )  # fmt: skip
    apply_identities(out, checks={("acc", fsn_ddate(END), 4): [row]})
    return out


class _Conn:
    def __init__(self, stored: Proof):
        r = stored.row()
        checks = json.loads(
            json.dumps(r["checks"], default=runner._json_default)
        )  # as jsonb returns it
        self.rows = [
            (7, r["data_point_name"], r["period_grain"], r["period_start"], r["period_end"], DETECTOR_VERSION, checks,
             r["shown_value"], r["shown_accession"], r["verdict"], r["reason_code"])
        ]  # fmt: skip

    def execute(self, *_a, **_k):
        return self

    def fetchall(self):
        return self.rows


def test_stale_filer_arithmetic_row_is_rewritten_when_the_check_now_passes():
    (stale,), (fresh,) = _proofs(check_ok=False), _proofs(check_ok=True)
    assert (stale.verdict, stale.reason_code, fresh.verdict) == (
        DISAGREE,
        QUARANTINE_REASON,
        PROVEN,
    )
    to_write, stamps, kept, why = runner.scope_proofs(_Conn(stale), 1, [fresh])
    assert to_write == [fresh] and not stamps and kept == 0
    assert (
        why["verdict_changed"]
        == why["reason_code_changed"]
        == why["checks_changed"]
        == 1
    )


def test_unchanged_result_is_not_written():
    for ok in (
        True,
        False,
    ):  # a PROVEN row, and a DISAGREE row whose check payload holds the failed group
        to_write, stamps, kept, why = runner.scope_proofs(
            _Conn(_proofs(ok)[0]), 1, _proofs(ok)
        )
        assert to_write == [] and stamps == [] and kept == 1 and not why


def test_a_changed_checks_payload_alone_is_rewritten():
    (stored,), (fresh,) = _proofs(check_ok=False), _proofs(check_ok=False)
    fresh.checks["identity"]["rhs"] = "11"
    to_write, _stamps, kept, why = runner.scope_proofs(_Conn(stored), 1, [fresh])
    assert to_write == [fresh] and kept == 0 and list(why) == ["checks_changed"]


def test_a_claim_only_change_is_not_written():
    (stored,), (fresh,) = _proofs(check_ok=True), _proofs(check_ok=True)
    fresh.checks["claim"] = {"source": "company_tag_map", "stmt": "IS"}
    to_write, _stamps, kept, why = runner.scope_proofs(_Conn(stored), 1, [fresh])
    assert to_write == [] and kept == 1 and not why
