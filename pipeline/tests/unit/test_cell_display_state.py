"""analytics.cell_display_state (migration 0130) and its writer mapper/cell_display_state.py.

Pure tests build the table rows; DB tests run the migration's own SQL (foreign key to core.company stripped, the table
is created in an isolated test database) and prove the writer's scoping and the constraints."""

import re
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from scrooner_pipeline.common.replace_guard import ReplaceWouldDropCells
from scrooner_pipeline.mapper import cell_display_state as cds
from scrooner_pipeline.mapper import top100_coverage as t100

DB = Path(__file__).parents[2] / "db"


def _migration_sql() -> str:
    found = list(DB.glob("pending/0130_cell_display_state.sql")) + list(
        DB.glob("migrations/0130_cell_display_state.sql")
    )
    assert len(found) == 1
    sql = found[0].read_text()
    return re.sub(r"references core\.company \(id\)", "", sql)


def _cell(cid, dp, end, display, hc="", **kw):
    r = {
        "company_id": cid,
        "ticker": "T",
        "data_point": dp,
        "period_end": end,
        "display": display,
        "hide_class": hc,
        "accession": "0001-24-000001",
        "r_page": "R2.htm",
        "evidence": "",
        "reason": "",
    }
    r.update(kw)
    return r


def _effective_hide_classes() -> set[str]:
    """The hide_class CHECK in force: 0130's column CHECK, replaced by the newest later migration that re-adds
    cell_display_state_hide_class_check (0133 added only_after_tax_disclosed; 0130 is applied and never edited)."""
    listed = set(
        re.findall(
            r"'(\w+)'",
            re.search(
                r"hide_class\s+text\s+check \(hide_class in \(([^)]*)\)",
                _migration_sql(),
            ).group(1),
        )
    )
    later = sorted(
        p
        for p in list(DB.glob("pending/*.sql")) + list(DB.glob("migrations/*.sql"))
        if p.name[:4] > "0130"
    )
    for p in later:
        m = re.search(
            r"add constraint cell_display_state_hide_class_check\s+check \(hide_class in \(([^)]*)\)",
            p.read_text(),
        )
        if m:
            listed = set(re.findall(r"'(\w+)'", m.group(1)))
    return listed


def test_hide_class_values_match_the_classes_apply_display_assigns():
    listed = _effective_hide_classes()
    assert listed == set(cds.HIDE_CLASSES)
    # HIDE_ELIGIBLE's values are a subset; verified_absent is assigned directly by apply_display
    assert set(t100.HIDE_ELIGIBLE.values()) | {t100.HC_VERIFIED_ABSENT, t100.HC_NON_USD} == listed


def test_state_rows_grain_hide_class_and_out():
    rows = [
        _cell(1, "cash_and_equivalents", "2024-12-31", t100.SHOWN_VALUE),
        _cell(
            1,
            "revenue",
            "2024-12-31",
            t100.HIDDEN_ROW,
            "structural_not_presented",
            reason="not presented",
        ),
        _cell(1, "sbc", "2024-12-31", t100.OPEN),
    ]
    out = [_cell(1, "net_interest_income", "2024-12-31", "")]
    got = {(t[1], t[3]): t for t in cds.state_rows(rows, out, "run1", "0.68")}
    assert got[("cash_and_equivalents", "I")][4:6] == ("SHOWN_VALUE", None)
    assert got[("revenue", "FY")][4:6] == ("HIDDEN_ROW", "structural_not_presented")
    assert got[("revenue", "FY")][7] == "not presented"
    assert got[("sbc", "FY")][4:6] == ("OPEN", None)
    assert got[("net_interest_income", "FY")][4:11] == (
        "OUT",
        None,
        None,
        None,
        None,
        "0.68",
        "run1",
    )


def test_shown_cell_has_badge_and_value():
    """One-display-path step 2: a SHOWN_VALUE cell carries badge, value and canonical_fact_id after COLUMNS; every
    other cell carries none of them."""
    rows = [
        _cell(
            1,
            "gross_profit",
            "2024-12-31",
            t100.SHOWN_VALUE,
            shown_value="1234.50",
            _badge="derived:revenue-cost_of_revenue",
            _canonical_fact_id=77,
        ),
        _cell(
            1,
            "revenue",
            "2024-12-31",
            t100.SHOWN_VALUE,
            shown_value="9000",
            _badge="as_printed",
            _canonical_fact_id=78,
        ),
        _cell(
            1,
            "sbc",
            "2024-12-31",
            t100.OPEN,
            shown_value="5",
            _badge="as_printed",
            _canonical_fact_id=79,
        ),
        _cell(
            1, "inventory", "2024-12-31", t100.HIDDEN_ROW, "structural_not_presented"
        ),
    ]
    got = {t[1]: t for t in cds.state_rows(rows, [], "r", "v")}
    assert len(cds.COLUMNS + cds.BADGE_COLUMNS + cds.CURRENCY_COLUMNS) == 15
    assert all(len(t) == 15 for t in got.values())
    assert got["gross_profit"][11:14] == (
        "derived:revenue-cost_of_revenue",
        Decimal("1234.50"),
        77,
    )
    assert got["revenue"][11:14] == ("as_printed", Decimal(9000), 78)
    assert got["sbc"][11:14] == (None, None, None)
    assert got["inventory"][11:14] == (None, None, None)


def test_attach_badges_reads_the_resolver_step_and_records_undecided_cells():
    from datetime import date

    steps = {
        ("T", "gross_profit"): [
            (
                date(2024, 12, 31),
                {
                    "decision": "derived_not_printed",
                    "flags": "core;DERIVED",
                    "nodes": "",
                },
            )
        ],
        # FSN month-end key against a 52/53-week true end
        ("T", "revenue"): [
            (date(2024, 9, 30), {"decision": "mapped", "flags": "core", "nodes": ""})
        ],
        ("T", "other_income_expense_net"): [
            (
                date(2024, 12, 31),
                {"decision": "component_sum", "flags": "roles", "nodes": ""},
            )
        ],
    }
    rows = [
        # a derived cell carries its parts (approver 2026-11-29, LLY); without them it is opened (test_derived_parts_recorded)
        _cell(
            1,
            "gross_profit",
            "2024-12-31",
            t100.SHOWN_VALUE,
            _sector="general",
            parts="Revenues=3@0001-24-000001#R2;-CostOfRevenue=1@0001-24-000001#R2",
        ),
        _cell(1, "revenue", "2024-09-28", t100.SHOWN_VALUE, _sector="general"),
        _cell(
            1,
            "other_income_expense_net",
            "2024-12-31",
            t100.SHOWN_VALUE,
            _sector="general",
            parts="OtherNonoperatingIncomeExpense=1@0001-24-000001#R2;InvestmentIncomeInterest=2@0001-24-000001#R2",
        ),
        _cell(
            1, "cash_and_equivalents", "2024-12-31", t100.SHOWN_VALUE, _sector="general"
        ),
        _cell(1, "gross_profit", "2023-12-31", t100.OPEN, _sector="general"),
    ]
    t100.attach_badges(rows, steps)
    assert [r["_badge"] for r in rows] == [
        "derived:revenue-cost_of_revenue",
        "as_printed",
        # a sum of printed non-operating lines has its own step (MA/WMT 2026-11-22)
        "derived:sum(printed nonoperating lines)",
        None,
        None,
    ]
    # a shown cell with no resolver row and no located printed fact fits no step: OPEN with the reason, never shown
    # with a blank badge
    assert rows[3]["_badge_issue"] == "no_resolver_row"
    assert (rows[3]["display"], rows[3]["reason_code"]) == (
        t100.OPEN,
        t100.NO_REGISTRY_STEP,
    )
    assert [r["display"] for r in rows[:3]] == [t100.SHOWN_VALUE] * 3
    assert rows[4]["_badge_issue"] == "" and rows[4]["display"] == t100.OPEN


def test_attach_badges_reads_the_cells_own_evidence_when_the_resolver_names_no_step():
    """MA net_income FY2024-25 (approver 2026-11-22): the resolver says no_role, the cell proof shows ProfitLoss on R3.
    One printed fact -> as_printed; printed parts of one filing that add up -> the additive step; a resolver row that
    names an unplaceable step is never second-guessed; anything else is OPEN no_registry_step. Mutation: drop the
    proof_step fallback and the first two cells lose their badge."""
    from datetime import date

    acc = "0001141391-25-000011"
    rows = [
        _cell(
            1,
            "net_income",
            "2024-12-31",
            t100.SHOWN_VALUE,
            _sector="general",
            accession=acc,
            r_page="R3.htm",
            tag="ProfitLoss",
            shown_value="12874000000",
            parts="",
        ),
        _cell(
            1,
            "shares_outstanding",
            "2024-12-31",
            t100.SHOWN_VALUE,
            _sector="general",
            accession=acc,
            r_page="R6.htm",
            tag="CommonStockSharesOutstanding",
            shown_value="894000000",
            parts=f"CommonStockSharesOutstanding[ClassOfStock=CommonClassA]=887000000@{acc}#R6;"
            f"CommonStockSharesOutstanding[ClassOfStock=CommonClassB]=7000000@{acc}#R6",
        ),
        # parts that do not add up to the shown value: no step
        _cell(
            1,
            "interest_expense",
            "2024-12-31",
            t100.SHOWN_VALUE,
            _sector="general",
            accession=acc,
            r_page="R3.htm",
            tag="A,B",
            shown_value="10",
            parts=f"A=4@{acc}#R3;B=5@{acc}#R3",
        ),
        # the resolver names a step the registry cannot place (current_assets has no additive step; inventory has one since
        # the 2026-12-22 ruling): stays undecided (no evidence override)
        _cell(
            1,
            "current_assets",
            "2024-12-31",
            t100.SHOWN_VALUE,
            _sector="general",
            accession=acc,
            r_page="R2.htm",
            tag="AssetsCurrent",
            shown_value="5",
            parts="",
        ),
    ]
    steps = {
        ("T", "current_assets"): [
            (
                date(2024, 12, 31),
                {"decision": "component_sum", "flags": "", "nodes": ""},
            )
        ]
    }
    t100.attach_badges(rows, steps)
    assert [r["badge"] for r in rows] == [
        "as_printed",
        "derived:sum(class shares outstanding)",
        "",
        "",
    ]
    assert [r["display"] for r in rows] == [
        t100.SHOWN_VALUE,
        t100.SHOWN_VALUE,
        t100.OPEN,
        t100.OPEN,
    ]
    assert rows[3]["_badge_issue"].startswith("badge_undecided")
    assert all(r["reason_code"] == t100.NO_REGISTRY_STEP for r in rows[2:])


def test_writer_writes_the_0130_columns_until_0135():
    assert (
        cds.WRITE_BADGE_COLUMNS is True
    )  # gated on the columns existing (badge_columns_present)
    assert "badge" not in cds.INSERT_SQL


def test_hidden_cell_with_a_pipeline_state_class_is_refused():
    with pytest.raises(ValueError):
        cds.state_rows(
            [_cell(1, "sbc", "2024-12-31", t100.HIDDEN_YEAR, "")], [], "r", None
        )
    with pytest.raises(ValueError):
        cds.state_rows(
            [_cell(1, "sbc", "2024-12-31", t100.HIDDEN_YEAR, "era_unmapped")],
            [],
            "r",
            None,
        )


@pytest.fixture
def db(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        c.execute(
            "drop schema if exists analytics cascade; drop schema if exists core cascade"
        )
        c.execute("create schema core; create schema analytics")
        c.execute(_migration_sql())
        c.commit()
        yield c


def _count(c, cid):
    return c.execute(
        "select count(*) from analytics.cell_display_state where company_id = %s",
        (cid,),
    ).fetchone()[0]


def test_writer_replaces_only_the_exported_company(db):
    base = [
        _cell(1, "revenue", "2023-12-31", t100.SHOWN_VALUE),
        _cell(1, "revenue", "2024-12-31", t100.SHOWN_VALUE),
        _cell(2, "revenue", "2024-12-31", t100.SHOWN_VALUE),
        _cell(2, "sbc", "2024-12-31", t100.OPEN),
    ]
    cds.write_display_state(db, cds.state_rows(base, [], "r1", "0.68"))
    assert (_count(db, 1), _count(db, 2)) == (2, 2)
    # re-export company 1 alone with its cells now hidden or open, one of them with a reason: company 2 is untouched
    again = [
        _cell(1, "revenue", "2023-12-31", t100.OPEN),
        _cell(1, "revenue", "2024-12-31", t100.HIDDEN_ROW, "structural_not_presented"),
    ]
    written = cds.write_display_state(db, cds.state_rows(again, [], "r2", "0.69"))
    assert written == {1: 2}
    assert (_count(db, 1), _count(db, 2)) == (2, 2)
    assert db.execute(
        "select distinct run_id from analytics.cell_display_state where company_id = 2"
    ).fetchall() == [("r1",)]
    assert db.execute(
        "select display, hide_class from analytics.cell_display_state where company_id = 1 order by period_end desc limit 1"
    ).fetchall() == [("HIDDEN_ROW", "structural_not_presented")]


def test_writer_aborts_a_company_whose_shown_cell_would_vanish(db):
    """Dhairya 2026-12-27 guard ruling, within founder 11-04/11-11/11-16. The other companies are written and the run
    still fails."""
    base = [
        _cell(1, "revenue", "2023-12-31", t100.SHOWN_VALUE),
        _cell(1, "revenue", "2024-12-31", t100.SHOWN_VALUE),
        _cell(2, "revenue", "2024-12-31", t100.SHOWN_VALUE),
    ]
    cds.write_display_state(db, cds.state_rows(base, [], "r1", None))
    again = [
        _cell(1, "revenue", "2024-12-31", t100.SHOWN_VALUE),
        _cell(2, "revenue", "2024-12-31", t100.SHOWN_VALUE),
    ]
    with pytest.raises(ReplaceWouldDropCells, match="company 1: 1 cells"):
        cds.write_display_state(db, cds.state_rows(again, [], "r2", None))
    assert db.execute(
        "select company_id, run_id, count(*) from analytics.cell_display_state group by 1, 2 order by 1"
    ).fetchall() == [(1, "r1", 2), (2, "r2", 1)]


def test_writer_batches_and_rolls_back_a_company_on_error(db):
    cells = [_cell(1, "revenue", "2024-12-31", t100.SHOWN_VALUE)]
    cds.write_display_state(db, cds.state_rows(cells, [], "r1", None))
    rows = cds.state_rows(
        [
            _cell(1, "revenue", "2024-12-31", t100.SHOWN_VALUE),
            _cell(1, "sbc", "2024-12-31", t100.OPEN),
        ],
        [],
        "r2",
        None,
    )
    bad = rows + [
        (1, "x", "2024-12-31", "FY", "HIDDEN_ROW", None, None, None, None, None, "r2")
    ]
    with pytest.raises(psycopg.errors.CheckViolation):
        cds.write_display_state(db, bad)
    # the failed company transaction rolled back: the old row is still there
    assert db.execute(
        "select run_id from analytics.cell_display_state where company_id = 1"
    ).fetchall() == [("r1",)]


def test_batch_size_is_capped():
    assert cds.BATCH <= 5000


@pytest.mark.parametrize(
    "display,hc",
    [
        ("HIDDEN_ROW", None),
        ("HIDDEN_YEAR", None),
        ("SHOWN_VALUE", "pre_filing"),
        ("OPEN", "verified_absent"),
        ("OUT", "structural_not_presented"),
        ("HIDDEN_YEAR", "era_unmapped"),
        ("MAYBE", None),
    ],
)
def test_constraint_refuses_bad_combinations(db, display, hc):
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(
            "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, hide_class) "
            "values (1, 'x', '2024-12-31', 'FY', %s, %s)",
            (display, hc),
        )


@pytest.mark.parametrize(
    "display,hc",
    [
        ("HIDDEN_ROW", "structural_not_presented"),
        ("HIDDEN_YEAR", "line_presented_combined"),
        ("HIDDEN_YEAR", "pre_filing"),
        ("HIDDEN_ROW", "verified_absent"),
        ("SHOWN_VALUE", None),
        ("OUT", None),
        ("OPEN", None),
    ],
)
def test_constraint_accepts_valid_combinations(db, display, hc):
    db.execute(
        "insert into analytics.cell_display_state (company_id, data_point, period_end, grain, display, hide_class) "
        "values (1, 'x', '2024-12-31', 'FY', %s, %s)",
        (display, hc),
    )


def test_every_flow_coverage_export_writes_display_state():
    flow = (Path(__file__).parents[3] / "scripts" / "top100_flow.sh").read_text()
    calls = [
        ln for ln in flow.splitlines() if "pipeline/scripts/top100_coverage.py" in ln
    ]
    # the preflight writes nothing; every real export (main, certified hold, recovery) writes the display state
    assert [ln for ln in calls if "--preflight" in ln] and len(calls) == 4
    assert all("--write-display-state" in ln for ln in calls if "--preflight" not in ln)
    assert not any("default_transaction_read_only" in ln for ln in calls)


def test_a_summed_cell_without_parts_is_never_shown_bmy_opex():
    """Verifier 2026-11-22 (BMY operating_expenses FY2017-18, coverage 2a1319707e95): a cell badged derived:sum(...)
    must export the printed parts it adds; without them it is OPEN with the reason, never shown. A read whose element
    lists each line with its value exports those parts. Mutation: drop the derived:sum check in attach_badges."""
    from datetime import date

    steps = {
        ("T", "operating_expenses"): [
            (
                date(2017, 12, 31),
                {
                    "decision": "mapped",
                    "flags": "filing_read;text_stated;derived:sum(printed operating lines)",
                    "nodes": "",
                },
            )
        ],
    }
    bare = _cell(
        1, "operating_expenses", "2017-12-31", t100.SHOWN_VALUE, _sector="general"
    )
    acc = "0000014272-20-000082"
    loc = (
        "R2.htm (us-gaap:SellingGeneralAndAdministrativeExpense=4751000000 + us-gaap:ResearchAndDevelopmentExpense=6468000000"
        " + bmy:AmortizationofAcquiredIntangibleAssets=97000000 (the printed operating lines)) of "
        + acc
        + ", read FY2017 10-K"
    )
    parts = t100.locator_valued_parts(loc, acc, Decimal("11316000000"))
    assert parts == (
        f"SellingGeneralAndAdministrativeExpense=4751000000@{acc}#R2;ResearchAndDevelopmentExpense=6468000000@{acc}#R2;"
        f"AmortizationofAcquiredIntangibleAssets=97000000@{acc}#R2"
    )
    assert (
        t100.locator_valued_parts(loc, acc, Decimal("11316000001")) == ""
    )  # parts must add up
    full = _cell(
        2,
        "operating_expenses",
        "2017-12-31",
        t100.SHOWN_VALUE,
        _sector="general",
        parts=parts,
    )
    full["company_id"] = 1
    t100.attach_badges([bare, full], steps)
    assert (bare["display"], bare["reason_code"]) == (t100.OPEN, t100.NO_REGISTRY_STEP)
    assert "without parts" in bare["reason"]
    assert (full["display"], full["badge"]) == (
        t100.SHOWN_VALUE,
        "derived:sum(printed operating lines)",
    )


def test_every_open_cell_carries_a_reason():
    """Founder rule: an OPEN cell is never written without a reason (18,873 such cells on 2026-12-21). A route that set
    no evidence or reason text gets one named from the cell's class, code, verdict and value."""
    rows = [
        _cell(
            1,
            "revenue",
            "2024-12-31",
            t100.OPEN,
            **{"class": "UNCHECKED", "reason_code": "", "shown_value": "5"},
        ),
        _cell(
            1,
            "sga_expense",
            "2024-12-31",
            t100.OPEN,
            **{"class": "BLANK", "reason_code": "no_docmap"},
        ),
        _cell(
            1,
            "cfo",
            "2024-12-31",
            t100.OPEN,
            **{"class": "DISAGREE", "reason_code": "", "shown_value": "7"},
        ),
        _cell(1, "ppe_net", "2024-12-31", t100.OPEN, evidence="kept as written"),
    ]
    ev = {
        t[1]: t[cds.COLUMNS.index("evidence")]
        for t in cds.state_rows(rows, [], "run", "v")
    }
    assert all(ev.values())
    assert ev["revenue"].startswith("unproven_value: value 5 has no PROVEN verdict")
    assert ev["sga_expense"].startswith("blank:no_docmap: nothing served")
    assert ev["cfo"].startswith("proof_disagrees: ")
    assert ev["ppe_net"] == "kept as written"


def test_a_split_rebased_badge_is_never_put_on_an_as_printed_value():
    """Coordinator 2026-12-25: LRCX weighted_basic_shares FY2019 was shown at the printed 152,478,000 under the badge
    derived:split_rebased(10, ...), because the display write read the CURRENT resolver row (re-based 1,524,780,000)
    while canonical_fact still held an older serving. The badge must describe the shown value: a split-rebased row whose
    re-based value is not the shown value opens the cell; the re-based value keeps it shown."""
    from datetime import date

    why = (
        "WeightedAverageNumberOfSharesOutstandingBasic=152478000.0000 [R2.htm:16] | why: IS face "
        "WeightedAverageNumberOfSharesOutstandingBasic; split basis (X142): filed 2019-08-20 before 1 stock split(s) "
        "(10-for-1 between 2024-08-29 and 2025-08-11 [pair:weighted_basic_shares:0000707549-24-000106>"
        "0000707549-26-000037]): the mapped value 152478000 x 10 = 1524780000 on the post-split basis (derived; EPS is "
        "never scaled)"
    )
    row = {
        "decision": "derived_not_printed",
        "flags": "roles;split_basis_derived",
        "nodes": why,
        "locator": "",
        "value": "1524780000",
    }
    steps = {("T", "weighted_basic_shares"): [(date(2019, 6, 30), row)]}
    kw = dict(
        _sector="general",
        tag="WeightedAverageNumberOfSharesOutstandingBasic",
        parts="WeightedAverageNumberOfSharesOutstandingBasic=152478000@0000707549-19-000124#R2",
    )
    stale = _cell(
        1,
        "weighted_basic_shares",
        "2019-06-30",
        t100.SHOWN_VALUE,
        shown_value="152478000",
        **kw,
    )
    fresh = _cell(
        1,
        "weighted_basic_shares",
        "2019-06-30",
        t100.SHOWN_VALUE,
        shown_value="1524780000",
        **kw,
    )
    t100.attach_badges([stale, fresh], steps)
    assert fresh["display"] == t100.SHOWN_VALUE
    assert fresh["_badge"].startswith("derived:split_rebased(10, ")
    assert (stale["display"], stale["reason_code"], stale["badge"]) == (
        t100.OPEN,
        t100.NO_REGISTRY_STEP,
        "",
    )
    assert "stale_value: shown 152478000, resolver derived_not_printed value 1524780000" in stale["reason"]


def test_a_cell_whose_current_resolver_row_has_no_value_is_not_shown_with_an_older_value():
    """Coordinator 2026-12-25: GM depreciation_amortization FY2018-25 and CTAS cost_of_revenue FY2017-18 stayed SHOWN_VALUE
    with the older canonical value under the badge combined:<label>, after the resolver turned the rows into decision
    combined (no value). The badge describes the value beside it: a combined row with no value opens the cell; a mapped
    row whose value is the shown value keeps it shown, whatever the badge."""
    from datetime import date

    combined = {
        "decision": "combined",
        "flags": "core;hint_ranked;label_beyond;only_combined;only_combined_years;role_siblings",
        "nodes": "",
        "locator": "",
        "value": "",
    }
    mapped = dict(combined, decision="mapped", flags="", value="635312000")
    steps = {
        ("T", "cost_of_revenue"): [(date(2017, 5, 31), combined), (date(2018, 5, 31), mapped)]
    }
    kw = dict(_sector="general", tag="CostOfOtherServices", parts="")
    old = _cell(1, "cost_of_revenue", "2017-05-31", t100.SHOWN_VALUE, shown_value="635312000", **kw)
    ok = _cell(1, "cost_of_revenue", "2018-05-31", t100.SHOWN_VALUE, shown_value="635312000", **kw)
    stale_mapped = _cell(1, "cost_of_revenue", "2018-05-31", t100.SHOWN_VALUE, shown_value="1", **kw)
    t100.attach_badges([old, ok, stale_mapped], steps)
    assert (old["display"], old["badge"], old["reason_code"]) == (t100.OPEN, "", t100.NO_REGISTRY_STEP)
    assert "decision combined carries no value" in old["reason"]
    assert ok["display"] == t100.SHOWN_VALUE and ok["badge"]
    assert stale_mapped["display"] == t100.OPEN


def test_native_currency_is_the_last_column_and_survives_a_demotion():
    base = {
        "company_id": 1, "ticker": "T", "data_point": "revenue", "period_end": "2024-12-31", "display": t100.SHOWN_VALUE,
        "accession": "A", "shown_value": "5", "_native_currency": "EUR", "_grain": "FY",
    }
    got = cds.state_rows([base], [], "r", "v")
    assert cds.CURRENCY_COLUMNS == ("reporting_currency",) and got[0][-1] == "EUR"
    demoted, n = cds.demote_unbadged(got)  # no badge: the SHOWN cell becomes OPEN, the currency stays
    assert n == 1 and demoted[0][-1] == "EUR" and demoted[0][cds.COLUMNS.index("display")] == t100.OPEN
    other = dict(base, data_point="cost_of_revenue")
    other.pop("_native_currency")
    assert cds.state_rows([other], [], "r", "v")[0][-1] is None


def test_writer_invalidates_each_rewritten_company_certificate_cells(db):
    # coordinator 2026-12-25 (MA other income: certified values changed under the same accession): after a company's display
    # rewrite the writer calls analytics.invalidate_display_cell_certificates(company) (0141/0146 stamp the stale cells), so
    # no certified badge sits on a changed value; one shared place, never by hand. A stub records the calls here.
    cells = [_cell(1, "revenue", "2024-12-31", t100.SHOWN_VALUE), _cell(2, "revenue", "2024-12-31", t100.SHOWN_VALUE)]
    # no function (before 0132): the writer still writes, and calls nothing
    assert cds.write_display_state(db, cds.state_rows(cells, [], "r0", None)).cert_invalidated == 0
    db.execute("create table analytics.zz_invalidate_calls (company_id bigint)")
    db.execute(
        "create function analytics.invalidate_display_cell_certificates(p_company_id bigint default null) returns bigint "
        "language sql as $$ insert into analytics.zz_invalidate_calls values (p_company_id); select 2::bigint $$"
    )
    db.commit()
    written = cds.write_display_state(db, cds.state_rows(cells, [], "r1", None))
    assert written.cert_invalidated == 4
    assert db.execute("select company_id from analytics.zz_invalidate_calls order by 1").fetchall() == [(1,), (2,)]
