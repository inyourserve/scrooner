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

Round trips: the pooler is far away (~0.25 s per round trip), so queries are sent in batches. ``_fetch`` sends
``begin read only``, ``set local statement_timeout``, every query of the batch and ``commit`` in one psycopg pipeline:
one network round trip per batch, whatever the number of queries. A page reads through one batch method
(``company_page``, ``company_overview``, ``cell_page``) instead of one method per query.
"""
import hashlib
from contextlib import contextmanager, nullcontext
from datetime import date
from typing import Callable, NamedTuple

from django.conf import settings
from django.core.cache import cache as django_cache
from django.db import OperationalError as DjangoOperationalError, connections

try:  # psycopg is the production driver; the fake connection in the unit tests does not need it
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None


class WarehouseUnavailable(RuntimeError):
    pass


def _unavailable_message(exc):
    """A slow or unreachable pipeline database is shown as a notice, never a server error. Programming errors stay loud."""
    if "statement timeout" in str(exc):
        return "The pipeline database took too long to answer. Try again in a minute."
    return "The pipeline database is not reachable right now. Try again in a minute."


MAX_TIMEOUT_MS = 30_000
MIN_TIMEOUT_MS = 1_000  # 0 would mean "no timeout" in Postgres; never allow it

STATEMENT_ORDER = {"income_statement": 0, "balance_sheet": 1, "cash_flow": 2}
STATEMENT_SHORT = {"income_statement": "IS", "balance_sheet": "BS", "cash_flow": "CF", "other": "Other"}
FSN_STMT_NAME = {"IS": "Income statement", "BS": "Balance sheet", "CF": "Cash flow", "CI": "Comprehensive income", "EQ": "Equity"}
FILING_FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A", "20-F", "40-F", "10-KT")
ANNUAL_FORMS = ("10-K", "20-F", "40-F", "10-KT")  # filing_view.pick_filing's default: the latest of these
SEARCH_CACHE_SECONDS = 120


class Query(NamedTuple):
    """One SQL statement of a batch; ``post`` turns its rows (list of dicts) into the method's return value."""
    sql: str
    params: list
    post: Callable | None = None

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


_FORMS_SQL = ", ".join(f"'{form}'" for form in FILING_FORMS)  # constants, never user input
_ANNUAL_SQL = ", ".join(f"'{form}'" for form in ANNUAL_FORMS)
_VALUE_COLUMNS = "v.tag_id, v.ddate, v.qtrs, v.uom, v.value, v.dcml"
_SEC_FACT_COLUMNS = """c.taxonomy, c.tag, p.start_date, p.end_date, p.period_type, p.fiscal_year, p.fiscal_period,
                   u.unit_name, f.value, f.is_authoritative"""


def _first(rows):
    return rows[0] if rows else None


def _best_proofs(rows):
    """company_proofs rows -> {(data_point, grain, period_end): proof}. The SQL already returns one row per cell; the
    same rule re-applied here (exact name beats the `_resolved` twin) keeps the contract explicit."""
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


def _merge_cells(cells, proofs):
    for cell in cells:
        proof = proofs.get((cell["data_point"], cell["grain"], cell["period_end"]))
        cell.update(proof or {key: None for key in PROOF_COLUMNS})
    return cells


def _neighbours(rows):
    report = None
    if rows:
        report = {"number": rows[0]["report"], "shortname": rows[0]["shortname"], "r_page": f"R{rows[0]['report']}.htm"}
    return {"report": report, "lines": rows}


def _grain_qtrs(grain):
    return 0 if grain == "I" else (1 if grain == "Q" else 4)


TABLE_MAX_COLUMNS = 3


def _cell_table(period_end):
    """Post-process _q_cell_table rows -> the filing's table the cell's value sits on, as FSN holds it.

    {"status": "found" | "no_reference" | "no_filing" | "no_report", "source": "position" | "r_page" | None,
     "r_page", "accession", "report": {"number", "shortname", "longname", "r_page"} | None, "anchor_found",
     "columns": [{"ddate", "label", "own"}], "lines": [{line, plabel, tag, custom, abstract, negating, is_anchor, dcml,
     "values": [Decimal | None per column], unit, scale}], "structure_hidden": int}"""
    from .filing_view import column_label, is_structure_line, month_end_key, unit_for

    def post(rows):
        if not rows:
            return None  # no display state for this cell
        head = rows[0]
        out = {"status": "found", "source": head["source"], "r_page": head["r_page"], "accession": head["accession"],
               "report": None, "anchor_found": False, "columns": [], "lines": [], "structure_hidden": 0}
        if head["source"] is None:
            if not head["r_page"] and not head["accession"]:
                out["status"] = "no_reference"
            elif not head["filing_in_fsn"]:
                out["status"] = "no_filing"
            elif head["r_page"]:
                out["status"] = "no_report"
            else:
                out["status"] = "no_reference"
            return out
        number = head["report"]
        out["report"] = {"number": number, "shortname": head["shortname"], "longname": head["longname"],
                         "r_page": f"R{number}.htm"}
        lines = [r for r in rows if r["line"] is not None]
        kept = [r for r in lines if not is_structure_line(r)]
        out["structure_hidden"] = len(lines) - len(kept)
        # columns: the cell's own period first, then the dates most lines of the table report (newest first)
        support = {}
        for r in kept:
            for ddate in r["ddates"] or []:
                support[ddate] = support.get(ddate, 0) + 1
        own = month_end_key(period_end) if period_end else None
        floor = max(1, -(-max(support.values(), default=0) // 3))
        dates = [own] if own in support else []
        dates += [d for d in sorted(support, reverse=True) if d != own and support[d] >= floor]
        dates = dates[:TABLE_MAX_COLUMNS] or ([own] if own else [])
        qtrs = head["qtrs"]
        out["columns"] = [{"ddate": d, "label": column_label(d, qtrs), "own": d == own} for d in dates]
        for r in kept:
            by_date = dict(zip(r["ddates"] or [], r["vals"] or []))
            values = [by_date.get(d) for d in dates]
            uoms = [u for u in (r["uoms"] or []) if u]
            unit, scale = unit_for(uoms[0] if uoms else None, values, r["datatype"])
            out["lines"].append({
                "line": r["line"], "plabel": r["plabel"], "tag": r["tag"], "custom": r["custom"], "abstract": r["abstract"],
                "negating": r["negating"], "is_anchor": bool(r["is_anchor"]), "values": values, "unit": unit, "scale": scale,
                "dcml": (r["dcmls"] or [None])[0],
            })
        out["anchor_found"] = any(line["is_anchor"] for line in out["lines"])
        return out

    return post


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
    """``connection=None`` uses Django's `warehouse` alias; tests pass a psycopg connection to a fixture database.

    ``cache``: a Django cache for results that are safe to reuse (search); defaults to Django's cache on the
    `warehouse` alias and to none with an explicit connection (tests pass one when they test caching)."""

    alias = "warehouse"  # Django database alias used when no connection is passed
    unavailable = WarehouseUnavailable  # the error a slow / unreachable database becomes

    def __init__(self, connection=None, timeout_ms=None, cache=None):
        self._connection = connection
        configured = getattr(settings, "REVIEW_WAREHOUSE_TIMEOUT_MS", 25_000)
        self.timeout_ms = clamp_timeout(timeout_ms if timeout_ms is not None else configured)
        self._cache = cache if cache is not None else (django_cache if connection is None else None)
        self._active = None  # inside session(): {"conn": raw connection, "open": transaction begun}

    # ---- transport ---------------------------------------------------------------------------------------------
    @contextmanager
    def _raw(self):
        """The psycopg connection (autocommit) the batches run on; Django's database errors wrap the live one."""
        if self._connection is not None:
            yield self._connection
            return
        conn = connections[self.alias]
        if conn.vendor != "postgresql":
            raise self.unavailable(f"The `{self.alias}` database is not Postgres; pipeline data is unavailable.")
        if conn.in_atomic_block:
            raise self.unavailable("Warehouse reads open their own READ ONLY transaction; do not wrap them in atomic().")
        with conn.wrap_database_errors:
            conn.ensure_connection()
            yield conn.connection

    def _opener(self):
        return [("begin read only", None), (f"set local statement_timeout = {int(self.timeout_ms)}", None)]

    @staticmethod
    def _pipeline(raw, count):
        if count < 2 or not hasattr(raw, "pipeline"):
            return nullcontext()
        if psycopg is not None and isinstance(raw, psycopg.Connection) and not psycopg.Pipeline.is_supported():
            return nullcontext()  # libpq < 14: same statements, one round trip each
        return raw.pipeline()

    @staticmethod
    def _rollback(raw):
        status = getattr(getattr(raw, "info", None), "transaction_status", None)
        if psycopg is not None and status is not None and status != psycopg.pq.TransactionStatus.IDLE:
            try:
                raw.execute("rollback")
            except Exception:  # noqa: BLE001 - the original error is the one to report
                pass

    def _send(self, raw, statements):
        """Run statements [(sql, params)] in one pipeline (one round trip); return the rows of each, None for
        statements without a result set. Any error rolls the transaction back before it propagates."""
        cursors = []
        try:
            with self._pipeline(raw, len(statements)):
                for sql, params in statements:
                    cursor = raw.cursor()
                    cursors.append(cursor)
                    if params is None:
                        cursor.execute(sql)
                    else:
                        cursor.execute(sql, params)
            out = []
            for cursor in cursors:
                if cursor.description is None:
                    out.append(None)
                else:
                    columns = [column[0] for column in cursor.description]
                    out.append([dict(zip(columns, row)) for row in cursor.fetchall()])
            return out
        except BaseException:
            self._rollback(raw)
            raise
        finally:
            for cursor in cursors:
                close = getattr(cursor, "close", None)
                if close is not None:
                    close()

    def _fetch(self, queries):
        """Run a batch of Query in one READ ONLY transaction and one round trip; return each query's result."""
        queries = list(queries)
        try:
            return self._fetch_unwrapped(queries)
        except DjangoOperationalError as exc:
            raise self.unavailable(_unavailable_message(exc)) from exc
        except Exception as exc:
            if psycopg is not None and isinstance(exc, psycopg.OperationalError):
                raise self.unavailable(_unavailable_message(exc)) from exc
            raise

    def _fetch_unwrapped(self, queries):
        if self._active is not None:
            statements = [] if self._active["open"] else self._opener()
            results = self._send(self._active["conn"], statements + [(q.sql, q.params) for q in queries])
            self._active["open"] = True
            results = results[len(statements):]
        else:
            with self._raw() as raw:
                statements = self._opener() + [(q.sql, q.params) for q in queries] + [("commit", None)]
                results = self._send(raw, statements)[2:-1]
        return [q.post(rows) if q.post else rows for q, rows in zip(queries, results)]

    def _one(self, query):
        return self._fetch([query])[0]

    @contextmanager
    def session(self):
        """One READ ONLY transaction (local statement_timeout) for every method called inside it. Each method is one
        round trip, plus one for the commit; a page that needs several queries uses a batch method instead."""
        if self._active is not None:
            yield self
            return
        with self._raw() as raw:
            self._active = {"conn": raw, "open": False}
            try:
                yield self
                if self._active["open"]:
                    self._send(raw, [("commit", None)])
            except BaseException:
                if self._active["open"]:
                    self._rollback(raw)
                raise
            finally:
                self._active = None

    def rows(self, sql, params=()):
        return self._one(Query(sql, params))

    # ---- companies -------------------------------------------------------------------------------------------
    def _q_served_companies(self, limit=2000, company_ids=None):
        """Served-cell counts per company. With company_ids, only those companies (company_id index), so a page about
        a few companies never scans the whole display-state table."""
        only = "" if company_ids is None else "and d.company_id = any(%s)"
        ids = [] if company_ids is None else [[int(c) for c in company_ids]]
        return Query(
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
            where d.display = 'SHOWN_VALUE' {only}
            group by d.company_id, c.primary_ticker, c.display_name, c.company_name, c.cik
            order by c.primary_ticker nulls last, d.company_id
            limit %s
            """.format(only=only),
            ids + [max(1, min(int(limit), 10_000))],
        )

    def served_companies(self, limit=2000, company_ids=None):
        if company_ids is not None and not list(company_ids):
            return []
        return self._one(self._q_served_companies(limit, company_ids))

    def certified_companies(self):
        return self._one(Query(
            """
            select company_id, max(certified_at) as certified_at
            from analytics.display_cell_certificate
            where invalidated_at is null
            group by company_id
            limit 10000
            """,
            (),
            lambda rows: {row["company_id"]: row["certified_at"] for row in rows},
        ))

    def _q_company(self, company_id):
        return Query(
            """
            select c.id as company_id, c.primary_ticker as ticker, coalesce(c.display_name, c.company_name) as company_name,
                   c.cik, c.fiscal_year_end, c.sector
            from core.company c where c.id = %s limit 1
            """,
            [int(company_id)],
            _first,
        )

    def company(self, company_id):
        return self._one(self._q_company(company_id))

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
        """Ticker / name / CIK search over every company (not only served ones). Results are cached briefly (the
        autocomplete asks the same prefixes again and again)."""
        query = (query or "").strip()[:80]
        if not query:
            return []
        limit = max(1, min(int(limit), 50))
        key = None
        if self._cache is not None:
            key = "review:wh:search:" + hashlib.sha256(f"{limit}|{query}".encode()).hexdigest()
            hit = self._cache.get(key)
            if hit is not None:
                return hit
        digits = query.lstrip("0")
        rows = self.rows(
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
            [query, query, query, query, digits if digits.isdigit() else "", digits, query, query, limit],
        )
        if key is not None:
            self._cache.set(key, rows, SEARCH_CACHE_SECONDS)
        return rows

    # ---- FSN statements, SEC values and our mapping for one filing ----------------------------------------------
    def _q_company_filings(self, company_id, limit=80):
        # f.id breaks ties so the list order (and filing_view.pick_filing on it) is the order _picked_filing uses
        return Query(
            f"""
            select f.id as filing_id, f.accession, f.form, f.period, f.fy, f.fp, f.filed, f.amendment, f.fsn_set
            from fsn.filing f
            where f.company_id = %s and f.form in ({_FORMS_SQL})
            order by f.period desc nulls last, f.accepted desc nulls last, f.id desc
            limit %s
            """,
            [int(company_id), max(1, min(int(limit), 200))],
        )

    def company_filings(self, company_id, limit=80):
        return self._one(self._q_company_filings(company_id, limit))

    @staticmethod
    def _picked_filing(filing_id=None, company_id=None, accession=None, limit=80):
        """CTE `picked (id, accession)`: the filing with this id, or the SQL twin of filing_view.pick_filing over the
        company's filing list (the requested accession, else the latest annual form, else the latest filing)."""
        if filing_id is not None:
            return "picked as (select f.id, f.accession from fsn.filing f where f.id = %s limit 1)", [int(filing_id)]
        return (
            f"""picked as (
                select listed.id, listed.accession
                from (
                    select f.id, f.accession, f.form,
                           row_number() over (order by f.period desc nulls last, f.accepted desc nulls last, f.id desc) as rn
                    from fsn.filing f
                    where f.company_id = %s and f.form in ({_FORMS_SQL})
                    order by rn
                    limit %s
                ) listed
                order by coalesce(listed.accession = %s, false) desc, (listed.form in ({_ANNUAL_SQL})) desc, listed.rn
                limit 1
            )""",
            [int(company_id), max(1, min(int(limit), 200)), accession or None],
        )

    def _q_statement_lines(self, picked):
        cte, params = picked
        return Query(
            f"""
            with {cte}
            select r.report, r.shortname, r.longname, l.stmt, l.line, l.inpth, l.plabel, l.negating,
                   t.id as tag_id, t.tag, t.custom, t.abstract, t.datatype, t.iord, t.crdr, t.tlabel
            from picked p
            join fsn.report r on r.filing_id = p.id
            join fsn.line l on l.filing_id = r.filing_id and l.report = r.report
            join fsn.tag t on t.id = l.tag_id
            where r.menucat = 'S'
            order by r.report, l.line
            limit 3000
            """,
            list(params),
        )

    def filing_statement_lines(self, filing_id):
        """Every presented line of the filing's statements (menucat 'S'), presentation order, with tag facts."""
        return self._one(self._q_statement_lines(self._picked_filing(filing_id=filing_id)))

    def filing_values(self, filing_id, tag_ids):
        """The filing's own undimensioned values for the given tags (every period column it reports)."""
        if not tag_ids:
            return []
        return self.rows(
            f"""
            select {_VALUE_COLUMNS}
            from fsn.value v join fsn.dim dm on dm.id = v.dim_id
            where v.filing_id = %s and v.tag_id = any(%s) and dm.dimh = '0x00000000' and v.coreg = ''
            order by v.tag_id, v.ddate desc, v.qtrs, v.iprx
            limit 20000
            """,
            [int(filing_id), [int(t) for t in tag_ids]],
        )

    def _q_statement_values(self, picked):
        """filing_values for the tags of the picked filing's statement lines, in the same query (no second trip)."""
        cte, params = picked
        return Query(
            f"""
            with {cte},
            statement_tags as (
                select l.tag_id
                from picked p
                join fsn.report r on r.filing_id = p.id
                join fsn.line l on l.filing_id = r.filing_id and l.report = r.report
                join fsn.tag t on t.id = l.tag_id
                where r.menucat = 'S'
                order by r.report, l.line
                limit 3000
            )
            select {_VALUE_COLUMNS}
            from fsn.value v join fsn.dim dm on dm.id = v.dim_id
            where v.filing_id = (select id from picked) and v.tag_id in (select tag_id from statement_tags)
              and dm.dimh = '0x00000000' and v.coreg = ''
            order by v.tag_id, v.ddate desc, v.qtrs, v.iprx
            limit 20000
            """,
            list(params),
        )

    def _q_calc_parents(self, picked):
        cte, params = picked
        return Query(
            f"""
            with {cte}
            select pt.tag as parent_tag, ct.tag as child_tag, a.weight, a.grp, a.arc
            from picked p
            join fsn.calc_arc a on a.filing_id = p.id
            join fsn.tag pt on pt.id = a.parent_tag_id
            join fsn.tag ct on ct.id = a.child_tag_id
            order by a.grp, a.arc
            limit 5000
            """,
            list(params),
        )

    def filing_calc_parents(self, filing_id):
        return self._one(self._q_calc_parents(self._picked_filing(filing_id=filing_id)))

    def sec_filing_facts(self, company_id, accession):
        """SEC company-API values (core.fact) that the pipeline stored for this filing."""
        return self.rows(
            f"""
            select {_SEC_FACT_COLUMNS}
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

    def _q_picked_sec_facts(self, company_id, picked):
        cte, params = picked
        return Query(
            f"""
            with {cte}
            select {_SEC_FACT_COLUMNS}
            from picked pk
            join core.filing fl on fl.accession_number = pk.accession
            join core.fact f on f.filing_id = fl.id and f.company_id = %s
            join core.concept c on c.id = f.concept_id
            join core.period p on p.id = f.period_id
            join core.unit u on u.id = f.unit_id
            limit 20000
            """,
            list(params) + [int(company_id)],
        )

    def _q_picked(self, picked):
        cte, params = picked
        return Query(f"with {cte} select id as filing_id, accession from picked limit 1", list(params), _first)

    def _q_company_tag_map(self, company_id):
        return Query(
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

    def company_tag_map(self, company_id):
        return self._one(self._q_company_tag_map(company_id))

    def _filing_queries(self, company_id, picked):
        return [self._q_picked(picked), self._q_statement_lines(picked), self._q_statement_values(picked),
                self._q_calc_parents(picked), self._q_picked_sec_facts(company_id, picked)]

    @staticmethod
    def _filing_parts(results):
        picked, lines, values, calc_arcs, sec_facts = results
        return {"picked": picked, "lines": lines, "values": values, "calc_arcs": calc_arcs, "sec_facts": sec_facts}

    def filing_parts(self, company_id, filing_id):
        """Statement lines, their values, calc arcs and SEC facts of one filing: one round trip."""
        return self._filing_parts(self._fetch(self._filing_queries(company_id, self._picked_filing(filing_id=filing_id))))

    def company_page(self, company_id, accession=None, filings_limit=80):
        """Everything the company page's statements view reads, in one round trip: the company, its filing list, tag
        map and cells, and for the picked filing (requested accession, else latest annual, else latest; the SQL twin
        of filing_view.pick_filing) its statement lines, values, calc arcs and SEC facts.

        Returns {"company", "filings", "tag_map", "cells", "picked": {"filing_id", "accession"} | None, "lines",
        "values", "calc_arcs", "sec_facts"}; "company" is None when the id is unknown."""
        picked = self._picked_filing(company_id=company_id, accession=accession, limit=filings_limit)
        cells_q, proofs_q = self._q_cells(company_id), self._q_proofs(company_id)
        results = self._fetch([self._q_company(company_id), self._q_company_filings(company_id, filings_limit),
                               self._q_company_tag_map(company_id), cells_q, proofs_q]
                              + self._filing_queries(company_id, picked))
        company, filings, tag_map, cells, proofs = results[:5]
        out = {"company": company, "filings": filings, "tag_map": tag_map, "cells": _merge_cells(cells, proofs)}
        out.update(self._filing_parts(results[5:]))
        return out

    def company_overview(self, company_id, filings_limit=80):
        """The company, its filing list and every display cell with its newest proof: one round trip."""
        company, filings, cells, proofs = self._fetch([
            self._q_company(company_id), self._q_company_filings(company_id, filings_limit),
            self._q_cells(company_id), self._q_proofs(company_id)])
        return {"company": company, "filings": filings, "cells": _merge_cells(cells, proofs)}

    # ---- cells -----------------------------------------------------------------------------------------------
    def _q_cells(self, company_id, statement=None):
        params = [int(company_id)]
        statement_filter = ""
        if statement:
            statement_filter = "and cc.statement = %s"
            params.append(statement)
        return Query(
            f"""
            select d.company_id, d.data_point, d.period_end, d.grain, d.display, d.hide_class, d.evidence_accession,
                   case when d.hide_class is not null then d.evidence end as evidence, d.r_page, d.badge, cc.statement, sl.display_order, sl.display_label
            from analytics.cell_display_state d
            join analytics.canonical_concept cc on cc.name = d.data_point
            {_LINE_META}
            where d.company_id = %s {statement_filter}
            order by cc.statement, sl.display_order nulls last, d.data_point, d.grain, d.period_end
            limit 20000
            """,
            params,
        )

    def company_cells(self, company_id, statement=None):
        """Every display-state row of the company (served or not), merged with the newest proof of each cell.

        Two indexed per-company reads (one round trip) merged in Python (a per-cell lateral join is ~10x slower on the
        live DB)."""
        cells, proofs = self._fetch([self._q_cells(company_id, statement), self._q_proofs(company_id)])
        return _merge_cells(cells, proofs)

    def _q_proofs(self, company_id):
        cols = ", ".join("cp." + c if c != "pipeline_verdict" else "cp.verdict as pipeline_verdict"
                         for c in PROOF_COLUMNS if c not in ("proof_id", "proof_data_point"))
        return Query(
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
            _best_proofs,
        )

    def company_proofs(self, company_id):
        """Newest proof per display cell for one company, keyed (data_point, grain, period_end).

        One row per cell (distinct on), so the bound can never drop an older cell's proof. The exact data point name
        beats its `<dp>_resolved` twin, then the newest proof wins (same rule as `cell()` and analytics.shown_cell).
        Grains are FY and I: the only grains analytics.cell_display_state holds."""
        return self._one(self._q_proofs(company_id))

    def _q_cell(self, company_id, data_point, grain, period_end):
        return Query(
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
            _first,
        )

    def cell(self, company_id, data_point, grain, period_end):
        return self._one(self._q_cell(company_id, data_point, grain, period_end))

    def _q_cell_certificate(self, company_id, data_point, grain, period_end):
        return Query(
            """
            select evidence, result, certified_at, approver, invalidated_at, invalidated_reason
            from analytics.display_cell_certificate
            where company_id = %s and data_point = %s and grain = %s and period_end = %s
            order by certified_at desc, id desc
            limit 1
            """,
            [int(company_id), data_point, grain, period_end],
            _first,
        )

    def cell_certificate(self, company_id, data_point, grain, period_end):
        return self._one(self._q_cell_certificate(company_id, data_point, grain, period_end))

    @staticmethod
    def _q_neighbours(anchor, anchor_params, period_end, grain, window):
        """The statement lines around an anchor CTE `anchor (filing_id, report, line, stmt)`, with the filing's
        value for the period."""
        window = max(1, min(int(window), 15))
        qtrs = _grain_qtrs(grain)
        return Query(
            f"""
            with anchor as ({anchor})
            select l.line, l.plabel, t.tag, t.custom, l.negating, l.inpth, v.value, v.uom, v.dcml,
                   a.report, r.shortname, (l.line = a.line) as is_anchor
            from anchor a
            join fsn.line l on l.filing_id = a.filing_id and l.stmt = a.stmt and l.report = a.report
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
            list(anchor_params) + [window, window, period_end, qtrs],
            _neighbours,
        )

    def statement_neighbours(self, accession, fsn_stmt, fsn_line, tag, period_end, grain, window=5):
        """The filing's own statement lines around the cell's FSN position, with the filing's value for the period."""
        if not (accession and fsn_stmt and fsn_line is not None):
            return {"report": None, "lines": []}
        anchor = """
                select f.id as filing_id, l.report, l.line, l.stmt
                from fsn.filing f
                join fsn.line l on l.filing_id = f.id
                join fsn.tag t on t.id = l.tag_id
                where f.accession = %s and l.stmt = %s and l.line = %s and (%s::text is null or t.tag = %s::text)
                order by l.report
                limit 1
        """
        return self._one(self._q_neighbours(anchor, [accession, fsn_stmt, int(fsn_line), tag, tag], period_end, grain, window))

    def _q_cell_neighbours(self, company_id, data_point, grain, period_end, window=5):
        """statement_neighbours anchored on the cell's newest proof (the FSN position cell() returns), in SQL, so the
        cell screen needs no second round trip. Python twin: statement_neighbours(position_accession or
        shown_accession, fsn_stmt, fsn_line, position_tag, period_end, grain)."""
        anchor = """
                select f.id as filing_id, l.report, l.line, l.stmt
                from (
                    select cp.position_accession, cp.shown_accession, cp.fsn_stmt, cp.fsn_line, cp.position_tag
                    from analytics.cell_proof cp
                    where cp.company_id = %s
                      and cp.data_point_name in (%s::text, %s::text || '_resolved', case when %s::text = 'revenue' then 'revenue_sanity_resolved' end)
                      and cp.period_grain = %s and cp.period_end = %s and cp.basis = 'latest'
                    order by (cp.data_point_name = %s::text) desc, cp.proved_at desc, cp.id desc
                    limit 1
                ) p
                join fsn.filing f on f.accession = coalesce(nullif(p.position_accession, ''), p.shown_accession)
                join fsn.line l on l.filing_id = f.id and l.stmt = p.fsn_stmt and l.stmt <> '' and l.line = p.fsn_line
                join fsn.tag t on t.id = l.tag_id
                where p.position_tag is null or t.tag = p.position_tag
                order by l.report
                limit 1
        """
        params = [int(company_id), data_point, data_point, data_point, grain, period_end, data_point]
        return self._q_neighbours(anchor, params, period_end, grain, window)

    def _q_cell_table(self, company_id, data_point, grain, period_end, window=30):
        """The whole filing table (FSN report) the cell's value sits on, with the filing's undimensioned values.

        Which report: the cell's FSN position (statement face) when the proof has one, else the R page the display
        state points to (r_page, e.g. a note table R50.htm) in the evidence filing. The anchor line is the position
        line, else the line in that report whose tag is the served tag. Lines: the first 60 without an anchor, else the
        anchor +- window. One row per line; always at least one row (the lookup status) while the cell exists."""
        window = max(5, min(int(window), 40))
        qtrs = _grain_qtrs(grain)
        sql = f"""
            with cell as (
                select d.r_page, coalesce(nullif(d.evidence_accession, ''), p.shown_accession) as accession,
                       coalesce(nullif(p.position_accession, ''), p.shown_accession) as position_accession,
                       p.fsn_stmt, p.fsn_line, p.position_tag, p.shown_tag
                from analytics.cell_display_state d
                {_LATEST_PROOF}
                where d.company_id = %s and d.data_point = %s and d.grain = %s and d.period_end = %s
                limit 1
            ),
            positioned as (
                select f.id as filing_id, l.report, l.line as anchor_line, 'position'::text as source
                from cell c
                join fsn.filing f on f.accession = c.position_accession
                join fsn.line l on l.filing_id = f.id and l.stmt = c.fsn_stmt and l.stmt <> '' and l.line = c.fsn_line
                join fsn.tag t on t.id = l.tag_id
                where c.position_tag is null or t.tag = c.position_tag
                order by l.report
                limit 1
            ),
            by_r_page as (
                select f.id as filing_id, r.report,
                       (select min(l.line) from fsn.line l join fsn.tag t on t.id = l.tag_id
                        where l.filing_id = f.id and l.report = r.report and t.tag = c.shown_tag) as anchor_line,
                       'r_page'::text as source
                from cell c
                join fsn.filing f on f.accession = c.accession
                join fsn.report r on r.filing_id = f.id and r.report = substring(c.r_page from '^R([0-9]+)[.]htm$')::int
                where not exists (select 1 from positioned)
                limit 1
            ),
            target as (select * from positioned union all select * from by_r_page limit 1)
            select c.r_page, c.accession, exists (select 1 from fsn.filing f where f.accession = c.accession) as filing_in_fsn,
                   %s::int as qtrs, tg.source, tg.report, r.shortname, r.longname,
                   l.line, l.plabel, l.negating, t.tag, t.custom, t.abstract, t.datatype,
                   coalesce(l.line = tg.anchor_line, false) as is_anchor,
                   v.ddates, v.vals, v.uoms, v.dcmls
            from cell c
            left join target tg on true
            left join fsn.report r on r.filing_id = tg.filing_id and r.report = tg.report
            left join fsn.line l on l.filing_id = tg.filing_id and l.report = tg.report
                and ((tg.anchor_line is null and l.line <= 60) or l.line between tg.anchor_line - %s and tg.anchor_line + %s)
            left join fsn.tag t on t.id = l.tag_id
            left join lateral (
                select array_agg(x.ddate order by x.ddate desc) as ddates, array_agg(x.value order by x.ddate desc) as vals,
                       array_agg(x.uom order by x.ddate desc) as uoms, array_agg(x.dcml order by x.ddate desc) as dcmls
                from (
                    select distinct on (v.ddate) v.ddate, v.value, v.uom, v.dcml
                    from fsn.value v join fsn.dim dm on dm.id = v.dim_id
                    where v.filing_id = tg.filing_id and v.tag_id = l.tag_id and v.qtrs = %s
                      and dm.dimh = '0x00000000' and v.coreg = ''
                    order by v.ddate desc, v.iprx
                    limit 12
                ) x
            ) v on true
            order by l.line nulls first
            limit 100
            """
        return Query(sql, [int(company_id), data_point, grain, period_end, qtrs, window, window, qtrs],
                     _cell_table(period_end))

    def cell_table(self, company_id, data_point, grain, period_end):
        """The filing table the cell's value sits on (statement face or note table), see _q_cell_table / _cell_table."""
        return self._one(self._q_cell_table(company_id, data_point, grain, period_end))

    def cell_page(self, company_id, data_point, grain, period_end):
        """The cell screen's reads in one round trip: {"cell", "certificate", "neighbours", "table"}, or None when the
        cell has no display state (same values as cell(), cell_certificate(), statement_neighbours(), cell_table())."""
        cell, certificate, neighbours, table = self._fetch([
            self._q_cell(company_id, data_point, grain, period_end),
            self._q_cell_certificate(company_id, data_point, grain, period_end),
            self._q_cell_neighbours(company_id, data_point, grain, period_end),
            self._q_cell_table(company_id, data_point, grain, period_end),
        ])
        if cell is None:
            return None
        return {"cell": cell, "certificate": certificate, "neighbours": neighbours, "table": table}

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
