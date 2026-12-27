"""Readers explain a hidden row by the row's own reason, never by its hide_class name (PR 34 approval, 2026-12-27)."""

import ast
import re
from pathlib import Path

from scrooner_pipeline.certification import live_export as le
from scrooner_pipeline.common import hidden_reason as hr
from scrooner_pipeline.common import reporting_currency as rc
from scrooner_pipeline.screener import missing_reasons

ROOT = Path(__file__).resolve().parents[3]
CAD = f"{rc.NON_USD_LABEL}: CAD"


def test_the_mapping_uses_the_currency_modules_own_codes_and_labels():
    assert (hr.NON_USD_CLASS, hr.NON_USD_REASON) == (rc.NON_USD_REASON,) * 2
    assert (hr.UNVERIFIED_REASON, hr.UNVERIFIED_LABEL) == (
        rc.UNVERIFIED_REASON,
        rc.UNVERIFIED_LABEL,
    )
    assert hr.NON_USD_LABEL == rc.NON_USD_LABEL == missing_reasons.NON_USD_LABEL


def test_the_admin_copy_is_byte_identical():
    ours = ROOT / "pipeline/src/scrooner_pipeline/common/hidden_reason.py"
    admin = ROOT / "apps/admin/review/hidden_reason.py"
    assert admin.read_bytes() == ours.read_bytes()


def test_live_export_reason_code_is_the_rows_reason_in_both_directions():
    def code(evidence):
        return le._reason_code("HIDDEN_ROW", "non_usd_reporting", evidence)

    assert code(rc.UNVERIFIED_LABEL) == "reporting_currency_unverified"
    assert code(CAD) == "non_usd_reporting"
    # evidence from another step records neither currency reason: claim neither
    assert code("no face-statement line") == hr.NOT_RECORDED_REASON
    assert le._reason_code("HIDDEN_YEAR", "pre_filing", "x") == "pre_filing"


def test_no_listed_reader_explains_a_hidden_row_by_its_class_name():
    templates = ROOT / "apps/admin/review/templates"
    shown_class = re.compile(r"\{\{[^}]*hide_class[^}]*\}\}")
    offenders = [
        p.name for p in templates.rglob("*.html") if shown_class.search(p.read_text())
    ]
    assert offenders == []
    tree = ast.parse(Path(le.__file__).read_text())
    fn = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_reason_code"
    )
    returned = [n.value for n in ast.walk(fn) if isinstance(n, ast.Return)]
    assert not any(isinstance(v, ast.Name) and v.id == "hide_class" for v in returned)
