"""Narrow hold (company_rules.csv cell.hold, sign_vintage_mismatch): a component sum whose signs came from one filing
and whose value came from a later one that tags a part with the opposite sign is not served."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.common import company_rules
from scrooner_pipeline.mapper import company_tag_map, structural_direct
from scrooner_pipeline.mapper.resolve import resolve

DP = "other_income_expense_net"
PARENT = "NonoperatingIncomeExpense"
FIX = json.loads(
    (
        Path(__file__).parents[1] / "fixtures/sign_vintage/man_other_income.json"
    ).read_text()
)


MORE = json.loads(
    (
        Path(__file__).parents[1] / "fixtures/sign_vintage/other_income_more.json"
    ).read_text()
)["cases"]


@pytest.mark.parametrize("case", MORE, ids=lambda c: c["name"])
def test_more_fixtures_and_hold_rows_agree(case):
    served = sum(sign * Decimal(v) for sign, v in case["served_parts"].values())
    assert served == Decimal(case["wrong_served"])
    assert sum(map(Decimal, case["correct_lines"].values())) == Decimal(case["correct"])
    if tie := case.get("tie"):
        assert Decimal(tie["pretax"]) - Decimal(tie["operating_loss"]) - Decimal(
            tie["interest"]
        ) == Decimal(case["correct"])
    row = company_rules.rows("cell.hold")[case["cik"]]
    assert row["reason"] == case["reason"]
    assert all(a in row["evidence"] for a in case["accessions"])
    assert [
        (n, g, e.isoformat(), v)
        for n, g, e, v in company_rules.parse_cell_holds(row["value"])
    ] == [(DP, "FY", f"{case['year']}-12-31", Decimal(case["correct"]))]


@pytest.mark.parametrize("value", ["60000000", "18698777"])
def test_the_gbtg_hold_row_holds_both_wrong_values_and_releases_the_filing_checked_one(
    value,
):
    """X264: 60M is served today, 18.7M (the shell filing's claim) once X259 refuses the re-read; neither is shown.
    Mutation: drop the GBTG cell.hold row -> both are kept."""
    row = company_rules.rows("cell.hold")["0001820872"]
    periods = {1: (date(2021, 1, 1), date(2021, 12, 31), "duration")}
    info = {7: (DP, "income_statement")}

    def held(v: str) -> list[str]:
        cells = [{"canonical_concept_id": 7, "period_id": 1, "value": Decimal(v)}]
        stats = {"held": [], "blanks": []}
        company_tag_map.apply_cell_holds(cells, stats, row, periods, info)
        assert len(cells) == 1 - len(stats["held"])
        return [b["reason_code"] for b in stats["blanks"]]

    assert held(value) == ["shell_filing_source"]
    assert held("-41000000") == []


def _sum(year: str, pick: int) -> Decimal:
    """The map's signed sum of the parts, each read from its original (0) or later (1) filing."""
    return sum(
        FIX["component_signs"][tag] * Decimal(list(by.values())[pick])
        for tag, by in FIX["facts"][year].items()
    )


def test_fixture_and_hold_row_agree_with_the_filing_note():
    note = {k: Decimal(v) for k, v in FIX["note_11_fy2023_millions"].items()}
    total = note.pop("total")
    assert sum(note.values()) == total
    other = -(note["foreign_exchange_loss"] + note["miscellaneous_income"])
    assert other * 10**6 == Decimal(FIX["correct"]["2023"])
    for year in ("2022", "2023"):
        assert _sum(year, 0) == Decimal(FIX["correct"][year])
        assert _sum(year, 1) == Decimal(FIX["wrong_served"][year])
    row = company_rules.rows("cell.hold")[FIX["cik"]]
    assert row["reason"] == "sign_vintage_mismatch"
    for accession in (FIX["original_10k"], FIX["later_10k"]):
        assert accession in row["evidence"]
    assert {
        (n, g, e.year, v) for n, g, e, v in company_rules.parse_cell_holds(row["value"])
    } == {(DP, "FY", int(y), Decimal(v)) for y, v in FIX["correct"].items()}


@pytest.mark.parametrize(
    "value", ["a|FY|2023-12-31", "a|YTD|2023-12-31|1", "a|FY|2023-12-31|x"]
)
def test_a_malformed_hold_row_stops_the_load(tmp_path, value):
    path = tmp_path / "company_rules.csv"
    path.write_text(
        f"rule,cik,value,reason,evidence\ncell.hold,0000000001,{value},some_code,e\n"
    )
    with pytest.raises(ValueError):
        company_rules.load(path)


def _one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def _tag(conn, tag):
    got = conn.execute(
        "select id from fsn.tag where tag = %s and version = '2018'", (tag,)
    ).fetchone()
    return (
        got[0]
        if got
        else _one(
            conn,
            "insert into fsn.tag (tag, version) values (%s,'2018') returning id",
            tag,
        )
    )


def _company(
    conn,
    cik,
    concept,
    raw,
    unit,
    tags,
    pick,
    facts=FIX["facts"],
    signs=FIX["component_signs"],
):
    co = _one(
        conn,
        "insert into core.company (cik, company_name) values (%s,%s) returning id",
        cik,
        cik,
    )
    filing = _one(
        conn,
        "insert into core.filing (company_id, accession_number, form, filing_date) values (%s,%s,'10-K','2026-02-20') returning id",
        co,
        f"{cik}-later",
    )
    periods = {}
    for year, parts in facts.items():
        periods[year] = _one(
            conn,
            "insert into core.period (company_id, start_date, end_date, period_type) values (%s,%s,%s,'duration') returning id",
            co,
            f"{year}-01-01",
            f"{year}-12-31",
        )
        for tag, by in parts.items():
            conn.execute(
                "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, raw_object_id) values (%s,%s,%s,%s,%s,%s,true,%s)",
                (
                    co,
                    tags[tag],
                    unit,
                    periods[year],
                    filing,
                    Decimal(list(by.values())[pick]),
                    raw,
                ),
            )
    # the calc arcs that make the parts one sum (mapper/_check_components)
    calc = _one(
        conn,
        "insert into fsn.filing (accession, cik, form, fsn_set) values (%s,%s,'10-K','tm.r@1') returning id",
        f"{cik}-later",
        cik,
    )
    parent = _tag(conn, PARENT)
    for arc, tag in enumerate(signs, 1):
        conn.execute(
            "insert into fsn.calc_arc (filing_id, grp, arc, parent_tag_id, child_tag_id, weight) values (%s,1,%s,%s,%s,1)",
            (calc, arc, parent, _tag(conn, tag)),
        )
    for tag, sign in signs.items():
        conn.execute(
            "insert into analytics.company_tag_map (company_id, taxonomy, tag, stmt, decision, parent_concept_id, sign, evidence_cal_parent, era_from, decided_by, rule_id) values (%s,'us-gaap',%s,'UN','component',%s,%s,%s,'2015-01-01','t','tm.r@1')",
            (co, tag, concept, sign, PARENT),
        )
    return co, periods


@pytest.mark.integration
def test_resolve_holds_only_the_listed_cells_and_releases_the_checked_value(
    isolated_database_url, monkeypatch
):
    """Mutation: drop both apply_cell_holds calls -> the wrong sums are served for the held company."""
    monkeypatch.setenv("SCROONER_RULES_ENABLED", "company_tag_map.select@1")
    monkeypatch.setenv(
        structural_direct.ENV_OFF, "off"
    )  # the mapper's own component path, no resolver files
    with psycopg.connect(isolated_database_url) as conn:
        got = conn.execute(
            "select id from analytics.canonical_concept where name = %s", (DP,)
        ).fetchone()
        concept = (
            got[0]
            if got
            else _one(
                conn,
                "insert into analytics.canonical_concept (name, statement, combination_mode) values (%s,'income_statement','first_match') returning id",
                DP,
            )
        )
        raw = _one(
            conn,
            "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) values ('0000000000','u','s','p',200) returning id",
        )
        unit = _one(
            conn, "insert into core.unit (unit_name) values ('USD') returning id"
        )
        tags = {
            t: _one(
                conn,
                "insert into core.concept (taxonomy, tag) values ('us-gaap', %s) returning id",
                t,
            )
            for t in FIX["component_signs"]
        }
        held, held_p = _company(conn, FIX["cik"], concept, raw, unit, tags, 1)
        other, other_p = _company(
            conn, "0000000102", concept, raw, unit, tags, 1
        )  # no hold row
        conn.commit()

        def served(co, periods):
            rows = dict(
                conn.execute(
                    "select period_id, value from analytics.canonical_fact where company_id = %s and canonical_concept_id = %s",
                    (co, concept),
                ).fetchall()
            )
            return {y: rows.get(p) for y, p in periods.items()}

        assert resolve(conn, {FIX["cik"], "0000000102"})["errored"] == 0
        assert served(other, other_p) == {
            y: Decimal(v) for y, v in FIX["wrong_served"].items()
        }
        assert served(held, held_p) == {"2022": None, "2023": None}
        blanks = conn.execute(
            "select period_end::text, state, defect_class, reason_code from analytics.cell_blank_reason where company_id = %s and data_point_name = %s and period_grain = 'FY' order by 1",
            (held, DP),
        ).fetchall()
        assert blanks == [
            (f"{y}-12-31", "defect", "guard_hidden", "sign_vintage_mismatch")
            for y in ("2022", "2023")
        ]

        # the parts read with their own filing's signs give the checked values: the hold releases itself
        for year, parts in FIX["facts"].items():
            for tag, by in parts.items():
                conn.execute(
                    "update core.fact set value = %s where company_id = %s and concept_id = %s and period_id = %s",
                    (Decimal(list(by.values())[0]), held, tags[tag], held_p[year]),
                )
        conn.commit()
        assert resolve(conn, {FIX["cik"]})["errored"] == 0
        assert served(held, held_p) == {
            y: Decimal(v) for y, v in FIX["correct"].items()
        }


@pytest.mark.integration
def test_resolve_holds_the_other_filing_checked_cells(
    isolated_database_url, monkeypatch
):
    """DAVE, SNYR (sign vintage), INSG (tag reuse) and GBTG (shell filing): the wrong sum is served without a hold row, never with one.
    Mutation: drop a case's cell.hold row or both apply_cell_holds calls -> the wrong value is served."""
    monkeypatch.setenv("SCROONER_RULES_ENABLED", "company_tag_map.select@1")
    monkeypatch.setenv(structural_direct.ENV_OFF, "off")
    with psycopg.connect(isolated_database_url) as conn:
        got = conn.execute(
            "select id from analytics.canonical_concept where name = %s", (DP,)
        ).fetchone()
        concept = (
            got[0]
            if got
            else _one(
                conn,
                "insert into analytics.canonical_concept (name, statement, combination_mode) values (%s,'income_statement','first_match') returning id",
                DP,
            )
        )
        raw = _one(
            conn,
            "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) values ('0000000000','u','s','p',200) returning id",
        )
        unit = _one(
            conn, "insert into core.unit (unit_name) values ('USD') returning id"
        )
        names = sorted({t for c in MORE for t in c["served_parts"]})
        tags = {
            t: _one(
                conn,
                "insert into core.concept (taxonomy, tag) values ('us-gaap', %s) returning id",
                t,
            )
            for t in names
        }
        seeded = []
        for i, case in enumerate(MORE):
            facts = {
                case["year"]: {
                    t: {"served": v} for t, (_s, v) in case["served_parts"].items()
                }
            }
            signs = {t: s for t, (s, _v) in case["served_parts"].items()}
            control_cik = f"000000020{i}"
            held = _company(
                conn, case["cik"], concept, raw, unit, tags, 0, facts, signs
            )
            control = _company(
                conn, control_cik, concept, raw, unit, tags, 0, facts, signs
            )
            seeded.append((case, control_cik, held, control))
        conn.commit()
        ciks = {c["cik"] for c, *_ in seeded} | {k for _c, k, *_ in seeded}
        assert resolve(conn, ciks)["errored"] == 0
        sql = "select value from analytics.canonical_fact where company_id = %s and canonical_concept_id = %s"
        for case, _k, (held, _hp), (control, _cp) in seeded:
            assert conn.execute(sql, (control, concept)).fetchall() == [
                (Decimal(case["wrong_served"]),)
            ], case["name"]
            assert conn.execute(sql, (held, concept)).fetchall() == [], case["name"]
            reasons = conn.execute(
                "select reason_code from analytics.cell_blank_reason where company_id = %s and data_point_name = %s and period_grain = 'FY'",
                (held, DP),
            ).fetchall()
            assert reasons == [(case["reason"],)], case["name"]
