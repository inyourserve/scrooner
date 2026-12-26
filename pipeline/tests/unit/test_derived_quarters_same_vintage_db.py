"""load_ytd_copies on a migrated scratch database (CI: Postgres 16): MKTX-shaped FY2016 CFO copies.

Mutation checks: drop the co-registrant exclusion -> the co-registrant copy is read; drop `not f.is_derived` -> the
derived row becomes a copy; drop `f.is_authoritative` from the read -> the non-authoritative original FY and 9M are
read; drop the served input's authority check -> the served non-authoritative FY becomes a copy (ruling 2026-12-26 (a):
a non-authoritative core.fact is never read). Option (2): drop `v.dim_id = 0` from cell_rules.AUTHORITY_FSN_SQL -> the
segment print makes the 10-K's own print ambiguous; drop the own-period filter -> the 10-K/A's print becomes an own
print.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import psycopg
import pytest

from scrooner_pipeline.mapper.company_tag_map import MapRow
from scrooner_pipeline.mapper.derived_quarters import load_ytd_copies, pick_pair


def _one(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


@pytest.mark.integration
def test_load_ytd_copies_reads_every_periodic_print_of_the_inputs(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        cfo = _one(conn, "insert into analytics.canonical_concept (name, statement, combination_mode) values ('tq_cfo','cash_flow','first_match') returning id")
        raw = _one(conn, "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) values ('0001278021','u','s','p',200) returning id")
        unit = _one(conn, "insert into core.unit (unit_name) values ('USD') returning id")
        tot = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap','NetCashProvidedByUsedInOperatingActivities') returning id")
        cont = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap','NetCashProvidedByUsedInOperatingActivitiesContinuingOperations') returning id")
        co = _one(conn, "insert into core.company (cik, company_name) values ('0001278021','MKTX') returning id")
        per = {
            k: _one(conn, "insert into core.period (company_id, start_date, end_date, period_type) values (%s,'2016-01-01',%s,'duration') returning id", co, end)
            for k, end in (("m9", "2016-09-30"), ("fy", "2016-12-31"))
        }
        fil = {
            k: _one(conn, "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report) values (%s,%s,%s,%s,%s) returning id", co, acc, form, filed, por)
            for k, acc, form, filed, por in (
                ("m9_16", "0001564590-16-026433", "10-Q", "2016-10-28", "2016-09-30"),
                ("k_16", "0001564590-17-001915", "10-K", "2017-02-21", "2016-12-31"),
                ("m9_17", "0001564590-17-020294", "10-Q", "2017-10-27", "2017-09-30"),
                ("ka_17", "0001564590-18-002919", "10-K/A", "2018-02-23", "2017-12-31"),
                ("coreg", "0009999999-17-000001", "10-K", "2017-03-01", "2016-12-31"),
                ("eightk", "0001564590-17-000002", "8-K", "2017-01-30", "2016-12-31"),
            )
        }
        conn.execute("insert into core.filing_registrant (accession_number, registrant_cik, company_id, role, filer_count) values ('0009999999-17-000001','0001278021',%s,'co_registrant',2)", (co,))

        def fact(concept, p, f, v, auth=True, derived=False):
            return _one(conn, "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, is_derived, raw_object_id) values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id",
                        co, concept, unit, per[p], fil[f], Decimal(v), auth, derived, raw)

        m9_orig = fact(tot, "m9", "m9_16", 23974000, auth=False)
        m9_restated = fact(cont, "m9", "m9_17", 33140000)
        fy_orig = fact(cont, "fy", "k_16", 80289000, auth=False)
        fy_restated = fact(cont, "fy", "ka_17", 89747000)
        fact(cont, "fy", "coreg", 11111000)  # a co-registrant's filing: never a copy
        fact(cont, "fy", "eightk", 80300000)  # an 8-K: never a pair member, only a recast witness
        conn.execute("update core.fact set is_derived = true where id = %s", (fact(tot, "fy", "m9_17", 1),))  # derived: never
        conn.commit()

        rows = [
            MapRow("us-gaap", "NetCashProvidedByUsedInOperatingActivities", "CF", "concept", cfo, None, 1, date(2015, 1, 1), date(2015, 12, 31)),
            MapRow("us-gaap", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations", "CF", "concept", cfo, None, 1, date(2016, 1, 1), date(2017, 12, 31)),
        ]
        # the served inputs as the mapper selected them: the original FY (non-authoritative) and the restated 9M
        cells = [
            {"canonical_concept_id": cfo, "period_id": per["fy"], "value": Decimal(80289000), "source_fact_ids": [fy_orig], "source_value_ids": []},
            {"canonical_concept_id": cfo, "period_id": per["m9"], "value": Decimal(33140000), "source_fact_ids": [m9_restated], "source_value_ids": []},
        ]
        periods = {per["m9"]: (date(2016, 1, 1), date(2016, 9, 30), "duration"), per["fy"]: (date(2016, 1, 1), date(2016, 12, 31), "duration")}
        copies = load_ytd_copies(conn, co, rows, cells, {cfo: ("tq_cfo", "cash_flow")}, periods)

        fy = sorted((c.accession, c.value) for c in copies[(cfo, per["fy"])] if c.periodic)
        assert [c.accession for c in copies[(cfo, per["fy"])] if not c.periodic] == ["0001564590-17-000002"]  # witness
        assert {f.accession for f in copies.filings} >= {"0001564590-17-001915", "0001564590-18-002919"}
        assert fy == [("0001564590-18-002919", Decimal(89747000))]  # never the non-authoritative 80,289
        assert [(c.accession, c.value) for c in copies[(cfo, per["m9"])]] == [("0001564590-17-020294", Decimal(33140000))]
        assert m9_orig and all(m9_orig not in c.fact_ids for c in copies[(cfo, per["m9"])])
        pick = pick_pair(copies[(cfo, per["fy"])], copies[(cfo, per["m9"])], date(2016, 12, 31), date(2016, 9, 30), copies.filings, Decimal(80289000), Decimal(33140000))
        assert pick.pair is None and pick.reason == "no_authoritative_input"  # no authoritative 80,289 anywhere

        # the restated FY served: the FY2017 cycle's pair (10-K/A comparative, Q3 2017 10-Q comparative)
        cells[0] = {"canonical_concept_id": cfo, "period_id": per["fy"], "value": Decimal(89747000), "source_fact_ids": [fy_restated], "source_value_ids": []}
        copies = load_ytd_copies(conn, co, rows, cells, {cfo: ("tq_cfo", "cash_flow")}, periods)
        pick = pick_pair(copies[(cfo, per["fy"])], copies[(cfo, per["m9"])], date(2016, 12, 31), date(2016, 9, 30), copies.filings, Decimal(89747000), Decimal(33140000))
        assert (pick.big.fact_ids, pick.small.fact_ids, pick.basis) == ((fy_restated,), (m9_restated,), "next_year_comparative_pair")
        assert pick.big.value - pick.small.value == Decimal(56607000)


@pytest.mark.integration
def test_a_custom_line_reads_every_filings_fsn_print(isolated_database_url):
    """A served input read from a custom tag (fsn_xbrl): every periodic filing's undimensioned print of that tag for
    the period (fsn.value), signed as served; a dimensioned or co-registrant row never. Mutation: drop `v.dim_id = 0`
    -> the dimensioned 999 row makes the Q3 2016 10-Q's copy ambiguous and the original pair cannot form."""
    with psycopg.connect(isolated_database_url) as conn:
        cid = _one(conn, "insert into analytics.canonical_concept (name, statement, combination_mode) values ('tq_amort','cash_flow','first_match') returning id")
        co = _one(conn, "insert into core.company (cik, company_name) values ('0000000777','X') returning id")
        per = {
            k: _one(conn, "insert into core.period (company_id, start_date, end_date, period_type) values (%s,'2016-01-01',%s,'duration') returning id", co, end)
            for k, end in (("m9", "2016-09-30"), ("fy", "2016-12-31"))
        }
        tag = _one(conn, "insert into fsn.tag (tag, version, custom) values ('AmortizationOfThings','x-2016',true) returning id")
        fil = {
            k: _one(conn, "insert into fsn.filing (accession, company_id, cik, form, period, filed, fsn_set) values (%s,%s,'0000000777',%s,%s,%s,'t') returning id", acc, co, form, por, filed)
            for k, acc, form, por, filed in (
                ("q3_16", "x-16-q3", "10-Q", "2016-09-30", "2016-10-28"),
                ("k_16", "x-17-k", "10-K", "2016-12-31", "2017-02-21"),
                ("q3_17", "x-17-q3", "10-Q", "2017-09-30", "2017-10-27"),
            )
        }

        def val(f, ddate, qtrs, v, dim=0):
            return _one(conn, "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s,%s,%s,%s,%s,'USD',%s,%s) returning id", fil[f], co, tag, ddate, qtrs, dim, Decimal(v))

        m9_orig = val("q3_16", "2016-09-30", 3, 30)
        m9_rest = val("q3_17", "2016-09-30", 3, 33)
        fy_orig = val("k_16", "2016-12-31", 4, 40)
        seg = _one(conn, "insert into fsn.dim (dimh, segments, segt) values ('0xq4v', 'Segment=A;', false) returning id")
        val("q3_16", "2016-09-30", 3, 999, dim=seg)  # a segment member: never a copy
        conn.commit()
        cells = [
            {"canonical_concept_id": cid, "period_id": per["fy"], "value": Decimal(-40), "source_fact_ids": [], "source_value_ids": [fy_orig]},
            {"canonical_concept_id": cid, "period_id": per["m9"], "value": Decimal(-33), "source_fact_ids": [], "source_value_ids": [m9_rest]},
        ]
        periods = {per["m9"]: (date(2016, 1, 1), date(2016, 9, 30), "duration"), per["fy"]: (date(2016, 1, 1), date(2016, 12, 31), "duration")}
        copies = load_ytd_copies(conn, co, [], cells, {cid: ("tq_amort", "cash_flow")}, periods)
        assert sorted((c.accession, c.value) for c in copies[(cid, per["m9"])]) == [("x-16-q3", Decimal(-30)), ("x-17-q3", Decimal(-33))]
        p = pick_pair(copies[(cid, per["fy"])], copies[(cid, per["m9"])], date(2016, 12, 31), date(2016, 9, 30))
        assert (p.big.value_ids, p.small.value_ids, p.basis) == ((fy_orig,), (m9_orig,), "original_pair")
        assert p.big.value - p.small.value == Decimal(-10)


@pytest.mark.integration
def test_the_original_filings_own_print_is_read_for_the_original_pair(isolated_database_url):
    """Option (2): the MKTX FY2016 10-K's and Q3 2016 10-Q's core.fact rows are not authoritative and are never read;
    their own XBRL prints (fsn.value: same accession, same end and duration, undimensioned, USD) are read through the
    authority gate's route and pair as the original basis: 80,289K - 23,974K = 56,315K. A dimensioned print, a print
    in another filing (the 10-K/A) and a print in another unit are refused."""
    with psycopg.connect(isolated_database_url) as conn:
        cfo = _one(conn, "insert into analytics.canonical_concept (name, statement, combination_mode) values ('tq_cfo','cash_flow','first_match') returning id")
        raw = _one(conn, "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) values ('0001278021','u','s','p',200) returning id")
        unit = _one(conn, "insert into core.unit (unit_name) values ('usd') returning id")  # as stored: lower case
        tot_t = "NetCashProvidedByUsedInOperatingActivities"
        cont_t = "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"
        tot = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap',%s) returning id", tot_t)
        cont = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap',%s) returning id", cont_t)
        co = _one(conn, "insert into core.company (cik, company_name) values ('0001278021','MKTX') returning id")
        per = {
            k: _one(conn, "insert into core.period (company_id, start_date, end_date, period_type) values (%s,'2016-01-01',%s,'duration') returning id", co, end)
            for k, end in (("m9", "2016-09-30"), ("fy", "2016-12-31"))
        }
        accs = (
            ("m9_16", "0001564590-16-026433", "10-Q", "2016-10-28", "2016-09-30"),
            ("k_16", "0001564590-17-001915", "10-K", "2017-02-21", "2016-12-31"),
            ("m9_17", "0001564590-17-020294", "10-Q", "2017-10-27", "2017-09-30"),
            ("ka_17", "0001564590-18-002919", "10-K/A", "2018-02-23", "2017-12-31"),
        )
        fil = {
            k: _one(conn, "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report) values (%s,%s,%s,%s,%s) returning id", co, acc, form, filed, por)
            for k, acc, form, filed, por in accs
        }
        ffil = {
            k: _one(conn, "insert into fsn.filing (accession, company_id, cik, form, period, filed, fsn_set) values (%s,%s,'0001278021',%s,%s,%s,'t') returning id", acc, co, form, por, filed)
            for k, acc, form, filed, por in accs
        }
        ftag = {t: _one(conn, "insert into fsn.tag (tag, version, custom) values (%s,'us-gaap/2016',false) returning id", t) for t in (tot_t, cont_t)}
        seg = _one(conn, "insert into fsn.dim (dimh, segments, segt) values ('0xq4o2', 'Segment=A;', false) returning id")

        def fact(concept, p, f, v, auth=True):
            return _one(conn, "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, is_derived, raw_object_id) values (%s,%s,%s,%s,%s,%s,%s,false,%s) returning id",
                        co, concept, unit, per[p], fil[f], Decimal(v), auth, raw)

        def val(f, tag, ddate, qtrs, v, dim=0, uom="USD"):
            return _one(conn, "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s,%s,%s,%s,%s,%s,%s,%s) returning id", ffil[f], co, ftag[tag], ddate, qtrs, uom, dim, Decimal(v))

        m9_orig = fact(tot, "m9", "m9_16", 23974000, auth=False)
        m9_restated = fact(cont, "m9", "m9_17", 33140000)
        fy_orig = fact(cont, "fy", "k_16", 80289000, auth=False)
        fy_restated = fact(cont, "fy", "ka_17", 89747000)
        m9_own = val("m9_16", tot_t, "2016-09-30", 3, 23974000)
        fy_own = val("k_16", cont_t, "2016-12-31", 4, 80289000)
        val("k_16", cont_t, "2016-12-31", 4, 999, dim=seg)  # a segment member's print: never read
        val("k_16", cont_t, "2016-12-31", 4, 80289, uom="shares")  # another unit: never a copy
        val("ka_17", cont_t, "2016-12-31", 4, 80289000)  # another filing's print of the original: never an own print
        conn.commit()

        rows = [
            MapRow("us-gaap", tot_t, "CF", "concept", cfo, None, 1, date(2015, 1, 1), date(2015, 12, 31)),
            MapRow("us-gaap", cont_t, "CF", "concept", cfo, None, 1, date(2016, 1, 1), date(2017, 12, 31)),
        ]
        periods = {per["m9"]: (date(2016, 1, 1), date(2016, 9, 30), "duration"), per["fy"]: (date(2016, 1, 1), date(2016, 12, 31), "duration")}
        for served_fy in ((80289000, fy_orig), (89747000, fy_restated)):
            cells = [
                {"canonical_concept_id": cfo, "period_id": per["fy"], "value": Decimal(served_fy[0]), "source_fact_ids": [served_fy[1]], "source_value_ids": []},
                {"canonical_concept_id": cfo, "period_id": per["m9"], "value": Decimal(33140000), "source_fact_ids": [m9_restated], "source_value_ids": []},
            ]
            copies = load_ytd_copies(conn, co, rows, cells, {cfo: ("tq_cfo", "cash_flow")}, periods)
            fy = sorted((c.accession, c.value, c.own_print, c.fact_ids, c.value_ids) for c in copies[(cfo, per["fy"])])
            assert fy == [
                ("0001564590-17-001915", Decimal(80289000), True, (), (fy_own,)),
                ("0001564590-18-002919", Decimal(89747000), False, (fy_restated,), ()),
            ]
            m9 = sorted((c.accession, c.value, c.own_print, c.fact_ids, c.value_ids) for c in copies[(cfo, per["m9"])])
            assert m9 == [
                ("0001564590-16-026433", Decimal(23974000), True, (), (m9_own,)),
                ("0001564590-17-020294", Decimal(33140000), False, (m9_restated,), ()),
            ]
            ids = {i for cs in copies.values() for c in cs for i in c.fact_ids}
            assert fy_orig not in ids and m9_orig not in ids  # the non-authoritative rows are never read
            pick = pick_pair(copies[(cfo, per["fy"])], copies[(cfo, per["m9"])], date(2016, 12, 31), date(2016, 9, 30), copies.filings)
            assert (pick.basis, pick.big.value_ids, pick.small.value_ids) == ("original_pair", (fy_own,), (m9_own,))
            assert pick.big.value - pick.small.value == Decimal(56315000)
            assert (pick.restated_in, pick.restated_input) == ("0001564590-18-002919", "minuend")


@pytest.mark.integration
def test_an_input_with_no_authoritative_copy_pairs_through_its_own_print(isolated_database_url):
    """Company 2003 shape (DATA-INFERRED, dev DB 2026-12-26): FY2024 ShareBasedCompensation 38,459K in its own 10-K and
    38.5M (rounded) in the next 10-K, both core.fact rows non-authoritative (a rounding conflict). The FY's own 10-K
    print (USD) pairs with the authoritative 9M; the rounded later copy is not authoritative, so it is no restatement
    witness: no badge. The unit is the reporting currency (USD anchors). Mutation: drop the currency fallback
(own_print_units) -> no own print, the quarter has no pair."""
    with psycopg.connect(isolated_database_url) as conn:
        cid = _one(conn, "insert into analytics.canonical_concept (name, statement, combination_mode) values ('sbc','cash_flow','first_match') returning id")
        raw = _one(conn, "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) values ('0001477294','u','s','p',200) returning id")
        unit = _one(conn, "insert into core.unit (unit_name) values ('usd') returning id")
        tag = "ShareBasedCompensation"
        concept = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap',%s) returning id", tag)
        co = _one(conn, "insert into core.company (cik, company_name) values ('0001477294','X') returning id")
        per = {
            k: _one(conn, "insert into core.period (company_id, start_date, end_date, period_type) values (%s,'2024-01-01',%s,'duration') returning id", co, end)
            for k, end in (("m9", "2024-09-30"), ("fy", "2024-12-31"))
        }
        accs = (
            ("q3", "0001477294-24-000090", "10-Q", "2024-11-05", "2024-09-30"),
            ("k24", "0001477294-25-000022", "10-K", "2025-02-27", "2024-12-31"),
            ("k25", "0001477294-26-000007", "10-K", "2026-02-26", "2025-12-31"),
        )
        fil = {k: _one(conn, "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report) values (%s,%s,%s,%s,%s) returning id", co, a, f, d, p) for k, a, f, d, p in accs}
        ffil = {k: _one(conn, "insert into fsn.filing (accession, company_id, cik, form, period, filed, fsn_set) values (%s,%s,'0001477294',%s,%s,%s,'t') returning id", a, co, f, p, d) for k, a, f, d, p in accs}
        ftag = _one(conn, "insert into fsn.tag (tag, version, custom) values (%s,'us-gaap/2024',false) returning id", tag)

        def fact(p, f, v, auth):
            return _one(conn, "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, is_derived, raw_object_id) values (%s,%s,%s,%s,%s,%s,%s,false,%s) returning id",
                        co, concept, unit, per[p], fil[f], Decimal(v), auth, raw)

        m9 = fact("m9", "q3", 27393000, True)
        fy_own = fact("fy", "k24", 38459000, False)
        fact("fy", "k25", 38500000, False)
        own = _one(conn, "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s,%s,%s,'2024-12-31',4,'USD',0,38459000) returning id", ffil["k24"], co, ftag)
        # the reporting currency (common/reporting_currency): the latest annual report's anchors are USD
        assets = _one(conn, "insert into fsn.tag (tag, version, custom) values ('Assets','us-gaap/2025',false) returning id")
        conn.execute("insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s,%s,%s,'2025-12-31',0,'USD',0,1)", (ffil["k25"], co, assets))
        conn.commit()
        rows = [MapRow("us-gaap", tag, "CF", "concept", cid, None, 1, date(2015, 1, 1), None)]
        cells = [
            {"canonical_concept_id": cid, "period_id": per["fy"], "value": Decimal(38459000), "source_fact_ids": [fy_own], "source_value_ids": []},
            {"canonical_concept_id": cid, "period_id": per["m9"], "value": Decimal(27393000), "source_fact_ids": [m9], "source_value_ids": []},
        ]
        periods = {per["m9"]: (date(2024, 1, 1), date(2024, 9, 30), "duration"), per["fy"]: (date(2024, 1, 1), date(2024, 12, 31), "duration")}
        copies = load_ytd_copies(conn, co, rows, cells, {cid: ("sbc", "cash_flow")}, periods)
        assert [(c.accession, c.value, c.own_print, c.value_ids) for c in copies[(cid, per["fy"])]] == [
            ("0001477294-25-000022", Decimal(38459000), True, (own,))
        ]
        pick = pick_pair(copies[(cid, per["fy"])], copies[(cid, per["m9"])], date(2024, 12, 31), date(2024, 9, 30), copies.filings)
        assert (pick.basis, pick.big.value - pick.small.value, pick.restated_in) == ("original_pair", Decimal(11066000), None)


def _canopy(conn, anchor_uom, own_uom):
    """Canopy Growth (CIK 0001737927, company 5192) FY2026 ShareBasedCompensation as stored in fsn (dev DB read 2026-12-26,
    DATA-INFERRED): 9M 2,798,000 CAD (10-Q 0001193125-26-040275), FY 4,266,000 CAD (10-K 0001193125-26-270260). Here the
    FY's core.fact row is non-authoritative, so its unit comes from the reporting currency."""
    cid = _one(conn, "insert into analytics.canonical_concept (name, statement, combination_mode) values ('sbc','cash_flow','first_match') returning id")
    raw = _one(conn, "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) values ('0001737927','u','s','p',200) returning id")
    unit = _one(conn, "insert into core.unit (unit_name) values ('cad') returning id")
    tag = "ShareBasedCompensation"
    concept = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap',%s) returning id", tag)
    co = _one(conn, "insert into core.company (cik, company_name) values ('0001737927','Canopy Growth Corp') returning id")
    per = {
        k: _one(conn, "insert into core.period (company_id, start_date, end_date, period_type) values (%s,'2025-04-01',%s,'duration') returning id", co, end)
        for k, end in (("m9", "2025-12-31"), ("fy", "2026-03-31"))
    }
    accs = (
        ("q3", "0001193125-26-040275", "10-Q", "2026-02-06", "2025-12-31"),
        ("k", "0001193125-26-270260", "10-K", "2026-06-15", "2026-03-31"),
    )
    fil = {k: _one(conn, "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report) values (%s,%s,%s,%s,%s) returning id", co, a, f, d, p) for k, a, f, d, p in accs}
    ffil = {k: _one(conn, "insert into fsn.filing (accession, company_id, cik, form, period, filed, fsn_set) values (%s,%s,'0001737927',%s,%s,%s,'t') returning id", a, co, f, p, d) for k, a, f, d, p in accs}
    ftag = _one(conn, "insert into fsn.tag (tag, version, custom) values (%s,'us-gaap/2025',false) returning id", tag)
    m9 = _one(conn, "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, is_derived, raw_object_id) values (%s,%s,%s,%s,%s,2798000,true,false,%s) returning id", co, concept, unit, per["m9"], fil["q3"], raw)
    fy = _one(conn, "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, is_derived, raw_object_id) values (%s,%s,%s,%s,%s,4266000,false,false,%s) returning id", co, concept, unit, per["fy"], fil["k"], raw)
    own = _one(conn, "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s,%s,%s,'2026-03-31',4,%s,0,4266000) returning id", ffil["k"], co, ftag, own_uom)
    if anchor_uom:
        assets = _one(conn, "insert into fsn.tag (tag, version, custom) values ('Assets','us-gaap/2025',false) returning id")
        conn.execute("insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s,%s,%s,'2026-03-31',0,%s,0,1118732000)", (ffil["k"], co, assets, anchor_uom))
    conn.commit()
    rows = [MapRow("us-gaap", tag, "CF", "concept", cid, None, 1, date(2015, 1, 1), None)]
    cells = [
        {"canonical_concept_id": cid, "period_id": per["fy"], "value": Decimal(4266000), "source_fact_ids": [fy], "source_value_ids": []},
        {"canonical_concept_id": cid, "period_id": per["m9"], "value": Decimal(2798000), "source_fact_ids": [m9], "source_value_ids": []},
    ]
    periods = {per["m9"]: (date(2025, 4, 1), date(2025, 12, 31), "duration"), per["fy"]: (date(2025, 4, 1), date(2026, 3, 31), "duration")}
    copies = load_ytd_copies(conn, co, rows, cells, {cid: ("sbc", "cash_flow")}, periods)
    pick = pick_pair(copies.get((cid, per["fy"]), []), copies.get((cid, per["m9"]), []), date(2026, 3, 31), date(2025, 12, 31), copies.filings)
    return copies.get((cid, per["fy"]), []), pick, own


@pytest.mark.integration
def test_a_cad_reporter_carries_cad_and_never_takes_a_usd_print(isolated_database_url):
    """Dhairya 2026-12-26 (currency): the own print's unit is the reporting currency, never a USD default. Canopy's
    anchors are CAD: the CAD own print pairs (Q4 1,468,000 CAD); a USD print, or an unknown currency (no anchors), holds
    no_authoritative_input. Mutations: USD default restored -> the CAD print is refused / the USD print pairs."""
    with psycopg.connect(isolated_database_url) as conn:
        fy, pick, own = _canopy(conn, "CAD", "CAD")
        assert [(c.value, c.value_ids, c.own_print) for c in fy] == [(Decimal(4266000), (own,), True)]
        assert (pick.basis, pick.big.value - pick.small.value) == ("original_pair", Decimal(1468000))


@pytest.mark.integration
def test_a_cad_reporter_with_a_usd_print_holds(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        fy, pick, _ = _canopy(conn, "CAD", "USD")
        assert fy == [] and pick.reason == "no_authoritative_input"


@pytest.mark.integration
def test_an_unknown_reporting_currency_holds(isolated_database_url):
    with psycopg.connect(isolated_database_url) as conn:
        fy, pick, _ = _canopy(conn, None, "CAD")
        assert fy == [] and pick.reason == "no_authoritative_input"


@pytest.mark.integration
def test_a_library_sibling_own_print_is_read_only_when_listed(isolated_database_url):
    """Company 1031 shape (DATA-INFERRED, core.fact 2026-12-26): the Q3 2017 10-Q prints 9M CFO 282,061K under the
    ...ContinuingOperations element, which the map does not list; the tag library lists it as a sibling of the total
    element, so it is read (sibling copy). Its dimensioned print never is. Mutation: drop the library siblings from the
    query -> no copy."""
    with psycopg.connect(isolated_database_url) as conn:
        cfo = _one(conn, "insert into analytics.canonical_concept (name, statement, combination_mode) values ('cfo_resolved','cash_flow','first_match') on conflict (name) do update set name = excluded.name returning id")
        raw = _one(conn, "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) values ('0000078128','u','s','p',200) returning id")
        unit = _one(conn, "insert into core.unit (unit_name) values ('usd') returning id")
        tot_t = "NetCashProvidedByUsedInOperatingActivities"
        co_t = "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"
        tot = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap',%s) returning id", tot_t)
        co = _one(conn, "insert into core.company (cik, company_name) values ('0000078128','X') returning id")
        m9p = _one(conn, "insert into core.period (company_id, start_date, end_date, period_type) values (%s,'2017-01-01','2017-09-30','duration') returning id", co)
        accs = (("q3_17", "0000078128-17-000010", "10-Q", "2017-11-08", "2017-09-30"), ("q3_18", "0000078128-18-000015", "10-Q", "2018-11-07", "2018-09-30"))
        fil = {k: _one(conn, "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report) values (%s,%s,%s,%s,%s) returning id", co, a, f, d, p) for k, a, f, d, p in accs}
        ffil = {k: _one(conn, "insert into fsn.filing (accession, company_id, cik, form, period, filed, fsn_set) values (%s,%s,'0000078128',%s,%s,%s,'t') returning id", a, co, f, p, d) for k, a, f, d, p in accs}
        ftag = _one(conn, "insert into fsn.tag (tag, version, custom) values (%s,'us-gaap/2017',false) returning id", co_t)
        seg = _one(conn, "insert into fsn.dim (dimh, segments, segt) values ('0xsib', 'Segment=A;', false) returning id")
        m9 = _one(conn, "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, is_derived, raw_object_id) values (%s,%s,%s,%s,%s,282061000,true,false,%s) returning id", co, tot, unit, m9p, fil["q3_18"], raw)
        # the own 10-Q's core.fact row is on the ContinuingOperations element: a concept the map does not list
        cont = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap',%s) returning id", co_t)
        conn.execute("insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, is_derived, raw_object_id) values (%s,%s,%s,%s,%s,282061000,true,false,%s)",
                     (co, cont, unit, m9p, fil["q3_17"], raw))
        sib = _one(conn, "insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s,%s,%s,'2017-09-30',3,'USD',0,282061000) returning id", ffil["q3_17"], co, ftag)
        conn.execute("insert into fsn.value (filing_id, company_id, tag_id, ddate, qtrs, uom, dim_id, value) values (%s,%s,%s,'2017-09-30',3,'USD',%s,999)", (ffil["q3_17"], co, ftag, seg))
        conn.commit()
        rows = [MapRow("us-gaap", tot_t, "CF", "concept", cfo, None, 1, date(2015, 1, 1), None)]
        cells = [{"canonical_concept_id": cfo, "period_id": m9p, "value": Decimal(282061000), "source_fact_ids": [m9], "source_value_ids": []}]
        periods = {m9p: (date(2017, 1, 1), date(2017, 9, 30), "duration")}
        copies = load_ytd_copies(conn, co, rows, cells, {cfo: ("cfo_resolved", "cash_flow")}, periods)
        got = sorted((c.accession, c.sibling, c.tag, c.value_ids) for c in copies[(cfo, m9p)])
        assert ("0000078128-17-000010", True, co_t, (sib,)) in got


@pytest.mark.integration
def test_the_stated_discontinued_amount_is_read_authoritative_in_the_inputs_unit(isolated_database_url):
    """The residual check's stated amounts (copies.stated): MRK-shaped FY2019, the FY2021 10-K's authoritative
    CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations 4,556M. Never a non-authoritative row (the superseded
    4,000M), a derived row, another unit (EUR), a co-registrant's filing or an element the tag library does not list.
    Mutations: drop `f.is_authoritative` / `not f.is_derived` / the unit check / the co-registrant exclusion from
    STATED_SQL or stated_from_rows -> a second stated amount appears."""
    from scrooner_pipeline.mapper.derived_quarters import Stated

    with psycopg.connect(isolated_database_url) as conn:
        cfo = _one(conn, "insert into analytics.canonical_concept (name, statement, combination_mode) values ('tq_cfo_disc','cash_flow','first_match') returning id")
        raw = _one(conn, "insert into raw.sec_companyfacts (cik, source_url, sha256, storage_path, http_status) values ('0000310158','u','s','p',200) returning id")
        usd = _one(conn, "insert into core.unit (unit_name) values ('USD') on conflict (unit_name) do update set unit_name = excluded.unit_name returning id")
        eur = _one(conn, "insert into core.unit (unit_name) values ('EUR') on conflict (unit_name) do update set unit_name = excluded.unit_name returning id")
        tot = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap','NetCashProvidedByUsedInOperatingActivities') on conflict (taxonomy, tag) do update set tag = excluded.tag returning id")
        disc = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap','CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations') returning id")
        other = _one(conn, "insert into core.concept (taxonomy, tag) values ('us-gaap','DiscontinuedOperationIncomeLossFromDiscontinuedOperationBeforeIncomeTax') returning id")
        co = _one(conn, "insert into core.company (cik, company_name) values ('0000310158','MRK') returning id")
        per = {
            k: _one(conn, "insert into core.period (company_id, start_date, end_date, period_type) values (%s,'2019-01-01',%s,'duration') returning id", co, end)
            for k, end in (("m9", "2019-09-30"), ("fy", "2019-12-31"))
        }
        fil = {
            k: _one(conn, "insert into core.filing (company_id, accession_number, form, filing_date, period_of_report) values (%s,%s,%s,%s,%s) returning id", co, acc, form, filed, por)
            for k, acc, form, filed, por in (
                ("m9_19", "0000310158-19-000042", "10-Q", "2019-11-05", "2019-09-30"),
                ("k_19", "0000310158-20-000005", "10-K", "2020-02-26", "2019-12-31"),
                ("k_21", "0000310158-22-000003", "10-K", "2022-02-25", "2021-12-31"),
                ("coreg", "0009999999-22-000001", "10-K", "2022-03-01", "2021-12-31"),
            )
        }
        conn.execute("insert into core.filing_registrant (accession_number, registrant_cik, company_id, role, filer_count) values ('0009999999-22-000001','0000310158',%s,'co_registrant',2)", (co,))

        def fact(concept, p, f, v, auth=True, derived=False, unit=usd):
            return _one(conn, "insert into core.fact (company_id, concept_id, unit_id, period_id, filing_id, value, is_authoritative, is_derived, raw_object_id) values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id",
                        co, concept, unit, per[p], fil[f], Decimal(v), auth, derived, raw)

        m9 = fact(tot, "m9", "m9_19", 8646000000)
        fy = fact(tot, "fy", "k_21", 13440000000)
        fact(disc, "fy", "k_21", 4556000000)  # the stated amount
        fact(disc, "fy", "k_19", 4000000000, auth=False)  # not authoritative: never read
        fact(disc, "fy", "m9_19", 4100000000, derived=True)  # derived: never
        fact(disc, "fy", "coreg", 4200000000)  # a co-registrant's filing: never
        fact(disc, "fy", "k_19", 4300000000, unit=eur)  # another unit than the input's: never
        fact(other, "fy", "k_21", 4293000000)  # an element the library does not list for CFO: never
        conn.commit()
        rows = [MapRow("us-gaap", "NetCashProvidedByUsedInOperatingActivities", "CF", "concept", cfo, None, 1, date(2015, 1, 1), None)]
        cells = [
            {"canonical_concept_id": cfo, "period_id": per["fy"], "value": Decimal(13440000000), "source_fact_ids": [fy], "source_value_ids": []},
            {"canonical_concept_id": cfo, "period_id": per["m9"], "value": Decimal(8646000000), "source_fact_ids": [m9], "source_value_ids": []},
        ]
        periods = {per["m9"]: (date(2019, 1, 1), date(2019, 9, 30), "duration"), per["fy"]: (date(2019, 1, 1), date(2019, 12, 31), "duration")}
        copies = load_ytd_copies(conn, co, rows, cells, {cfo: ("cfo_resolved", "cash_flow")}, periods)
        assert copies.stated == {
            (cfo, per["fy"]): [Stated(Decimal(4556000000), "CashProvidedByUsedInOperatingActivitiesDiscontinuedOperations", "0000310158-22-000003")]
        }
        # a data point the library lists no element for reads nothing
        copies = load_ytd_copies(conn, co, rows, cells, {cfo: ("capex_resolved", "cash_flow")}, periods)
        assert copies.stated == {}
