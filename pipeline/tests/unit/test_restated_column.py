"""A shown value from a LATER filing is judged against that filing's print of the resolver's line, not against the resolver's
own-column number (decision 12; certified re-check 2026-12-25 withdrew certificates over this). Real values: GILD R&D FY2019,
JNJ AP change FY2015, MRK CFO FY2019, MA SBC FY2016, PFE DPS FY2016, VNME current liabilities 2025, LRCX CFI FY2017.
Mutations: compare with the resolver's number again (GILD/JNJ/LRCX stay stale); drop the perimeter clause (MRK opens up);
drop the total-unchanged clause (VNME); drop the later-filing order or the fsn month-end rounding (the loader test)."""

from datetime import date, datetime
from decimal import Decimal as D
from types import SimpleNamespace

from scrooner_pipeline.mapper import cell_rules as cr
from scrooner_pipeline.mapper import top100_coverage as t100

M = -6


def _line(stmt, line, label, report=4, parents=()):
    return (stmt, report, line, label, frozenset(parents))


GILD_BASE = {"ResearchAndDevelopmentExpense": (D(9106000000), M)}
GILD_LATER = {
    "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost": (D(4055000000), M)
}
GILD_LINES = (
    {
        "ResearchAndDevelopmentExpense": [
            _line("IS", 11, "Research and development expenses")
        ]
    },
    {
        "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost": [
            _line("IS", 11, "Research and development expenses")
        ]
    },
)


def _rc(
    dp, shown, tag, claim, value, base=None, later=None, lines=({}, {}), total=None
):
    return cr.restated_column(
        dp,
        D(shown),
        tag,
        [(t, D(v)) for t, v in claim],
        D(value),
        base or {},
        later or {},
        *lines,
        None if total is None else D(total),
    )


def test_a_renamed_line_of_the_later_filing_is_the_restated_column():
    assert _rc(
        "research_and_development",
        4055000000,
        "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
        [("ResearchAndDevelopmentExpense", 9106000000)],
        9106000000,
        GILD_BASE,
        GILD_LATER,
        GILD_LINES,
    )
    # no face lines that tie the two elements: not accepted
    assert not _rc(
        "research_and_development",
        4055000000,
        "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
        [("ResearchAndDevelopmentExpense", 9106000000)],
        9106000000,
        GILD_BASE,
        GILD_LATER,
    )


def test_the_same_element_restated_is_accepted_and_a_different_number_is_not():
    jnj = "IncreaseDecreaseInAccountsPayableAndAccruedLiabilities"
    later = {jnj: (D(287000000), M)}
    assert _rc("cf_ap_change", 287000000, jnj, [(jnj, -3000000)], -3000000, later=later)
    assert not _rc(
        "cf_ap_change", 290000000, jnj, [(jnj, -3000000)], -3000000, later=later
    )


def test_a_sum_is_rebuilt_from_the_later_filings_parts():
    claim = [("Depreciation", 1726000000), ("AdjustmentForAmortization", 1899000000)]
    later = {
        "Depreciation": (D(1669000000), M),
        "AdjustmentForAmortization": (D(1817000000), M),
    }
    assert _rc(
        "depreciation_and_amortization", 3486000000, "x", claim, 3625000000, later=later
    )
    assert not _rc(
        "depreciation_and_amortization", 3625000000, "x", claim, 3625000000, later=later
    )


def test_the_resolver_line_printed_unchanged_wins_over_another_element():
    later = {
        "AllocatedShareBasedCompensationExpense": (D(148000000), M),
        "ShareBasedCompensation": (D(149000000), M),
    }
    claim = [("AllocatedShareBasedCompensationExpense", 148000000)]
    assert not _rc(
        "sbc", 149000000, "ShareBasedCompensation", claim, 148000000, later=later
    )


def test_a_note_dps_is_not_replaced_by_another_basis():
    assert not _rc(
        "dividends_per_share",
        "1.22",
        "CommonStockDividendsPerShareDeclared",
        [("CommonStockDividendsPerShareCashPaid", "1.20")],
        "1.20",
        later={"CommonStockDividendsPerShareDeclared": (D("1.22"), 2)},
        lines=(
            {},
            {
                "CommonStockDividendsPerShareDeclared": [
                    _line("IS", 20, "Cash dividends declared")
                ]
            },
        ),
    )


def test_a_continuing_operations_element_never_replaces_the_total():
    old, new = (
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    )
    label = "Net Cash Provided by Operating Activities"
    assert not _rc(
        "cfo",
        8884000000,
        new,
        [(old, 13440000000)],
        13440000000,
        later={new: (D(8884000000), M)},
        lines=({old: [_line("CF", 20, label)]}, {new: [_line("CF", 20, label)]}),
    )


def test_a_current_subtotal_that_moves_while_the_total_stands_stays_open():
    claim = [("LiabilitiesCurrent", 169138)]
    later = {"LiabilitiesCurrent": (D(71164), 0), "Liabilities": (D(169138), 0)}
    assert not _rc(
        "current_liabilities",
        71164,
        "LiabilitiesCurrent",
        claim,
        169138,
        later=later,
        total=169138,
    )
    # the total moved with it, or no total is printed: an ordinary restated column
    moved = {**later, "Liabilities": (D(71164), 0)}
    assert _rc(
        "current_liabilities",
        71164,
        "LiabilitiesCurrent",
        claim,
        169138,
        later=moved,
        total=169138,
    )
    assert _rc(
        "current_liabilities",
        9890000000,
        "LiabilitiesCurrent",
        [("LiabilitiesCurrent", 9891000000)],
        9891000000,
        later={"LiabilitiesCurrent": (D(9890000000), M)},
    )


TAG = "NetCashProvidedByUsedInInvestingActivities"
OWN, LATER = "0000707549-17-000100", "0000707549-19-000124"


def _row(acc):
    return {
        "ticker": "LRCX",
        "data_point": "cash_flow_investing",
        "period_end": "2017-06-25",
        "display": t100.SHOWN_VALUE,
        "class": "PROVEN",
        "shown_value": "-2052829000",
        "_shown_acc": acc,
        "tag": TAG,
        "_sector": "general",
        "parts": "",
    }


def _load(monkeypatch, row, accepted):
    hit = {
        "decision": "mapped",
        "flags": "",
        "nodes": f"{TAG}=-2058613000 [R8.htm:20] | why: CF line",
        "locator": "",
        "value": "-2058613000",
        "accession": OWN,
        "grain": "FY",
    }
    steps = {("LRCX", "cash_flow_investing"): [(date(2017, 6, 25), hit)]}
    fact = SimpleNamespace(
        accession=LATER,
        tag=TAG,
        ddate="2017-06-30",
        qtrs=4,
        dims="",
        value=D(-2052829000),
        dcml=-3,
    )
    source = SimpleNamespace(facts=lambda a, t: [fact], face_lines=lambda a, t: [])
    monkeypatch.setattr(t100.dc, "SqlFactSource", lambda conn, **kw: source)
    conn = SimpleNamespace(
        execute=lambda *a: SimpleNamespace(fetchall=lambda: list(accepted.items()))
    )
    t100.attach_restated_columns(conn, [row], steps)
    t100.attach_badges([row], steps)
    return row


def test_export_keeps_a_later_filings_restated_column_shown(monkeypatch):
    accepted = {OWN: datetime(2017, 8, 15), LATER: datetime(2019, 8, 20)}
    row = _load(monkeypatch, _row(LATER), accepted)
    assert row["display"] == t100.SHOWN_VALUE and row["badge"] == "as_printed"
    # the same numbers from the resolver's own filing, or from an EARLIER one: an older serving, still stale
    for r, order in (
        (_row(OWN), accepted),
        (_row(LATER), {OWN: datetime(2020, 1, 1), LATER: datetime(2019, 8, 20)}),
    ):
        got = _load(monkeypatch, r, order)
        assert got["display"] == t100.OPEN and "stale_value" in got["reason"]
