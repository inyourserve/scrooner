"""One selector (common/authority) for the resolver, the certification and the status view: X233 (an amendment takes its
original filing's place) and X237 (a later print that only re-rounds is the same value). The SQL the view and the
certification read is generated from the Python selector's constants; these tests hold the two together."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from itertools import product
from types import SimpleNamespace

import pytest

from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import display_cert_load as dl
from scrooner_pipeline.common import authority as au
from scrooner_pipeline.mapper import cell_rules as cr
from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import structural_direct as sd
from test_display_cert_load import (  # noqa: F401  (db, db139 are fixtures)
    GILD,
    ROOT,
    _later,
    _seed,
    _sql,
    _st,
    _val,
    _y,
    db,
    db139,
)

PRECISE, COARSE = (
    Decimal(486808272),
    Decimal(486809000),
)  # XXI total_liabilities 2025-12-31


def test_the_pending_view_is_generated_from_the_selector():
    assert _sql("0156") == dc.status_view_0156(_sql("0152"))
    later = au.place_sql("lf", "k.tag_ids", "k.ddate", "k.qtrs")
    assert later in dc.RESTATE_PRINTS_SQL
    assert "lf.form ~ '^(10-K|10-Q|20-F|40-F)'" in _sql("0156")
    assert au.same_print_sql("base.value", "later.value", "later.dcml") in _sql("0156")


def test_same_print_sql_equals_the_python_comparison(db):
    values = [Decimal(v) for v in (486808272, 486809000, 486808500, 486810000, 169138)]
    rows = list(
        product(
            values,
            values,
            (None, 32767, -32768, -6, -3, 0, 2),
            (0, 1, 2, 9),
            (False, True),
        )
    )
    cond = au.same_print_sql("a", "b", "d", "n", "r")
    got = db.execute(
        f"select {cond} from unnest(%s::numeric[], %s::numeric[], %s::int[], %s::int[], %s::bool[]) "
        "with ordinality t(a, b, d, n, r, i) order by i",
        [list(c) for c in zip(*rows)],
    ).fetchall()
    want = [au.same_print(a, b, d, n, r) for a, b, d, n, r in rows]
    assert [g[0] for g in got] == want and True in want and False in want


# name, then (accession, form, period, accepted, element, value, label); the amendment rule's cases
PLACE_CASES = {
    "aifc_unchanged_repeat": [
        ("Q", "10-Q", (2017, 9, 30), (2017, 11, 14), "A", 16291000, ""),
        ("K", "10-K", (2017, 12, 31), (2018, 6, 12), "A", 1119000, ""),
        ("QA", "10-Q/A", (2017, 9, 30), (2018, 11, 13), "A", 16291000, ""),
    ],
    "hp_changed": [
        ("K", "10-K", (2022, 10, 31), (2022, 12, 6), "A", -2918, ""),
        ("Q", "10-Q", (2023, 1, 31), (2023, 3, 1), "A", -2918, ""),
        ("KA", "10-K/A", (2022, 10, 31), (2023, 9, 11), "A", -3025, ""),
    ],
    "labelled_restated": [
        ("K", "10-K", (2022, 12, 31), (2023, 3, 1), "A", 5, ""),
        ("KA", "10-K/A", (2022, 12, 31), (2023, 9, 1), "A", 5, "Total (As Restated)"),
    ],
    "another_element": [
        ("K", "10-K", (2016, 12, 31), (2017, 3, 16), "A", 191, ""),
        ("KA", "10-K/A", (2016, 12, 31), (2018, 11, 13), "B", 191, ""),
    ],
    "changed_then_repeated_then_reverted": [
        ("K", "10-K", (2017, 12, 31), (2018, 3, 1), "A", 5, ""),
        ("K1", "10-K/A", (2017, 12, 31), (2018, 6, 1), "A", 7, ""),
        ("K2", "10-K/A", (2017, 12, 31), (2018, 9, 1), "A", 7, ""),
        ("K3", "10-K/A", (2017, 12, 31), (2018, 12, 1), "A", 5, ""),
    ],
    # the original prints no such column (its row is inserted without a value below)
    "column_the_original_never_printed": [
        ("Q", "10-Q", (2021, 4, 30), (2021, 6, 14), "A", None, ""),
        ("QA", "10-Q/A", (2021, 4, 30), (2023, 3, 17), "A", 7, "Total (As Restated)"),
        ("QA2", "10-Q/A", (2021, 4, 30), (2023, 6, 1), "A", 8, ""),
    ],
    "no_original": [("KA", "10-K/A", (2015, 12, 31), (2019, 2, 1), "A", 5, "")],
}


def test_place_sql_places_amendments_as_the_python_selector(db):
    column = date(2014, 12, 31)
    tags = {"A": 910001, "B": 910002}
    for name, tag_id in tags.items():
        db.execute(
            "insert into fsn.tag (id, tag, version) overriding system value values (%s, %s, 'p')",
            (tag_id, f"Place{name}"),
        )
    for company, (name, rows) in enumerate(PLACE_CASES.items(), start=1):
        filings, figures = {}, {}
        for acc, form, period, accepted, element, value, label in rows:
            key = f"{name}:{acc}"
            fid = db.execute(
                "insert into fsn.filing (accession, company_id, cik, form, fsn_set, accepted, period) "
                "values (%s, %s, 'x', %s, 's', %s, %s) returning id",
                (key, company, form, datetime(*accepted), date(*period)),
            ).fetchone()[0]
            if value is not None:
                db.execute(
                    "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, iprx, coreg, value, dcml) "
                    "values (%s, %s, %s, %s, 0, 'USD', 0, 0, '', %s, 0)",
                    (fid, company, tags[element], column, value),
                )
                db.execute(
                    "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id, plabel, negating) "
                    "values (%s, 2, 1, 'BS', false, %s, %s, false)",
                    (fid, tags[element], label),
                )
            filings[key] = (form, date(*period), datetime(*accepted))
            figures[key] = (
                None
                if value is None
                else au.Figure(
                    ((f"Place{element}", Decimal(value), 0),),
                    bool(au.RESTATEMENT_LABEL.search(label)),
                    frozenset({Decimal(value or 0)}),
                )
            )
        place = au.filing_places(filings, figures)
        expr = au.place_sql(
            "x",
            "array[910001, 910002]::bigint[]",
            f"'{column.isoformat()}'::date",
            "0",
        )
        got = dict(
            db.execute(
                f"select x.accession, coalesce({expr}, {au.order_sql('x')}) from fsn.filing x where x.company_id = %s",
                (company,),
            ).fetchall()
        )
        assert {k: au.stamp(tuple(v)) for k, v in got.items()} == {
            k: v[0] for k, v in place.items()
        }, name


def _xxi(db, children=2):
    """A GILD instant cell restated as XXI: the 10-K prints 486,808,272 whole; a later 10-Q prints 486,809 thousands."""
    cert = dl.parse(GILD, ROOT)
    cell = next(
        x
        for x in cert.cells
        if x.grain == "I"
        and x.display == "SHOWN_VALUE"
        and len(x.restate_keys) == 1
        and not x.restate_keys[0][1]
        and x.restate_keys[0][0] not in ("Assets", "LiabilitiesAndStockholdersEquity")
    )
    object.__setattr__(cell, "shown_value", PRECISE)
    tags = _seed(db, cert)
    dl.load(db, cert, apply=True)
    for num in ("0152", "0156"):
        db.execute(_sql(num))
    tag, end, base = cell.restate_keys[0][0], cell.period_end, cell.accession
    db.execute("update fsn.filing set period = %s where accession = %s", (end, base))
    later = "0000000000-27-000060"
    _later(
        db,
        cert,
        later,
        "2027-05-01",
        end.replace(year=end.year + 1, month=3, day=31),
        form="10-Q",
        fye=end.strftime("%m%d"),
    )
    _val(db, cert, tags, later, "Assets", end, 0, 1)
    _val(db, cert, tags, later, tag, end, 0, COARSE, dcml=-3)
    _val(db, cert, tags, base, tag, end, 0, PRECISE, dcml=0)
    for acc, filed in ((base, "2020-01-01"), (later, "2027-05-01")):
        db.execute(
            "update fsn.filing set filed = %s where accession = %s", (filed, acc)
        )
        db.execute(
            "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id, plabel, negating) "
            "select id, 2, 1, 'BS', false, %s, 'Total liabilities', false from fsn.filing where accession = %s",
            (tags[tag], acc),
        )
    for n in range(children):
        db.execute(
            "insert into fsn.tag (id, tag, version) overriding system value values (%s, %s, 'v')",
            (900000 + n, f"Child{n}"),
        )
        db.execute(
            "insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) "
            "select id, 1, %s, %s, %s, 1 from fsn.filing where accession = %s",
            (n + 1, tags[tag], 900000 + n, later),
        )
    db.commit()
    judged = (
        cell.data_point,
        "2025",
        end.isoformat(),
        0,
        base,
        [(tag, "", 1)],
        PRECISE,
    )
    return cert, cell, tag, later, judged


def test_xxi_is_the_same_value_in_the_view_the_certification_and_the_resolver(db139):
    db = db139
    cert, cell, tag, later, judged = _xxi(db)
    source = dc.SqlFactSource(db)
    assert _st(db, cell) == "valid"  # the status view
    assert [
        d for d in dc.restate_decisions([judged], source) if d.severity == "FAIL"
    ] == []  # certification
    assert (
        cr.authoritative_copies([judged], source) == {}
    )  # the resolver's decision 12 read
    face = au.load_face_indexes(db, [cert.company_id])[cert.company_id]
    assert face.rounding_kept(tag, None, cell.period_end, "instant") == (
        frozenset({later}),
        cell.accession,
    )
    # a resolver cell that read the coarse print is served from the precise one, its claim with it
    served = {
        "canonical_concept_id": 1,
        "period_id": 1,
        "value": COARSE,
        "serve_note": "n",
        "_accession": later,
        "_restate": (
            cell.data_point,
            "2025",
            cell.period_end.isoformat(),
            0,
            later,
            [(tag, "", 1)],
            COARSE,
        ),
    }
    stats = {
        "resolver_values": [
            {
                "canonical_concept_id": 1,
                "period_id": 1,
                "value": COARSE,
                "accession": later,
            }
        ]
    }
    assert (
        sd.keep_precise_cells(
            db,
            cert.company_id,
            [served],
            {},
            stats,
            {1: (None, cell.period_end, "instant")},
        )
        == 1
    )
    assert (served["value"], served["_accession"]) == (PRECISE, cell.accession)
    assert stats["resolver_values"][0]["value"] == PRECISE


def test_without_the_footing_allowance_all_three_read_a_restatement(db139):
    """Control: no calc linkbase, so the strict half unit: 728 is a different value everywhere."""
    db = db139
    cert, cell, tag, later, judged = _xxi(db, children=0)
    source = dc.SqlFactSource(db)
    assert _st(db, cell) == "stale_restated"
    assert [
        d.later_acc
        for d in dc.restate_decisions([judged], source)
        if d.severity == "FAIL"
    ] == [later]
    assert cr.authoritative_copies([judged], source)
    face = au.load_face_indexes(db, [cert.company_id])[cert.company_id]
    assert face.rounding_kept(tag, None, cell.period_end, "instant") is None


def test_the_view_and_the_certification_give_an_amendment_its_originals_place(db139):
    """AIFC: a later 10-K prints the value; the 10-Q/A of a quarter whose original preceded that 10-K repeats an older
    figure. Under the 0152 view it is a restatement."""
    db = db139
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = next(
        x
        for x in cert.cells
        if x.grain == "I"
        and x.display == "SHOWN_VALUE"
        and len(x.restate_keys) == 1
        and not x.restate_keys[0][1]
        and x.restate_keys[0][0] not in ("Assets", "LiabilitiesAndStockholdersEquity")
    )
    dl.load(db, cert, apply=True)
    for num in ("0152", "0156"):
        db.execute(_sql(num))
    tag, end = cell.restate_keys[0][0], cell.period_end
    quarter = end.replace(year=end.year + 1, month=9, day=30)
    old = cell.shown_value + 10**10
    for acc, form, accepted, period, value in (
        ("0000000000-27-000050", "10-Q", "2026-11-01", quarter, old),
        ("0000000000-27-000051", "10-K", "2027-02-01", _y(cell, 1), cell.shown_value),
        ("0000000000-27-000052", "10-Q/A", "2027-06-01", quarter, old),
    ):
        _later(db, cert, acc, accepted, period, form=form, fye=end.strftime("%m%d"))
        _val(db, cert, tags, acc, "Assets", end, 0, 1)
        _val(db, cert, tags, acc, tag, end, 0, value)
    assert _st(db, cell) == "valid"
    judged = (
        cell.data_point,
        "2025",
        end.isoformat(),
        0,
        cell.accession,
        [(tag, "", 1)],
        cell.shown_value,
    )
    assert [
        d
        for d in dc.restate_decisions([judged], dc.SqlFactSource(db))
        if d.severity == "FAIL"
    ] == []
    db.execute(_sql("0152"))
    db.commit()
    assert _st(db, cell) == "stale_restated"


# The three X233 fixtures, run through both: the Python selector picks a filing, and the 0156 view and the certification
# call a certificate "valid" exactly when that pick prints the certified value. Each row: (accession, form, period of
# report as "base" / "quarter" / "next", filed, value as "shown" / "other").
ONE_PICK = {
    # AIFC Dec 2016 inventory: a later 10-K recast; the 10-Q/A filed after it repeats the older figure
    "aifc_recast_stands": (
        [
            ("0000000000-27-000050", "10-Q", "quarter", "2026-11-01", "other"),
            ("0000000000-27-000051", "10-K", "next", "2027-02-01", "shown"),
            ("0000000000-27-000052", "10-Q/A", "quarter", "2027-06-01", "other"),
        ],
        "0000000000-27-000051",
    ),
    "amendment_beats_its_original": (
        [("0000000000-27-000060", "10-K/A", "base", "2027-06-01", "other")],
        "0000000000-27-000060",
    ),
    "a_later_filing_beats_both": (
        [
            ("0000000000-27-000070", "10-K", "next", "2027-02-01", "shown"),
            ("0000000000-27-000071", "10-K/A", "base", "2027-06-01", "other"),
        ],
        "0000000000-27-000070",
    ),
}


@pytest.mark.parametrize("name", ONE_PICK)
def test_the_view_and_the_python_selector_pick_the_same_filing(db139, name):
    db = db139
    rows, pick = ONE_PICK[name]
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = next(
        x
        for x in cert.cells
        if x.grain == "I"
        and x.display == "SHOWN_VALUE"
        and len(x.restate_keys) == 1
        and not x.restate_keys[0][1]
        and x.restate_keys[0][0] not in ("Assets", "LiabilitiesAndStockholdersEquity")
    )
    dl.load(db, cert, apply=True)
    for num in ("0152", "0156"):
        db.execute(_sql(num))
    tag, end, base = cell.restate_keys[0][0], cell.period_end, cell.accession
    values = {"shown": cell.shown_value, "other": cell.shown_value + 10**10}
    periods = {
        "base": end,
        "quarter": end.replace(year=end.year + 1, month=9, day=30),
        "next": _y(cell, 1),
    }
    db.execute(
        "update fsn.filing set period = %s, filed = '2026-02-01', form = '10-K' where accession = %s",
        (end, base),
    )
    _val(db, cert, tags, base, tag, end, 0, cell.shown_value)
    for acc, form, period, filed, value in rows:
        _later(
            db, cert, acc, filed, periods[period], form=form, fye=end.strftime("%m%d")
        )
        db.execute(
            "update fsn.filing set filed = %s where accession = %s", (filed, acc)
        )
        _val(db, cert, tags, acc, "Assets", end, 0, 1)
        _val(db, cert, tags, acc, tag, end, 0, values[value])
    for acc in (base, *(r[0] for r in rows)):
        db.execute(
            "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id, plabel, negating) "
            "select id, 2, 1, 'BS', false, %s, 'Line', false from fsn.filing where accession = %s",
            (tags[tag], acc),
        )
    db.commit()

    face = au.load_face_indexes(db, [cert.company_id])[cert.company_id]
    assert face.statement_filing("BS", None, end, "instant", [tag]) == pick
    printed = dict(
        (r[0], values[r[4]]) for r in rows
    ) | {base: cell.shown_value}  # fmt: skip
    stands = printed[pick] == cell.shown_value
    assert _st(db, cell) == ("valid" if stands else "stale_restated")
    judged = (
        cell.data_point,
        "2025",
        end.isoformat(),
        0,
        base,
        [(tag, "", 1)],
        cell.shown_value,
    )
    failed = [
        d.later_acc
        for d in dc.restate_decisions([judged], dc.SqlFactSource(db))
        if d.severity == "FAIL"
    ]
    assert failed == ([] if stands else [pick])
    # the SQL order itself: the row that orders last among the filings that print the column is the Python pick
    order = au.place_row_sql(
        "x", "array[%s]::bigint[]" % tags[tag], f"'{end}'::date", "0"
    )
    assert (
        db.execute(
            f"select x.accession from fsn.filing x where x.accession = any(%s) order by {order} desc limit 1",
            ([base, *(r[0] for r in rows)],),
        ).fetchone()[0]
        == pick
    )


# F2 parity: the selector decides, writes the held print; the 0156 view only reads that row. Each case: (cell, the values
# the certified 10-K prints, the values a later 10-K prints, its equity-statement share balance, the held tag). A value
# map is (tag, year offset from the cell) -> value; "shown" is the certified value.
HELD = {
    # 1036: the later 10-K tags the year's EPS 100x small; its other years' columns give the share count
    "eps_scale_1036": (
        ("basic_eps", "FY"),
        {("EarningsPerShareBasic", 0): "shown", ("NetIncomeLoss", 0): 18108000000},
        {
            ("EarningsPerShareBasic", 0): "0.1237",
            ("NetIncomeLoss", 0): 18108000000,
            ("EarningsPerShareBasic", 1): "10.00",
            ("NetIncomeLoss", 1): 14000000000,
            ("EarningsPerShareBasic", -1): "8.00",
            ("NetIncomeLoss", -1): 12000000000,
        },
        None,
    ),
    # 1664: the later 10-K's balance sheet count contradicts its own equity statement
    "shares_equity_1664": (
        ("shares_outstanding", "I"),
        {("CommonStockSharesOutstanding", 0): "shown"},
        {("CommonStockSharesOutstanding", 0): 1442000000},
        1422000000,
    ),
    # 1754: the later 10-K prints one non-round figure under two years
    "duplicated_flow_1754": (
        ("net_income", "FY"),
        {("NetIncomeLoss", 0): "shown"},
        {("NetIncomeLoss", 0): 14123456789, ("NetIncomeLoss", 1): 14123456789},
        None,
    ),
}


@pytest.mark.parametrize("name", HELD)
def test_the_view_never_takes_a_print_the_selector_held(db139, name):
    db = db139
    (data_point, grain), base_values, later_values, equity = HELD[name]
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = next(
        x
        for x in cert.cells
        if x.data_point == data_point
        and x.grain == grain
        and x.display == "SHOWN_VALUE"
    )
    dl.load(db, cert, apply=True)
    for num in ("0152", "0156"):
        db.execute(_sql(num))
    tag, end, base = cell.restate_keys[0][0], cell.period_end, cell.accession
    later = "0000000000-28-000001"
    qtrs = 0 if grain == "I" else 4
    stmt = "BS" if grain == "I" else "IS"
    db.execute(
        "update fsn.filing set period = %s, filed = '2016-02-01', fye = '1231' where accession = %s",
        (end, base),
    )
    _later(db, cert, later, "2017-02-01", _y(cell, 1), fye="1231")
    db.execute(
        "update fsn.filing set filed = '2017-02-01' where accession = %s", (later,)
    )
    for acc, values in ((base, base_values), (later, later_values)):
        _val(
            db, cert, tags, acc, "Assets" if grain == "I" else "Revenues", end, qtrs, 1
        )
        for (t, offset), value in values.items():
            value = cell.shown_value if value == "shown" else Decimal(value)
            ddate = _y(cell, offset) if offset else end
            _val(db, cert, tags, acc, t, ddate, qtrs, value)
            db.execute(
                # one line per tag (the key is filing, report, line): the same tag's other years add none
                "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id, plabel, negating) "
                "select id, 2, %s, %s, false, %s, 'Line', false from fsn.filing where accession = %s "
                "on conflict do nothing",
                (tags[t], stmt, tags[t], acc),
            )
    if equity is not None:
        dim = db.execute(
            "insert into fsn.dim (dimh, segments, segt) values ('0x1', 'EquityComponents=CommonStock;', false) returning id"
        ).fetchone()[0]
        tag_id = db.execute(
            "insert into fsn.tag (tag, version) values ('SharesOutstanding', 'v') returning id"
        ).fetchone()[0]
        db.execute(
            "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value, iprx) "
            "select id, company_id, %s, %s, 0, 'shares', %s, %s, 0 from fsn.filing where accession = %s",
            (tag_id, end, dim, equity, later),
        )
    db.commit()
    # without the selector's row the view reads the later print: the certificate would be stale
    assert _st(db, cell) == "stale_restated"

    face = au.load_face_indexes(db, [cert.company_id])[cert.company_id]
    start = None if grain == "I" else date(end.year, 1, 1)
    ptype = "instant" if grain == "I" else "duration"
    assert face.statement_filing(stmt, start, end, ptype, [tag]) == base
    rows = [SimpleNamespace(decision="concept", tag=tag, canonical_concept_id=1)]
    periods = {1: (start or end, end, ptype)}
    info = {1: (data_point, stmt)}
    out = ctm.write_held_prints(db, cert.company_id, rows, face, periods, info)
    db.commit()
    assert out == {"held": 1, "added": 1, "cleared": 0}
    assert db.execute(
        "select accession, rule_id from analytics.cell_evidence where superseded_by is null"
    ).fetchall() == [(later, au.HOLD_RULE_ID)]
    assert _st(db, cell) == "valid"
    # a second run writes nothing; a print that ties again is cleared, and the view reads it again
    assert ctm.write_held_prints(db, cert.company_id, rows, face, periods, info)[
        "added"
    ] == 0  # fmt: skip
    face.values.pop((base, tag))
    out = ctm.write_held_prints(db, cert.company_id, rows, face, periods, info)
    db.commit()
    assert out["cleared"] == 1
    assert _st(db, cell) == "stale_restated"


@pytest.mark.parametrize(
    "member, is_the_line", [("Nonrelated", True), ("Related", False)]
)
def test_a_face_line_tagged_non_related_party_is_that_lines_print_5909(
    db139, member, is_the_line
):
    """Good Gaming: the FY2023 10-K's accounts payable carries only NonrelatedParty; it is the latest print of the line,
    for the selector, the certification and the 0156 view alike. A related-party figure alone is another line."""
    db = db139
    cert = dl.parse(GILD, ROOT)
    tags = _seed(db, cert)
    cell = next(
        x
        for x in cert.cells
        if x.grain == "I"
        and x.display == "SHOWN_VALUE"
        and len(x.restate_keys) == 1
        and not x.restate_keys[0][1]
        and x.restate_keys[0][0] not in ("Assets", "LiabilitiesAndStockholdersEquity")
    )
    dl.load(db, cert, apply=True)
    for num in ("0152", "0156"):
        db.execute(_sql(num))
    tag, end, base = cell.restate_keys[0][0], cell.period_end, cell.accession
    later, value = "0000000000-27-000080", cell.shown_value + 10**10
    db.execute(
        "update fsn.filing set period = %s, filed = '2026-02-01' where accession = %s",
        (end, base),
    )
    _val(db, cert, tags, base, tag, end, 0, cell.shown_value)
    _later(db, cert, later, "2027-02-01", _y(cell, 1), fye=end.strftime("%m%d"))
    db.execute(
        "update fsn.filing set filed = '2027-02-01' where accession = %s", (later,)
    )
    _val(db, cert, tags, later, "Assets", end, 0, 1)
    dim = db.execute(
        "insert into fsn.dim (dimh, segments, segt) values ('0x9', %s, false) returning id",
        (f"RelatedPartyTransactionsByRelatedParty={member}Party;",),
    ).fetchone()[0]
    db.execute(
        "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value, iprx, coreg) "
        "select id, company_id, %s, %s, 0, 'USD', %s, %s, 0, '' from fsn.filing where accession = %s",
        (tags[tag], end, dim, value, later),
    )
    for acc in (base, later):
        db.execute(
            "insert into fsn.line (filing_id, report, line, stmt, inpth, tag_id, plabel, negating) "
            "select id, 2, 1, 'BS', false, %s, 'Line', false from fsn.filing where accession = %s",
            (tags[tag], acc),
        )
    db.commit()
    face = au.load_face_indexes(db, [cert.company_id])[cert.company_id]
    pick = face.statement_filing("BS", None, end, "instant", [tag])
    assert pick == (later if is_the_line else base)
    assert _st(db, cell) == ("stale_restated" if is_the_line else "valid")
    judged = (
        cell.data_point,
        "2025",
        end.isoformat(),
        0,
        base,
        [(tag, "", 1)],
        cell.shown_value,
    )
    assert [
        d.later_acc
        for d in dc.restate_decisions([judged], dc.SqlFactSource(db))
        if d.severity == "FAIL"
    ] == ([later] if is_the_line else [])
