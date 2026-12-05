"""Read-only access to pipeline data for the Reviewer Desk.

Every query: runs inside a READ ONLY transaction, sets a local statement_timeout (<= 30 s), is parameterized and
bounded by a LIMIT. Tables read (production read-only role needs SELECT on exactly these):

  analytics.cell_display_state   served state per cell (display = 'SHOWN_VALUE' is what users see)
  analytics.cell_proof           proof row per cell (newest per cell wins): shown value, FSN position, face sample, checks
  analytics.canonical_concept    data point -> statement family
  analytics.statement_line       display order and label of a data point on the stock page
  analytics.display_cell_certificate   certified companies and per-cell certificate evidence
  analytics.company_tag_map      the company's tag -> data point decisions (concept / component / combined / excluded)
  core.company                   ticker, CIK, name (search)
  core.fact, core.concept, core.unit, core.period, core.filing   SEC company-API (companyfacts) values for a filing
  fsn.filing, fsn.report, fsn.line, fsn.tag, fsn.value, fsn.dim, fsn.calc_arc   the filing's own statements (FSN store)

The desk never writes to the warehouse and never fetches sec.gov; SEC links are built from CIK + accession.
"""
import hashlib
from contextlib import contextmanager
from datetime import date

from django.conf import settings
from django.db import connections, transaction


class WarehouseUnavailable(RuntimeError):
    pass


MAX_TIMEOUT_MS = 30_000
MIN_TIMEOUT_MS = 1_000  # 0 would mean "no timeout" in Postgres; never allow it

STATEMENT_ORDER = {"income_statement": 0, "balance_sheet": 1, "cash_flow": 2}
STATEMENT_SHORT = {"income_statement": "IS", "balance_sheet": "BS", "cash_flow": "CF", "other": "Other"}
FSN_STMT_NAME = {"IS": "Income statement", "BS": "Balance sheet", "CF": "Cash flow", "CI": "Comprehensive income", "EQ": "Equity"}

# Newest proof row for one display cell. A base data point and its `<dp>_resolved` proof are one cell (same rule as
# the pipeline's analytics.shown_cell view); the exact name wins, then the newest proof.
_LATEST_PROOF = """
left join lateral (
    select cp.id as proof_id, cp.data_point_name as proof_data_point, cp.period_start, cp.shown_value, cp.shown_tag,
           cp.shown_accession, cp.position_value, cp.position_tag, cp.position_accession, cp.position_source,
           cp.fsn_set, cp.fsn_stmt, cp.fsn_line, cp.fsn_label, cp.fsn_calc_parent, cp.position_is_expected_line,
           cp.face_value, cp.face_report, cp.face_label, cp.face_scale, cp.checks, cp.verdict as pipeline_verdict,
           cp.reason_code, cp.reason_text, cp.rule_id, cp.detector_version, cp.proved_at
    from analytics.cell_proof cp
    where cp.company_id = d.company_id
      and cp.data_point_name in (d.data_point, d.data_point || '_resolved', case when d.data_point = 'revenue' then 'revenue_sanity_resolved' end)
      and cp.period_grain = d.grain and cp.period_end = d.period_end and cp.basis = 'latest'
    order by (cp.data_point_name = d.data_point) desc, cp.proved_at desc, cp.id desc
    limit 1
) p on true
"""

_LINE_META = """
left join lateral (
    select min(sl.display_order) as display_order, min(sl.display_label) as display_label
    from analytics.statement_line sl where sl.canonical_concept_id = cc.id
) sl on true
"""


# The light proof columns used by grids (the full row, with checks jsonb, is read per cell on the review screen).
PROOF_COLUMNS = (
    "proof_id", "proof_data_point", "period_start", "shown_value", "shown_tag", "shown_accession", "position_tag",
    "fsn_stmt", "fsn_line", "pipeline_verdict",
)


def clamp_timeout(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        return MAX_TIMEOUT_MS
    return max(MIN_TIMEOUT_MS, min(value, MAX_TIMEOUT_MS))


def base_data_point(name):
    """Python twin of _dp_name: the served data point a concept / proof name stands for."""
    if name in ("revenue_sanity", "revenue_sanity_resolved"):
        return "revenue"
    return name[: -len("_resolved")] if name.endswith("_resolved") else name


def _dp_name(column):
    """Concept name -> served data point, the pipeline's own rule (analytics.shown_cell, common/cell_contract):
    `revenue_sanity_resolved` is `revenue`; otherwise a trailing `_resolved` is dropped."""
    return (f"case when {column} in ('revenue_sanity', 'revenue_sanity_resolved') then 'revenue' "
            f"else regexp_replace({column}, '_resolved$', '') end")


class Warehouse:
    """``connection=None`` uses Django's `warehouse` alias; tests pass a psycopg connection to a fixture database."""

    def __init__(self, connection=None, timeout_ms=None):
        self._connection = connection
        configured = getattr(settings, "REVIEW_WAREHOUSE_TIMEOUT_MS", 25_000)
        self.timeout_ms = clamp_timeout(timeout_ms if timeout_ms is not None else configured)
        self._active = None

    @contextmanager
    def _cursor(self):
        if self._connection is not None:
            with self._connection.transaction(), self._connection.cursor() as cursor:
                yield cursor
            return
        conn = connections["warehouse"]
        if conn.vendor != "postgresql":
            raise WarehouseUnavailable("WAREHOUSE_DATABASE_URL is not a Postgres database; pipeline data is unavailable.")
        with transaction.atomic(using="warehouse"), conn.cursor() as cursor:
            yield cursor

    @contextmanager
    def session(self):
        """One READ ONLY transaction with a local statement_timeout for every query of a page (one round trip each)."""
        if self._active is not None:
            yield self
            return
        with self._cursor() as cursor:
            cursor.execute(f"set transaction read only; set local statement_timeout = {int(self.timeout_ms)}")
            self._active = cursor
            try:
                yield self
            finally:
                self._active = None

    def rows(self, sql, params=()):
        with self.session():
            cursor = self._active
            cursor.execute(sql, params)
            columns = [column[0] for column in cursor.description]
            return [dict(zip(columns, row)) for row in cursor.fetchall()]

    # ---- companies -------------------------------------------------------------------------------------------
    def served_companies(self, limit=2000):
        return self.rows(
            """
            select d.company_id, c.primary_ticker as ticker, coalesce(c.display_name, c.company_name) as company_name,
                   c.cik, count(*) as served_cells,
                   count(*) filter (where cc.statement = 'income_statement') as is_cells,
                   count(*) filter (where cc.statement = 'balance_sheet') as bs_cells,
                   count(*) filter (where cc.statement = 'cash_flow') as cf_cells,
                   max(d.updated_at) as state_updated_at
            from analytics.cell_display_state d
            join core.company c on c.id = d.company_id
            join analytics.canonical_concept cc on cc.name = d.data_point
            where d.display = 'SHOWN_VALUE'
            group by d.company_id, c.primary_ticker, c.display_name, c.company_name, c.cik
            order by c.primary_ticker nulls last, d.company_id
            limit %s
            """,
            [max(1, min(int(limit), 10_000))],
        )

    def certified_companies(self):
        rows = self.rows(
            """
            select company_id, max(certified_at) as certified_at
            from analytics.display_cell_certificate
            where invalidated_at is null
            group by company_id
            limit 10000
            """
        )
        return {row["company_id"]: row["certified_at"] for row in rows}

    def company(self, company_id):
        rows = self.rows(
            """
            select c.id as company_id, c.primary_ticker as ticker, coalesce(c.display_name, c.company_name) as company_name,
                   c.cik, c.fiscal_year_end, c.sector
            from core.company c where c.id = %s limit 1
            """,
            [int(company_id)],
        )
        return rows[0] if rows else None

    def data_point_catalog(self):
        return self.rows(
            f"""
            select cc.name as data_point, cc.statement, sl.display_label, sl.display_order
            from analytics.canonical_concept cc
            {_LINE_META}
            order by cc.statement, sl.display_order nulls last, cc.name
            limit 1000
            """
        )

    def search_companies(self, query, limit=20):
        """Ticker / name / CIK search over every company (not only served ones)."""
        query = (query or "").strip()[:80]
        if not query:
            return []
        digits = query.lstrip("0")
        return self.rows(
            """
            select c.id as company_id, c.primary_ticker as ticker, coalesce(c.display_name, c.company_name) as company_name,
                   c.cik,
                   exists (select 1 from analytics.cell_display_state d where d.company_id = c.id and d.display = 'SHOWN_VALUE') as served,
                   exists (select 1 from fsn.filing f where f.company_id = c.id) as has_fsn
            from core.company c
            where upper(c.primary_ticker) = upper(%s)
               or upper(c.primary_ticker) like upper(%s) || '%%'
               or c.company_name ilike '%%' || %s || '%%'
               or c.display_name ilike '%%' || %s || '%%'
               or (%s <> '' and ltrim(c.cik, '0') = %s)
            order by (upper(c.primary_ticker) = upper(%s)) desc nulls last,
                     (upper(c.primary_ticker) like upper(%s) || '%%') desc nulls last,
                     c.primary_ticker nulls last, c.company_name
            limit %s
            """,
            [query, query, query, query, digits if digits.isdigit() else "", digits, query, query, max(1, min(int(limit), 50))],
        )

    # ---- FSN statements, SEC values and our mapping for one filing ----------------------------------------------
    def company_filings(self, company_id, limit=80):
        return self.rows(
            """
            select f.id as filing_id, f.accession, f.form, f.period, f.fy, f.fp, f.filed, f.amendment, f.fsn_set
            from fsn.filing f
            where f.company_id = %s and f.form in ('10-K', '10-Q', '10-K/A', '10-Q/A', '20-F', '40-F', '10-KT')
            order by f.period desc nulls last, f.accepted desc nulls last
            limit %s
            """,
            [int(company_id), max(1, min(int(limit), 200))],
        )

    def filing_statement_lines(self, filing_id):
        """Every presented line of the filing's statements (menucat 'S'), presentation order, with tag facts."""
        return self.rows(
            """
            select r.report, r.shortname, r.longname, l.stmt, l.line, l.inpth, l.plabel, l.negating,
                   t.id as tag_id, t.tag, t.custom, t.abstract, t.datatype, t.iord, t.crdr, t.tlabel
            from fsn.report r
            join fsn.line l on l.filing_id = r.filing_id and l.report = r.report
            join fsn.tag t on t.id = l.tag_id
            where r.filing_id = %s and r.menucat = 'S'
            order by r.report, l.line
            limit 3000
            """,
            [int(filing_id)],
        )

    def filing_values(self, filing_id, tag_ids):
        """The filing's own undimensioned values for the given tags (every period column it reports)."""
        if not tag_ids:
            return []
        return self.rows(
            """
            select v.tag_id, v.ddate, v.qtrs, v.uom, v.value, v.dcml
            from fsn.value v join fsn.dim dm on dm.id = v.dim_id
            where v.filing_id = %s and v.tag_id = any(%s) and dm.dimh = '0x00000000' and v.coreg = ''
            order by v.tag_id, v.ddate desc, v.qtrs, v.iprx
            limit 20000
            """,
            [int(filing_id), [int(t) for t in tag_ids]],
        )

    def filing_calc_parents(self, filing_id):
        return self.rows(
            """
            select pt.tag as parent_tag, ct.tag as child_tag, a.weight, a.grp, a.arc
            from fsn.calc_arc a
            join fsn.tag pt on pt.id = a.parent_tag_id
            join fsn.tag ct on ct.id = a.child_tag_id
            where a.filing_id = %s
            order by a.grp, a.arc
            limit 5000
            """,
            [int(filing_id)],
        )

    def sec_filing_facts(self, company_id, accession):
        """SEC company-API values (core.fact) that the pipeline stored for this filing."""
        return self.rows(
            """
            select c.taxonomy, c.tag, p.start_date, p.end_date, p.period_type, p.fiscal_year, p.fiscal_period,
                   u.unit_name, f.value, f.is_authoritative
            from core.filing fl
            join core.fact f on f.filing_id = fl.id and f.company_id = %s
            join core.concept c on c.id = f.concept_id
            join core.period p on p.id = f.period_id
            join core.unit u on u.id = f.unit_id
            where fl.accession_number = %s
            limit 20000
            """,
            [int(company_id), accession],
        )

    def company_tag_map(self, company_id):
        return self.rows(
            f"""
            select tm.id, tm.taxonomy, tm.tag, tm.stmt, tm.decision, tm.sign, tm.components, tm.serve_note,
                   tm.reason_class, tm.reason, tm.era_from, tm.era_to, tm.rule_id, tm.decided_by,
                   {_dp_name('cc.name')} as data_point,
                   {_dp_name('pc.name')} as parent_data_point
            from analytics.company_tag_map tm
            left join analytics.canonical_concept cc on cc.id = tm.canonical_concept_id
            left join analytics.canonical_concept pc on pc.id = tm.parent_concept_id
            where tm.company_id = %s and tm.tag is not null
            order by tm.tag, tm.stmt, tm.era_from
            limit 5000
            """,
            [int(company_id)],
        )

    # ---- cells -----------------------------------------------------------------------------------------------
    def company_cells(self, company_id, statement=None):
        """Every display-state row of the company (served or not), merged with the newest proof of each cell.

        Two indexed per-company reads merged in Python (a per-cell lateral join is ~10x slower on the live DB)."""
        params = [int(company_id)]
        statement_filter = ""
        if statement:
            statement_filter = "and cc.statement = %s"
            params.append(statement)
        with self.session():
            cells = self.rows(
                f"""
                select d.company_id, d.data_point, d.period_end, d.grain, d.display, d.hide_class, d.evidence_accession,
                       d.r_page, d.badge, cc.statement, sl.display_order, sl.display_label
                from analytics.cell_display_state d
                join analytics.canonical_concept cc on cc.name = d.data_point
                {_LINE_META}
                where d.company_id = %s {statement_filter}
                order by cc.statement, sl.display_order nulls last, d.data_point, d.grain, d.period_end
                limit 20000
                """,
                params,
            )
            proofs = self.company_proofs(company_id)
        for cell in cells:
            proof = proofs.get((cell["data_point"], cell["grain"], cell["period_end"]))
            cell.update(proof or {key: None for key in PROOF_COLUMNS})
        return cells

    def company_proofs(self, company_id):
        """Newest proof per display cell for one company, keyed (data_point, grain, period_end).

        One row per cell (distinct on), so the bound can never drop an older cell's proof. The exact data point name
        beats its `<dp>_resolved` twin, then the newest proof wins (same rule as `cell()` and analytics.shown_cell).
        Grains are FY and I: the only grains analytics.cell_display_state holds."""
        cols = ", ".join("cp." + c if c != "pipeline_verdict" else "cp.verdict as pipeline_verdict"
                         for c in PROOF_COLUMNS if c not in ("proof_id", "proof_data_point"))
        rows = self.rows(
            f"""
            select distinct on ({_dp_name('cp.data_point_name')}, cp.period_grain, cp.period_end)
                   cp.data_point_name, cp.period_grain, cp.period_end, {cols},
                   cp.id as proof_id, cp.data_point_name as proof_data_point
            from analytics.cell_proof cp
            where cp.company_id = %s and cp.basis = 'latest' and cp.period_grain in ('FY', 'I')
            order by {_dp_name('cp.data_point_name')}, cp.period_grain, cp.period_end,
                     (cp.data_point_name = {_dp_name('cp.data_point_name')}) desc, cp.proved_at desc, cp.id desc
            limit 100000
            """,
            [int(company_id)],
        )
        # The SQL already returns one row per cell; the same rule re-applied here keeps the contract explicit.
        best = {}
        for row in rows:
            name = row.pop("data_point_name")
            base = base_data_point(name)
            exact = name == base
            key = (base, row.pop("period_grain"), row.pop("period_end"))
            current = best.get(key)
            if current is None or (exact and not current[0]):
                best[key] = (exact, row)
        return {key: value[1] for key, value in best.items()}

    def cell(self, company_id, data_point, grain, period_end):
        rows = self.rows(
            f"""
            select d.company_id, d.data_point, d.period_end, d.grain, d.display, d.hide_class, d.evidence_accession,
                   d.evidence, d.r_page, d.badge, d.resolver_version, d.updated_at as state_updated_at,
                   cc.statement, sl.display_order, sl.display_label,
                   c.primary_ticker as ticker, coalesce(c.display_name, c.company_name) as company_name, c.cik,
                   p.*
            from analytics.cell_display_state d
            join core.company c on c.id = d.company_id
            join analytics.canonical_concept cc on cc.name = d.data_point
            {_LINE_META}
            {_LATEST_PROOF}
            where d.company_id = %s and d.data_point = %s and d.grain = %s and d.period_end = %s
            limit 1
            """,
            [int(company_id), data_point, grain, period_end],
        )
        return rows[0] if rows else None

    def cell_certificate(self, company_id, data_point, grain, period_end):
        rows = self.rows(
            """
            select evidence, result, certified_at, approver, invalidated_at, invalidated_reason
            from analytics.display_cell_certificate
            where company_id = %s and data_point = %s and grain = %s and period_end = %s
            order by certified_at desc, id desc
            limit 1
            """,
            [int(company_id), data_point, grain, period_end],
        )
        return rows[0] if rows else None

    def statement_neighbours(self, accession, fsn_stmt, fsn_line, tag, period_end, grain, window=5):
        """The filing's own statement lines around the cell's FSN position, with the filing's value for the period."""
        if not (accession and fsn_stmt and fsn_line is not None):
            return {"report": None, "lines": []}
        window = max(1, min(int(window), 15))
        qtrs = 0 if grain == "I" else (1 if grain == "Q" else 4)
        rows = self.rows(
            """
            with anchor as (
                select f.id as filing_id, l.report, l.line
                from fsn.filing f
                join fsn.line l on l.filing_id = f.id
                join fsn.tag t on t.id = l.tag_id
                where f.accession = %s and l.stmt = %s and l.line = %s and (%s::text is null or t.tag = %s::text)
                order by l.report
                limit 1
            )
            select l.line, l.plabel, t.tag, t.custom, l.negating, l.inpth, v.value, v.uom, v.dcml,
                   a.report, r.shortname, (l.line = a.line) as is_anchor
            from anchor a
            join fsn.line l on l.filing_id = a.filing_id and l.stmt = %s and l.report = a.report
                and l.line between a.line - %s and a.line + %s
            join fsn.tag t on t.id = l.tag_id
            left join fsn.report r on r.filing_id = a.filing_id and r.report = a.report
            left join lateral (
                select v.value, v.uom, v.dcml
                from fsn.value v join fsn.dim dm on dm.id = v.dim_id
                where v.filing_id = a.filing_id and v.tag_id = l.tag_id
                  -- FSN ddate is the month end nearest the real period end (same rule as filing_view.month_end_key)
                  and v.ddate = (date_trunc('month', %s::date + 16) - interval '1 day')::date and v.qtrs = %s
                  and dm.dimh = '0x00000000' and v.coreg = ''
                order by v.iprx
                limit 1
            ) v on true
            order by l.line
            limit 40
            """,
            [accession, fsn_stmt, int(fsn_line), tag, tag, fsn_stmt, window, window, period_end, qtrs],
        )
        report = None
        if rows:
            report = {"number": rows[0]["report"], "shortname": rows[0]["shortname"], "r_page": f"R{rows[0]['report']}.htm"}
        return {"report": report, "lines": rows}

    # ---- sampling population ------------------------------------------------------------------------------------
    def served_population(self, company_ids=None, statements=None, grains=None, limit=200_000):
        clauses, params = ["d.display = 'SHOWN_VALUE'"], []
        if company_ids:
            clauses.append("d.company_id = any(%s)")
            params.append([int(c) for c in company_ids])
        if statements:
            clauses.append("cc.statement = any(%s)")
            params.append(list(statements))
        if grains:
            clauses.append("d.grain = any(%s)")
            params.append(list(grains))
        params.append(max(1, min(int(limit), 200_000)))
        return self.rows(
            f"""
            select d.company_id, c.primary_ticker as ticker, d.data_point, cc.statement, d.grain, d.period_end,
                   p.shown_value, coalesce(p.pipeline_verdict, 'NO_PROOF') as pipeline_verdict
            from analytics.cell_display_state d
            join core.company c on c.id = d.company_id
            join analytics.canonical_concept cc on cc.name = d.data_point
            left join lateral (
                select cp.shown_value, cp.verdict as pipeline_verdict
                from analytics.cell_proof cp
                where cp.company_id = d.company_id
                  and cp.data_point_name in (d.data_point, d.data_point || '_resolved', case when d.data_point = 'revenue' then 'revenue_sanity_resolved' end)
                  and cp.period_grain = d.grain and cp.period_end = d.period_end and cp.basis = 'latest'
                order by (cp.data_point_name = d.data_point) desc, cp.proved_at desc, cp.id desc
                limit 1
            ) p on true
            where {' and '.join(clauses)}
            order by d.company_id, d.data_point, d.grain, d.period_end
            limit %s
            """,
            params,
        )


def cell_key(row):
    period_end = row["period_end"]
    if isinstance(period_end, str):
        period_end = date.fromisoformat(period_end)
    return (int(row["company_id"]), row["data_point"], row["grain"], period_end)


def population_sha(rows, value_field="shown_value"):
    """Fingerprint of served cell keys and values; a sign-off or batch is tied to exactly this population."""
    digest = hashlib.sha256()
    for row in sorted(rows, key=cell_key):
        company_id, data_point, grain, period_end = cell_key(row)
        value = row.get(value_field)
        digest.update(f"{company_id}|{data_point}|{grain}|{period_end.isoformat()}|{'' if value is None else format(value, 'f')}\n".encode())
    return digest.hexdigest()


def sec_links(cik, accession, r_page=None):
    if not cik or not accession:
        return {}
    cik_int = int(str(cik).lstrip("0") or "0")
    folder = accession.replace("-", "")
    base = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{folder}"
    links = {
        "index": f"{base}/{accession}-index.htm",
        "viewer": f"https://www.sec.gov/cgi-bin/viewer?action=view&cik={cik_int}&accession_number={accession}&xbrl_type=v",
    }
    if r_page:
        links["r_page"] = f"{base}/{r_page}"
    return links
