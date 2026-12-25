"""Two quarters the prover left unproven although the filings' year-to-date lines give them (AES and MKTX, 2026-12-25).

1. A served quarter 0 whose face prints only year-to-date columns (buybacks: 6 months 0, 3 months 0) was
   DISAGREE period_length_mismatch.
2. A quarter shown from a comparative column, on an element the ORIGINAL prior-quarter filing did not use (MKTX
   ...ContinuingOperations from 2017 on), was UNCHECKED: the prior year-to-date of the same vintage is the
   comparative of the filing one year later.
Mutation: drop either branch and its test fails."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from scrooner_pipeline.proof import prove as pv
from scrooner_pipeline.proof import runner
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine

BUY = "PaymentsForRepurchaseOfCommonStock"
CFO = "NetCashProvidedByUsedInOperatingActivities"


def _filing(
    adsh: str, filed: date, period: date, tag: str, values: dict
) -> FilingStructure:
    st = FilingStructure(adsh, "0000000001", "10-Q", filed, period)
    st.pre.append(PreLine(6, 9, "CF", tag, "us-gaap/2025", tag, False))
    for (end, qtrs), value in values.items():
        st.num[(tag, end, qtrs)].append(
            NumValue(tag, "us-gaap/2025", end, qtrs, "USD", Decimal(value), -3)
        )
    return st


def _buyback(prior_ytd: str) -> pv.Proof:
    q2 = _filing(
        "q2", date(2023, 8, 1), date(2023, 6, 30), BUY, {(date(2023, 6, 30), 2): "0"}
    )
    q1 = _filing(
        "q1",
        date(2023, 5, 1),
        date(2023, 3, 31),
        BUY,
        {(date(2023, 3, 31), 1): prior_ytd},
    )
    shown = pv.Shown(
        1, "share_buybacks_resolved", "Q", date(2023, 4, 1), date(2023, 6, 30), Decimal(0), (BUY,), "q2", (1,),
        False, 3,
    )  # fmt: skip
    return pv.prove_cell(shown, q2, "2023q3", q1)


def test_a_quarter_zero_printed_only_year_to_date_is_proven_by_subtraction():
    p = _buyback("0")
    assert p.verdict == pv.PROVEN and p.reason_code is None
    assert p.checks["statement_face"]["rule"] == "quarter_column_by_subtraction"


def test_a_quarter_the_year_to_date_lines_do_not_give_stays_disagree():
    p = _buyback("5000000")  # 0 - 5,000,000 is not the served 0
    assert (p.verdict, p.reason_code) == (pv.DISAGREE, "period_length_mismatch")


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *_a, **_k):
        return self

    def fetchall(self):
        return self.rows


def test_a_comparative_quarter_is_proven_from_the_prior_quarter_of_the_same_vintage(
    monkeypatch,
):
    end, prior_end, cont = (
        date(2016, 6, 30),
        date(2016, 3, 31),
        CFO + "ContinuingOperations",
    )
    filings = {
        # the shown filing: 2017's 10-Q, whose 2016 column restates the year to date on the new element
        "q2-17": _filing(
            "q2-17", date(2017, 7, 26), date(2017, 6, 30), cont, {(end, 2): "-20096000"}
        ),
        "q1-17": _filing(
            "q1-17",
            date(2017, 4, 26),
            date(2017, 3, 31),
            cont,
            {(prior_end, 1): "-52743000"},
        ),
        # the original prior-quarter filing has the old element only
        "q1-16": _filing(
            "q1-16", date(2016, 4, 27), prior_end, CFO, {(prior_end, 1): "-57383000"}
        ),
    }
    shown = pv.Shown(
        1, "cfo_resolved", "Q", date(2016, 4, 1), end, Decimal("32647000"), (cont,), "q2-17", (1,), True, 3
    )  # fmt: skip
    monkeypatch.setattr(runner, "load_shown", lambda *a, **k: [shown])
    monkeypatch.setattr(
        runner, "_filing_dates", lambda c, accs: {a: filings[a].filed for a in accs}
    )
    monkeypatch.setattr(runner, "_own_filing_loader", lambda *a: None)

    class Cache:
        missing_quarters: set = set()

        def get_many(self, by_quarter, dims=False):
            return {a: filings[a] for accs in by_quarter.values() for a in accs}

    conn = _Conn([(a, f.period, f.filed) for a, f in filings.items()])
    (p,) = runner.prove_company(conn, 1, Cache())
    assert p.verdict == pv.PROVEN
    assert p.checks["components_sum"]["inputs"]["prior_accession"] == "q1-17"
