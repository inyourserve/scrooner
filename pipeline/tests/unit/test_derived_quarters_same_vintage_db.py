"""load_ytd_copies on a migrated scratch database (CI: Postgres 16): MKTX-shaped FY2016 CFO copies.

Mutation checks: drop the co-registrant exclusion -> the co-registrant copy is read; drop `not f.is_derived` -> the
derived row becomes a copy; restrict the read to authoritative rows -> the original FY (non-authoritative once
restated) is lost and the original pair cannot form.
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
        fact(cont, "m9", "m9_17", 33140000)
        fy_orig = fact(cont, "fy", "k_16", 80289000, auth=False)
        fact(cont, "fy", "ka_17", 89747000)
        fact(cont, "fy", "coreg", 11111000)  # a co-registrant's filing: never a copy
        fact(cont, "fy", "eightk", 80300000)  # not a periodic form: never a copy
        conn.execute("update core.fact set is_derived = true where id = %s", (fact(tot, "fy", "m9_17", 1),))  # derived: never
        conn.commit()

        rows = [
            MapRow("us-gaap", "NetCashProvidedByUsedInOperatingActivities", "CF", "concept", cfo, None, 1, date(2015, 1, 1), date(2015, 12, 31)),
            MapRow("us-gaap", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations", "CF", "concept", cfo, None, 1, date(2016, 1, 1), date(2017, 12, 31)),
        ]
        cells = [{"canonical_concept_id": cfo, "period_id": per[k]} for k in per]
        periods = {per["m9"]: (date(2016, 1, 1), date(2016, 9, 30), "duration"), per["fy"]: (date(2016, 1, 1), date(2016, 12, 31), "duration")}
        copies = load_ytd_copies(conn, co, rows, cells, {cfo: ("tq_cfo", "cash_flow")}, periods)

        fy = sorted((c.accession, c.value) for c in copies[(cfo, per["fy"])])
        assert fy == [("0001564590-17-001915", Decimal(80289000)), ("0001564590-18-002919", Decimal(89747000))]
        assert len(copies[(cfo, per["m9"])]) == 2
        a, b, basis = pick_pair(copies[(cfo, per["fy"])], copies[(cfo, per["m9"])], date(2016, 12, 31), date(2016, 9, 30))
        assert (a.fact_id, b.fact_id, basis) == (fy_orig, m9_orig, "original_pair")
        assert a.value - b.value == Decimal(56315000)
