"""Which annual filings belong to a resolver company NOW. A filing-ownership change (onboarding/history_reassign, e.g. Dow's
filings leaving DD) moves no date and no rules release, so without this a resolver file keeps serving another company's
filings and an extract built before the move would bring them back. Membership is the extract's own rule (tools/extract.sql):
the company's own cik outside 'exclude' windows, plus its 'predecessor' cik inside their windows. Read-only."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

FILINGS_SQL = """select cik, accession, to_char(period, 'YYYY-MM-DD') from fsn.filing
where form in ('10-K', '20-F', '40-F') and period >= '2014-06-01'"""
HISTORY_SQL = """select co.cik, h.source_cik, h.relation, h.valid_from::text, h.valid_to::text
from core.company_history_source h join core.company co on co.id = h.company_id"""
# When each company's store rows were last (re)loaded. fsn.filing has no load column, so the loader's own run record is
# the clock; it counts every filing of that load (conservative). A run that wrote no line and no value changed nothing; an
# unfinished run of the last day may still be writing.
LOADS_SQL = """select c, max(coalesce(r.finished_at,
    case when r.started_at > now() - interval '1 day' then now() else r.started_at end))
from analytics.rule_run r cross join lateral unnest(r.ciks) c
where r.rule_id = 'fsn.store_load@1' and r.mode = 'apply'
  and not (r.finished_at is not null and r.stats->>'value' = '0' and r.stats->>'line' = '0')
group by c"""
# the accession column of a resolver row (a whole field; accessions quoted inside notes are not between two commas)
ACCESSION_RE = re.compile(rb",(\d{10}-\d{2}-\d{6}),")


class Ownership:
    def __init__(self, filings, history, loads=()):
        """filings: (cik, accession, period); history: (company cik, source cik, relation, from, to);
        loads: (cik, time of its latest load)."""
        self.loaded: dict[str, datetime] = dict(loads)
        self.by_cik: dict[str, dict[str, str]] = {}
        self.owner: dict[str, str] = {}
        for cik, acc, period in filings:
            self.by_cik.setdefault(cik, {})[acc] = period or ""
            self.owner[acc] = cik
        self.history: dict[str, list[tuple]] = {}
        for cik, src, rel, start, end in history:
            self.history.setdefault(cik, []).append((src, rel, start, end))

    def members(self, cik: str) -> dict[str, str]:
        """accession -> period of the annual filings that are this company's."""
        rules = self.history.get(cik, [])
        out = {
            a: p
            for a, p in self.by_cik.get(cik, {}).items()
            if not any(r == "exclude" and f <= p <= t for _, r, f, t in rules)
        }
        for src, rel, start, end in rules:
            if rel == "predecessor":
                for a, p in self.by_cik.get(src, {}).items():
                    if start <= p <= end:
                        out[a] = p
        return out

    def not_theirs(self, cik: str, cited) -> set[str]:
        """Cited accessions that are annual filings of the store but no longer this company's."""
        mine = self.members(cik)
        return {a for a in cited if a in self.owner and a not in mine}

    def stale_extract(
        self, cik: str, extract: dict[str, str], made_at: datetime | None
    ) -> str | None:
        """Why an extract (accession -> period of this company, read at made_at) may not be used today, or None. It must
        be younger than the latest load of the company and of every cik it takes filings from, hold no filing that left,
        and hold every member filing, except a second filing of a period it already holds (the extract drops those)."""
        if made_at is None:
            return "has no known creation time"
        sources = [cik] + [
            s for s, r, _, _ in self.history.get(cik, []) if r == "predecessor"
        ]
        if any(c in self.loaded and self.loaded[c] >= made_at for c in sources):
            return "is older than the latest load of the company"
        if self.not_theirs(cik, extract):
            return "holds a filing that is no longer the company's"
        if not extract:
            return "holds no filing of the company"
        periods = set(extract.values())
        if any(
            a not in extract and p not in periods for a, p in self.members(cik).items()
        ):
            return "misses a filing of the company"
        return None


def load(conn) -> Ownership:
    """The store as it is now; empty on a database without it (nothing has moved there). The caller's statement_timeout
    is restored (the planner keeps using its connection)."""
    tables = ("fsn.filing", "core.company", "core.company_history_source")
    if any(
        conn.execute("select to_regclass(%s)", (t,)).fetchone()[0] is None
        for t in tables
    ):
        return Ownership([], [])
    runs = conn.execute("select to_regclass('analytics.rule_run')").fetchone()[0]
    prev = conn.execute("select current_setting('statement_timeout')").fetchone()[0]
    conn.execute("select set_config('statement_timeout', %s, false)", ("60s",))
    try:
        return Ownership(
            conn.execute(FILINGS_SQL).fetchall(),
            conn.execute(HISTORY_SQL).fetchall(),
            conn.execute(LOADS_SQL).fetchall() if runs else [],
        )
    finally:
        # after a failed query the transaction is aborted and the setting goes with its rollback
        if getattr(getattr(conn, "info", None), "transaction_status", 0) != 3:
            conn.execute("select set_config('statement_timeout', %s, false)", (prev,))


def cited(path: Path) -> set[str]:
    """The accessions a resolver file cites."""
    return {a.decode() for a in ACCESSION_RE.findall(path.read_bytes())}


def moved(own: Ownership, files: dict[str, tuple[str, Path]]) -> list[str]:
    """files: ticker -> (cik, resolver file). The tickers to resolve again after an ownership change: every file citing a
    filing that is no longer its company's, and the file of the company that now owns it."""
    by_cik = {cik: t for t, (cik, _) in files.items()}
    out: dict[str, None] = {}
    for ticker, (cik, path) in sorted(files.items()):
        for acc in sorted(own.not_theirs(cik, cited(path))):
            out[ticker] = None
            owner = own.owner[acc]
            gainers = [owner] + [
                c
                for c, rules in own.history.items()
                if any(s == owner and r == "predecessor" for s, r, _, _ in rules)
            ]
            for c in gainers:
                if c in by_cik and acc in own.members(c):
                    out[by_cik[c]] = None
    return list(out)
