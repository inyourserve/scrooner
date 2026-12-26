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
    held = HELD.replace("x243_no_structural_evidence", "x243_impairment_in_line")
    (root / "resolver" / "TST.csv").write_text(HEADER + held)
    r = _cell("PROVEN")
    t100.attach_x243_holds([r], t100.load_x243_holds(root))
    t100.apply_display([r])
    assert r["display"] == t100.OPEN and r["reason_code"] == "x243_impairment_in_line"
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
