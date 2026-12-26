"""X243: a held D&A cell is shown as not yet verified with its reason, never a number and never a bare blank."""

from datetime import date
from types import SimpleNamespace

from scrooner_pipeline.mapper import cell_display_state
from scrooner_pipeline.mapper import top100_coverage as t100

HEADER = "ticker,data_point,period_end,grain,decision,value,flags,resolver_version\n"
HELD = "TST,depreciation_and_amortization,2024-12-31,FY,no_role,,note_split;x243_no_structural_evidence,v\n"


def _cell(cls: str, end: str = "2024-12-31") -> dict:
    return {
        "ticker": "TST",
        "data_point": "depreciation_and_amortization",
        "period_end": end,
        "company_id": 1,
        "shown_value": "100",
        "class": cls,
        "reason_code": "",
        "reason": "",
        "_presented": True,
    }


def _resolver(root):
    (root / "resolver").mkdir()
    (root / "resolver" / "TST.csv").write_text(HEADER + HELD)
    return root


def test_a_held_cell_is_open_with_the_reason_whatever_it_held(tmp_path):
    holds = t100.load_x243_holds(_resolver(tmp_path))
    assert holds == {
        ("TST", "depreciation_and_amortization"): [
            (date(2024, 12, 31), "x243_no_structural_evidence")
        ]
    }
    for cls in ("PROVEN", "BLANK"):
        r = _cell(cls)
        t100.attach_x243_holds([r], holds)
        t100.apply_display([r])
        assert (
            r["display"] == t100.OPEN
            and r["reason_code"] == "x243_no_structural_evidence"
        )
        assert r["reason"].startswith("not yet verified")
        assert cell_display_state.open_reason(r).startswith(
            "held:x243_no_structural_evidence: "
        )


def test_the_impairment_hold_shows_its_own_reason(tmp_path):
    root = _resolver(tmp_path)
    held = HELD.replace("x243_no_structural_evidence", "da_impairment_in_line")
    (root / "resolver" / "TST.csv").write_text(HEADER + held)
    r = _cell("PROVEN")
    t100.attach_x243_holds([r], t100.load_x243_holds(root))
    t100.apply_display([r])
    assert r["display"] == t100.OPEN and r["reason_code"] == "da_impairment_in_line"
    assert "impairment" in r["reason"] and r["reason"].startswith("not yet verified")


def test_another_year_is_not_held(tmp_path):
    r = _cell("PROVEN", "2023-12-31")
    t100.attach_x243_holds([r], t100.load_x243_holds(_resolver(tmp_path)))
    t100.apply_display([r])
    assert r["display"] == t100.SHOWN_VALUE


def test_build_rows_loads_and_attaches_the_holds(tmp_path, monkeypatch):
    """The export build must attach the holds it loads: run it over no companies, against an empty database."""
    result = SimpleNamespace(
        fetchall=lambda: [], fetchone=lambda: None, __iter__=lambda self: iter(())
    )
    conn = SimpleNamespace(execute=lambda *a, **k: result)
    holds = {("TST", "depreciation_and_amortization"): [(date(2018, 12, 31), "c")]}
    seen = []
    monkeypatch.setattr(t100, "load_x243_holds", lambda **kw: holds)
    monkeypatch.setattr(t100, "attach_x243_holds", lambda rows, h: seen.append(h))
    monkeypatch.setattr(t100.rcur, "reporting_currencies", lambda *a, **k: {})
    monkeypatch.setattr(t100.ha, "build_vocab", lambda **kw: {})
    monkeypatch.setattr(t100.ha, "load_line_hits", lambda *a: [])
    t100.build_rows(conn, [], tmp_path, date(2026, 1, 1))
    assert seen == [holds]


# ---- quarters
K, Q3 = "0000000001-24-000010", "0000000001-24-000008"
CLEAN = [("Depreciation and amortization", "DepreciationAndAmortization")]
NAMED = [
    (
        "Depreciation, amortization and impairment",
        "DepreciationDepletionAndAmortization",
    )
]


def _quarter(fp: str, end: str, acc: str, **kw) -> dict:
    return dict(
        {
            "company_id": 1,
            "ticker": "TST",
            "data_point": "depreciation_and_amortization",
            "fiscal_period": fp,
            "period_end": end,
            "class": "PROVEN",
            "reason_code": "",
            "reason": "",
            "shown_value": "100",
            "accession": acc,
            "tag": "DepreciationAndAmortization",
            "_grain": "Q",
            "_checks": {},
            "_family": "",
        },
        **kw,
    )


def test_a_quarter_on_an_impairment_named_line_is_held():
    r = _quarter("Q3", "2024-09-30", Q3)
    t100.apply_quarter_display([r], [], {Q3: NAMED})
    assert r["display"] == t100.OPEN and r["reason_code"] == "da_impairment_in_line"


def test_a_q4_of_a_held_year_is_held_with_it():
    fy = _cell("PROVEN", "2024-12-31")
    fy["_x243_hold"] = "da_impairment_in_line"
    q4 = _quarter("Q4", "2024-12-31", K)
    other = _quarter("Q3", "2024-09-30", Q3)
    t100.apply_quarter_display([q4, other], [fy], {K: CLEAN, Q3: CLEAN})
    assert q4["display"] == t100.OPEN and q4["reason_code"] == "da_impairment_in_line"
    assert other.get("_x243_hold") is None


def test_a_quarter_whose_lines_cannot_be_read_is_held_unverified():
    parts = {"components_sum": {"inputs": {"ytd_accession": K, "prior_accession": Q3}}}
    for lines in ({}, {K: CLEAN}):
        r = _quarter("Q4", "2024-12-31", K, _checks=parts)
        t100.apply_quarter_display([r], [], lines)
        assert r["reason_code"] == "x243_impairment_unverified", lines
    r = _quarter("Q4", "2024-12-31", K, _checks=parts)
    t100.apply_quarter_display([r], [], {K: CLEAN, Q3: NAMED})
    assert r["reason_code"] == "da_impairment_in_line"
    r = _quarter("Q4", "2024-12-31", K, _checks=parts)
    t100.apply_quarter_display([r], [], {K: CLEAN, Q3: CLEAN})
    assert r.get("_x243_hold") is None


def test_x260_a_quarter_whose_da_line_holds_debt_cost_is_held():
    mixed = [("Depreciation and amortization, including debt cost", "DepreciationAndAmortization")]
    r = _quarter("Q3", "2024-09-30", Q3)
    t100.apply_quarter_display([r], [], {Q3: mixed})
    assert r["display"] == t100.OPEN and r["reason_code"] == "x260_debt_cost_not_da"
    # a debt-cost line of its own is not part of the quarter's D&A figure
    r = _quarter("Q3", "2024-09-30", Q3)
    t100.apply_quarter_display([r], [], {Q3: CLEAN + [("Amortization of debt discount", "AmortizationOfDebtDiscountPremium")]})
    assert r.get("_x243_hold") is None
