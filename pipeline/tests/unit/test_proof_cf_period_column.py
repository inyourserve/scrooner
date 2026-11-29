"""Rule cf_period_column (M3-cert, CRWD cash_and_equivalents 2018-01-31): a filing whose balance sheet starts later but
whose cash-flow statement prints the date presents the period: proven on the CF line, never pre_filing_period. Pure."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.proof.prove import NOT_PRESENTED, PROVEN, Shown, prove_cell

D = Decimal
TAG = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
END = date(2018, 1, 31)


def _structure(cf_prints_2018: bool) -> FilingStructure:
    st = FilingStructure("A-20", "1", "10-K", date(2020, 3, 20), date(2020, 1, 31))
    st.pre.append(PreLine(2, 1, "BS", TAG, "us-gaap/2019", "Cash", False))
    st.pre.append(PreLine(8, 9, "CF", TAG, "us-gaap/2019", "Cash, end of period", False))
    for dd in (date(2019, 1, 31), date(2020, 1, 31)):
        st.num[("Assets", dd, 0)].append(NumValue("Assets", "us-gaap/2019", dd, 0, "USD", D("1"), -3))
    cols = [date(2019, 1, 31), date(2020, 1, 31)] + ([END] if cf_prints_2018 else [])
    for dd in cols:
        st.num[(TAG, dd, 0)].append(NumValue(TAG, "us-gaap/2019", dd, 0, "USD", D("63179000"), -3))
    return st


def _shown() -> Shown:
    return Shown(
        2726, "cash_and_equivalents_resolved", "I", END, END, D("63179000"),
        (TAG,), "A-20", (1,), presentation_scale=3,
    )  # fmt: skip


def test_a_cf_column_at_the_date_presents_the_period():
    p = prove_cell(_shown(), _structure(True), "set")
    assert p.verdict == PROVEN, (p.verdict, p.reason_code, p.reason_text)
    assert "cf_period_column" in p.checks


def test_no_cf_column_at_the_date_stays_a_pre_filing_period():
    p = prove_cell(_shown(), _structure(False), "set")
    assert (p.verdict, p.reason_code) == (NOT_PRESENTED, "pre_filing_period")
