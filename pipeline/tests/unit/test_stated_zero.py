"""Stated zero (ruling 2026-11-16, Dhairya): a zero the filing STATES for the cell's period is a shown 0 with the exact
quote, the accession and a section locator. Never inferred from silence; the quote must speak for the cell's period.
Pure parts (loader validation, coverage attach and display); each assertion is mutation-checked."""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal

from scrooner_pipeline.mapper import structural_direct as sd
from scrooner_pipeline.mapper import structural_loader as sl
from scrooner_pipeline.mapper import top100_coverage as tc

ACC = "0000064803-23-000009"
COLS = [
    "cik",
    "ticker",
    "data_point",
    "period_end",
    "grain",
    "decision",
    "nodes",
    "value",
    "accession",
    "column",
    "calc_check",
    "flags",
    "resolver_version",
    "quote",
    "locator",
    "quote_period",
]
GOOD = {
    "cik": "0000000301",
    "ticker": "TST",
    "data_point": "dividends_paid",
    "period_end": "2022-12-31",
    "grain": "FY",
    "decision": "mapped",
    "nodes": "",
    "value": "0",
    "accession": ACC,
    "column": "own",
    "calc_check": "",
    "flags": "stated_zero",
    "resolver_version": "r.1",
    "quote": "We did not pay any dividends during fiscal 2022.",
    "locator": "Item 5, Dividends",
    "quote_period": "2022-12-31",
}


def _write(tmp_path, *rows):
    p = tmp_path / "resolver-all110-2026-11-16.csv"
    with p.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return p


def test_a_quoted_period_matched_zero_is_a_claim_with_no_tag(tmp_path):
    claims, rejects, _ = sl.read_claims(_write(tmp_path, GOOD))
    assert rejects == [] and len(claims) == 1
    c = claims[0]
    assert c.parts == () and c.quote.startswith("We did not pay")
    assert c.locator == "Item 5, Dividends" and c.quote_period == "2022-12-31"
    assert sd.stated_zero_claim_problem(c) is None


def test_a_zero_inferred_from_silence_is_rejected(tmp_path):
    for bad in (
        {**GOOD, "quote": ""},
        {**GOOD, "quote": "   "},
        {**GOOD, "locator": ""},
        {**GOOD, "quote_period": ""},
    ):
        claims, rejects, _ = sl.read_claims(_write(tmp_path, bad))
        assert claims == [] and "stated_zero" in rejects[0]["why"], bad
    claims, rejects, _ = sl.read_claims(_write(tmp_path, {**GOOD, "quote": ""}))
    assert "silence" in rejects[0]["why"]


def test_a_quote_for_another_period_is_rejected(tmp_path):
    claims, rejects, _ = sl.read_claims(
        _write(tmp_path, {**GOOD, "quote_period": "2021-12-31"})
    )
    assert claims == [] and "speaks for 2021-12-31" in rejects[0]["why"]


def test_a_stated_zero_must_be_the_value_zero(tmp_path):
    claims, rejects, _ = sl.read_claims(_write(tmp_path, {**GOOD, "value": "5"}))
    assert claims == [] and "not 0" in rejects[0]["why"]
    claims, rejects, _ = sl.read_claims(_write(tmp_path, {**GOOD, "value": ""}))
    assert claims == [] and "not 0" in rejects[0]["why"]


def test_only_a_mapped_row_flagged_stated_zero_is_one():
    assert sl.is_stated_zero("mapped", "core;stated_zero")
    assert not sl.is_stated_zero("mapped", "core")
    assert not sl.is_stated_zero("not_presented", "stated_zero")


def _cell(**kw):
    base = {
        "ticker": "TST",
        "data_point": "dividends_paid",
        "company_id": 1,
        "period_end": "2022-12-31",
        "class": "PROVEN",  # the stated_zero proof rule passed (a DISAGREE proof leaves the cell OPEN)
        "shown_value": "0",
        "_family": tc.STATED_ZERO_FAMILY,
        "accession": "",
        "r_page": "",
        "evidence": "",
    }
    base.update(kw)
    return base


def test_coverage_loads_only_valid_rows_and_shows_the_cell(tmp_path):
    _write(
        tmp_path,
        GOOD,
        {**GOOD, "data_point": "total_debt", "quote": ""},
        {**GOOD, "data_point": "share_buybacks", "quote_period": "2021-12-31"},
    )
    sz = tc.load_stated_zero(tmp_path)
    assert list(sz) == [("TST", "dividends_paid")]
    row = _cell()
    tc.attach_stated_zero([row], sz)
    tc.apply_display([row])
    assert row["display"] == tc.SHOWN_VALUE and row["stated_zero"] == "Y"
    assert row["accession"] == ACC and row["r_page"] == "Item 5, Dividends"
    assert row["evidence"].startswith("We did not pay")
    # no valid resolver row for the data point, a non-zero value, or another family: never promoted
    for other in (
        _cell(data_point="total_debt"),
        _cell(shown_value="3"),
        _cell(_family="company_tag_map:printed_zero"),
    ):
        tc.attach_stated_zero([other], sz)
        assert other.get("stated_zero", "") != "Y" and not other.get("_stated_zero")


# --- proof (branch proof/stated-zero-2026-11-16) ---
from dataclasses import replace  # noqa: E402

from scrooner_pipeline.proof import prove as pv  # noqa: E402
from tests.unit.test_cell_proof import shown  # noqa: E402

EVID = (
    "We did not pay any dividends during fiscal 2022.",
    "Item 5, Dividends",
    ACC,
    "2022-12-31",
)


def _sz(**kw):
    base = shown("net_income_resolved", "0")
    return replace(
        base,
        **{
            "period_end": date(2022, 12, 31),
            "stated_zero": True,
            "stated_zero_evidence": EVID,
            **kw,
        },
    )


def test_proof_accepts_a_stated_zero_with_quote_accession_and_matching_period():
    p = pv.prove_cell(_sz(), None, None)
    # audit row 27: no filing text is stored, so the claim's own quote proves nothing
    assert (p.verdict, p.reason_code) == (pv.UNCHECKED, None)  # 0114: no code on UNCHECKED
    assert p.checks["stated_zero"]["why"] == "filing_text_not_stored"
    assert p.reason_text.startswith("filing_text_not_stored: ")
    assert p.checks["stated_zero"]["quote"] == EVID[0]
    assert p.position_accession == ACC


def test_proof_rejects_silence_period_mismatch_and_nonzero():
    no_quote = pv.prove_cell(
        _sz(stated_zero_evidence=("", EVID[1], ACC, "2022-12-31")), None, None
    )
    assert no_quote.verdict == pv.DISAGREE
    other = pv.prove_cell(
        _sz(stated_zero_evidence=(EVID[0], EVID[1], ACC, "2021-12-31")), None, None
    )
    assert other.verdict == pv.DISAGREE
    none = pv.prove_cell(_sz(stated_zero_evidence=None), None, None)
    assert none.verdict == pv.DISAGREE
    five = pv.prove_cell(replace(_sz(), value=Decimal(5)), None, None)
    assert five.verdict == pv.DISAGREE


def test_stated_zero_is_its_own_rule_so_only_those_cells_are_reproved():
    from scrooner_pipeline.proof import rules as rl

    z = _sz()
    p = pv.prove_cell(z, None, None)
    assert rl.rules_used(z, p.checks).get("stated_zero") == 2
    plain = shown("net_income_resolved", "0")
    assert "stated_zero" not in rl.rules_used(plain, {})
    # a stored row without the rule record is re-proved only for the stated_zero cell
    assert rl.reproof_rules({"identities": 1}, z, p.checks) == ["stated_zero"]
    assert rl.reproof_rules({"identities": 1}, plain, {}) == []


TS_EVID = (
    "R&D expenses were $74 million during 2021.",
    "Item 1, p.13",
    ACC,
    "2022-12-31",
    Decimal("74000000"),
)


def _ts(**kw):
    base = shown("net_income_resolved", "74000000")
    return replace(
        base,
        **{
            "period_end": date(2022, 12, 31),
            "text_stated": True,
            "text_stated_evidence": TS_EVID,
            **kw,
        },
    )


def test_proof_accepts_a_text_stated_value_with_quote_period_and_equal_value():
    p = pv.prove_cell(_ts(), None, None)
    assert (p.verdict, p.reason_code) == (pv.UNCHECKED, None)
    assert p.checks["text_stated"]["why"] == "filing_text_not_stored"
    assert p.checks["text_stated"]["quote"] == TS_EVID[0]
    assert p.position_accession == ACC and p.position_value == Decimal("74000000")


def test_proof_rejects_text_stated_silence_period_zero_and_value_mismatch():
    q, loc, acc, qp, v = TS_EVID
    for ev in (
        ("", loc, acc, qp, v),
        (q, loc, acc, "2021-12-31", v),
        (q, loc, acc, qp, Decimal("75000000")),
        None,
    ):
        assert (
            pv.prove_cell(_ts(text_stated_evidence=ev), None, None).verdict
            == pv.DISAGREE
        )
    zero = pv.prove_cell(
        _ts(value=Decimal(0), text_stated_evidence=(q, loc, acc, qp, Decimal(0))),
        None,
        None,
    )
    assert zero.verdict == pv.DISAGREE


def test_text_stated_is_its_own_rule():
    from scrooner_pipeline.proof import rules as rl

    z = _ts()
    p = pv.prove_cell(z, None, None)
    used = rl.rules_used(z, p.checks)
    assert used.get("text_stated") == 2 and "stated_zero" not in used
    assert rl.reproof_rules({"identities": 1}, z, p.checks) == ["text_stated"]


def test_coverage_names_why_an_unchecked_stated_cell_is_open():
    # the row stores no reason_code (0114); coverage reads the reason back from the check, not `proof_unchecked`
    p = pv.prove_cell(_sz(), None, None)
    row = (p.verdict, p.reason_code, p.reason_text, p.checks)
    assert tc._with_stated_why(row)[1] == "filing_text_not_stored"
    other = ("UNCHECKED", None, "no structure", {})
    assert tc._with_stated_why(other) == other
