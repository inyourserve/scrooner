"""Population audit (launch item 3): an independent stratified random sample of SHOWN_VALUE cells across every company
with display state, checked against the filing's own facts, giving a measured error rate with a 95% upper bound.

Method (CERTIFICATION-METHOD-2026-11-16.md, "Automated draw checker" and the 2026-11-29 cohort amendment):
- Frame: every analytics.cell_display_state row with display = SHOWN_VALUE and a recorded value. Shown rows without a
  value (written before the badge columns) are counted as a frame gap, never drawn.
- Strata: rank band (universe_5000.csv: 1-100, 101-1000, 1001 to the list's last rank, else unranked) x registry statement x badge class
  (as_printed / combined / derived, from the badge prefix as display_cert.badge_class reads it).
- Allocation: display_cert.allocate (one per non-empty stratum, the rest proportional by largest remainder), so the
  pooled sample is close to self-weighting; a stratum-weighted rate is reported beside the pooled one.
- Draw: random.Random(seed) over each stratum's cells sorted by key, in stratum-name order. The seed and the frame's
  sha256 are recorded, so anyone with the same frame redraws the same cells.
- Check: draw_check.check_cell through display_cert.auto_check, per company, on the cited filing's fsn.* facts. The
  served value is cell_display_state.value; the claim (the cell's tag, and a derived cell's parts) comes from the
  canonical_fact row it shows, exactly as the coverage export states it. The checker still ignores the claim's tag for
  an as-printed cell and finds the fact through its own element families.
- Outcomes: AUTO_MATCH, AUTO_MISMATCH (counted as an error), NEEDS_READ (counted separately, never a match).
- Reads: a filing read (column read_verdict of the cells CSV, MATCH or MISMATCH) replaces the machine outcome.
- Bound: one-sided 95% Clopper-Pearson (display_cert.clopper_pearson_upper) and Wilson, per stratum and pooled,
  against the 1.5% bar of the 2026-11-29 cohort amendment. Until a NEEDS_READ cell is read it counts in n AND as a
  possible error: that bound (upper_bound) is the one compared with the bar. The observed rate and its bound over the
  read (matched or mismatched) cells alone are reported beside it and never decide anything.
Read-only: SELECTs only, own statement_timeout per read.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
import secrets
import threading
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from scrooner_pipeline.certification import derived_complete as dcomp
from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.orchestrator import cohort

AUDIT_VERSION = "population_audit@2"  # @2: core.fact parts (completeness-checked), company stratum, shards
BAR_UPPER_95 = (
    0.015  # cohort amendment 2026-11-29: pooled 95% upper error bound <= 1.5%
)
Z_95_ONE_SIDED = 1.6448536269514722
BANDS: tuple[tuple[int, int, str], ...] = (
    (1, 100, "r0001-0100"),
    (101, 1000, "r0101-1000"),
)
UNRANKED = "unranked"

# The frame and its gap (SHOWN_VALUE rows with no recorded value) come from ONE sequential pass. A separate gap count
# was a second read of the whole table (~690 MB) and timed out at 600 s under load 2026-12-25; no index covers it.
# A gap row carries only its company (null data_point), to keep the transfer small.
FRAME_SQL = """
select company_id, case when value is not null then data_point end, case when value is not null then period_end::text end,
       case when value is not null then grain end, case when value is not null then coalesce(badge, '') end
from analytics.cell_display_state
where display = 'SHOWN_VALUE'
"""


def split_frame(rows: Iterable[Sequence]) -> tuple[list[Sequence], int, int]:
    """FRAME_SQL rows -> (rows with a value, gap cells, companies holding a gap)."""
    kept: list[Sequence] = []
    gap = 0
    gap_companies: set[int] = set()
    for r in rows:
        if r[1] is None:
            gap += 1
            gap_companies.add(int(r[0]))
        else:
            kept.append(r)
    return kept, gap, len(gap_companies)


# the drawn cells' served value, cited filing and the claim of the canonical_fact row they show
DETAIL_SQL = """
with k(cid, dp, pe, g) as (
  select * from unnest(%(cid)s::bigint[], %(dp)s::text[], %(pe)s::date[], %(g)s::text[]))
select s.company_id, s.data_point, s.period_end::text, s.grain, s.value::text, coalesce(s.evidence_accession, ''),
       coalesce(s.r_page, ''), coalesce(s.badge, ''),
       (select coalesce(string_agg(ct.tag, ',' order by f.id), '') from core.fact f join core.concept ct on ct.id = f.concept_id
         where f.id = any(cf.source_fact_ids)),
       (select coalesce(json_agg(json_build_array(t.tag, coalesce(d.segments, ''), v.value::text, fl.accession)
                                 order by v.id), '[]'::json)
          from fsn.value v join fsn.tag t on t.id = v.tag_id join fsn.dim d on d.id = v.dim_id
          join fsn.filing fl on fl.id = v.filing_id where v.id = any(cf.source_value_ids)),
       coalesce(s.evidence, ''),
       (select coalesce(json_agg(json_build_array(ct.tag, '', f.value::text, fi.accession_number, p.end_date::text)
                                 order by f.id), '[]'::json)
          from core.fact f join core.concept ct on ct.id = f.concept_id join core.filing fi on fi.id = f.filing_id
          join core.period p on p.id = f.period_id where f.id = any(cf.source_fact_ids))
from k join analytics.cell_display_state s
  on s.company_id = k.cid and s.data_point = k.dp and s.period_end = k.pe and s.grain = k.g
left join analytics.canonical_fact cf on cf.id = s.canonical_fact_id
"""


def rank_band(rank: int | None, bound: int | None = None) -> str:
    """`bound` is the rank source's last rank (cohort.rank_bound, read when not given): the last band ends there."""
    if rank is not None:
        bound = cohort.rank_bound() if bound is None else bound
        for lo, hi, name in (*BANDS, (1001, bound, f"r1001-{bound:04d}")):
            if lo <= rank <= hi:
                return name
    return UNRANKED


def badge_class_of(badge: str | None) -> str:
    """display_cert.badge_class's reading of the badge: derived:, combined:, else as_printed."""
    b = badge or ""
    if b.startswith("derived:"):
        return "derived"
    if b.startswith("combined:"):
        return "combined"
    return "as_printed"


@dataclass(frozen=True, order=True)
class FrameKey:
    company_id: int
    data_point: str
    period_end: str
    grain: str
    band: str
    statement: str
    bclass: str

    @property
    def stratum(self) -> str:
        return f"{self.band}|{self.statement}|{self.grain}|{self.bclass}"


def build_frame(
    rows: Iterable[Sequence],
    ranks: Mapping[int, int],
    statements: Mapping[str, str],
) -> list[FrameKey]:
    """FRAME_SQL rows (company_id, data_point, period_end, grain, badge) -> sorted frame keys."""
    bound = cohort.rank_bound()  # once: the rank source is a file read
    return sorted(
        FrameKey(
            int(cid),
            dp,
            str(pe)[:10],
            g,
            rank_band(ranks.get(int(cid)), bound),
            statements.get(dp, "other"),
            badge_class_of(b),
        )
        for cid, dp, pe, g, b in rows
    )


def frame_sha256(frame: Sequence[FrameKey]) -> str:
    h = hashlib.sha256()
    for k in sorted(frame):
        h.update(
            f"{k.company_id}|{k.data_point}|{k.period_end}|{k.grain}|{k.stratum}\n".encode()
        )
    return h.hexdigest()


def stratum_sizes(frame: Iterable[FrameKey]) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for k in frame:
        out[k.stratum] += 1
    return dict(out)


def draw_stratum(k: FrameKey, cover_company: bool = False) -> str:
    """The allocation stratum. With cover_company the company joins it (band|statement|company), so allocate's one
    cell per stratum first gives every company x statement family a drawn cell (the 2026-11-29 amendment's second
    condition) when n is at least the number of such pairs; the badge class then only reports, never allocates."""
    return f"{k.band}|{k.statement}|{k.company_id}" if cover_company else k.stratum


def coverage_pairs(frame: Iterable[FrameKey]) -> int:
    """Company x statement-family pairs with a shown cell: the smallest n a cover_company draw needs."""
    return len({(k.company_id, k.statement) for k in frame})


def draw_frame(
    frame: Sequence[FrameKey], n: int, seed: str, cover_company: bool = False
) -> list[FrameKey]:
    """Seeded stratified draw of min(n, frame) keys: display_cert.allocate per stratum, random.Random(seed) sampling
    each stratum's sorted keys in stratum-name order. Same frame + n + seed -> same draw, whatever the input order."""
    by: dict[str, list[FrameKey]] = defaultdict(list)
    for k in frame:
        by[draw_stratum(k, cover_company)].append(k)
    sizes = {s: len(v) for s, v in by.items()}
    # each grain (FY, I, Q) in proportion with a minimum; the cover_company condition keeps its own strata
    alloc = (
        dc.allocate(sizes, n)
        if cover_company
        else dc.allocate_by_grain(sizes, n, lambda s: s.split("|")[2])
    )
    rng = random.Random(seed)
    out: list[FrameKey] = []
    for s in sorted(by):
        out += rng.sample(sorted(by[s]), alloc.get(s, 0))
    return out


def parse_shard(spec: str | None) -> tuple[int, int]:
    """'i/n' (1-based) -> (i, n); None -> (1, 1)."""
    if not spec:
        return 1, 1
    a, _, b = spec.partition("/")
    i, n = int(a), int(b)
    if not 1 <= i <= n or n > 4:
        raise ValueError(f"--shard must be i/n with 1 <= i <= n <= 4, got {spec!r}")
    return i, n


def in_shard(company_id: int, shard: tuple[int, int]) -> bool:
    """Shards partition the DRAW by company (company_id modulo n), so a company's cells are checked in one shard."""
    i, n = shard
    return company_id % n == i - 1


def shard_draw(drawn: Sequence[FrameKey], shard: tuple[int, int]) -> list[FrameKey]:
    return [k for k in drawn if in_shard(k.company_id, shard)]


def uncovered_pairs(
    frame: Iterable[FrameKey], drawn: Iterable[FrameKey]
) -> list[tuple[int, str]]:
    """Company x statement pairs with a shown cell in the frame and no drawn cell (empty for a covering draw)."""
    have = {(k.company_id, k.statement) for k in drawn}
    return sorted({(k.company_id, k.statement) for k in frame} - have)


# ---------------------------------------------------------------- checkpoint
class Checkpoint:
    """Per-company results of one shard, appended as each company finishes (JSON lines: a header naming the draw,
    then one line per company), so a wall-cap hit or a crash keeps the finished work and a rerun resumes. A file of
    another draw (seed, n, frame, checker, shard) is refused; a line cut off by a kill is dropped."""

    def __init__(self, path: Path, meta: Mapping[str, object]):
        self.path = path
        self.done: dict[int, list[dict]] = {}
        self._lock = threading.Lock()
        head = json.dumps({"meta": dict(meta)}, sort_keys=True)
        lines = path.read_text().split("\n") if path.exists() else []
        # the last element is "" after a complete line, else the cut-off tail: never read it
        lines = lines[:-1]
        if lines:
            if lines[0] != head:
                raise ValueError(
                    f"{path} is a checkpoint of another draw; delete it to start over.\n  file: {lines[0]}\n  run:  {head}"
                )
            for ln in lines[1:]:
                rec = json.loads(ln)
                self.done[int(rec["company_id"])] = rec["rows"]
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text("".join(f"{ln}\n" for ln in lines or [head]))
        tmp.replace(path)

    def add(self, company_id: int, rows: list[dict]) -> None:
        line = json.dumps({"company_id": company_id, "rows": rows})
        with self._lock:
            with open(self.path, "a") as fh:
                fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self.done[company_id] = rows

    def remove(self) -> None:
        self.path.unlink(missing_ok=True)


# ---------------------------------------------------------------- bounds
def clopper_pearson_upper(k: int, n: int, alpha: float = 0.05) -> float:
    """One-sided exact upper bound (display_cert's own implementation)."""
    return dc.clopper_pearson_upper(k, n, alpha)


def wilson_upper(k: int, n: int, z: float = Z_95_ONE_SIDED) -> float:
    """One-sided Wilson score upper bound (z = 1.645 for 95%)."""
    if n <= 0:
        return 1.0
    p = k / n
    den = 1 + z * z / n
    centre = p + z * z / (2 * n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return min(1.0, (centre + half) / den)


@dataclass
class Tally:
    name: str
    population: int = 0
    drawn: int = 0
    match: int = 0
    mismatch: int = 0
    needs_read: int = 0

    @property
    def decided(self) -> int:
        return self.match + self.mismatch

    @property
    def rate(self) -> float | None:
        return self.mismatch / self.decided if self.decided else None

    @property
    def read_cells_upper_cp(self) -> float:
        """Bound over the read cells only: excludes every unread cell, so never the reported bound."""
        return clopper_pearson_upper(self.mismatch, self.decided)

    @property
    def upper_bound(self) -> float:
        """THE bound: every drawn cell in n, every unread one a possible error."""
        return clopper_pearson_upper(self.mismatch + self.needs_read, self.drawn)

    @property
    def upper_bound_wilson(self) -> float:
        return wilson_upper(self.mismatch + self.needs_read, self.drawn)

    @property
    def over_bar(self) -> bool:
        return self.upper_bound > BAR_UPPER_95

    def add(self, outcome: str) -> None:
        self.drawn += 1
        if outcome == dck.AUTO_MATCH:
            self.match += 1
        elif outcome == dck.AUTO_MISMATCH:
            self.mismatch += 1
        else:
            self.needs_read += 1


def tally(
    results: Iterable[tuple[str, str]], population: Mapping[str, int]
) -> tuple[list[Tally], Tally]:
    """(stratum, outcome) pairs -> per-stratum tallies (every stratum of the frame, drawn or not) and the pooled one."""
    by = {s: Tally(s, population=population[s]) for s in sorted(population)}
    pooled = Tally("pooled", population=sum(population.values()))
    for s, outcome in results:
        by.setdefault(s, Tally(s)).add(outcome)
        pooled.add(outcome)
    return list(by.values()), pooled


def effective_outcome(outcome: str, read_verdict: str = "") -> str:
    """A filing read (MATCH or MISMATCH) replaces the machine outcome; any other verdict leaves the cell as it was."""
    v = (read_verdict or "").strip().upper()
    if v == "MATCH":
        return dck.AUTO_MATCH
    if v == "MISMATCH":
        return dck.AUTO_MISMATCH
    return outcome


def score_cells(rows: Iterable[Mapping[str, str]]) -> tuple[list[Tally], Tally]:
    """Re-score a cells CSV (columns stratum, outcome, optionally read_verdict) once reads are filled in. The file
    holds the draw, not the frame, so populations are 0."""
    res = [
        (r["stratum"], effective_outcome(r["outcome"], r.get("read_verdict") or ""))
        for r in rows
    ]
    return tally(res, {s: 0 for s, _ in res})


def weighted_rate(tallies: Iterable[Tally]) -> float | None:
    """Stratum-weighted mismatch rate: sum over decided strata of population share x stratum rate."""
    ts = [t for t in tallies if t.rate is not None]
    tot = sum(t.population for t in ts)
    if not tot:
        return None
    return sum(t.population / tot * (t.rate or 0.0) for t in ts)


def by_grain(tallies: Iterable[Tally]) -> list[Tally]:
    """Merge stratum tallies (band|statement|grain|badge) by grain: FY, I, Q."""
    out: dict[str, Tally] = {}
    for t in tallies:
        parts = t.name.split("|")
        key = parts[2] if len(parts) == 4 else "unknown"
        a = out.setdefault(key, Tally(key))
        a.population += t.population
        a.drawn += t.drawn
        a.match += t.match
        a.mismatch += t.mismatch
        a.needs_read += t.needs_read
    return [out[k] for k in sorted(out)]


def roll_up(tallies: Iterable[Tally], level: int) -> list[Tally]:
    """Merge stratum tallies by the first `level` parts of their name (1 = band, 2 = band|statement), or by part
    `-1` alone (badge class) when level is 0."""
    out: dict[str, Tally] = {}
    for t in tallies:
        parts = t.name.split("|")
        key = parts[-1] if level == 0 else "|".join(parts[:level])
        a = out.setdefault(key, Tally(key))
        a.population += t.population
        a.drawn += t.drawn
        a.match += t.match
        a.mismatch += t.mismatch
        a.needs_read += t.needs_read
    return [out[k] for k in sorted(out)]


# ---------------------------------------------------------------- cells
def derived_parts(
    sources: Sequence[Sequence], shown: Decimal, r_page: str
) -> tuple[dc.Part, ...]:
    """A derived cell's parts from its canonical_fact source values ([tag, segments, value, accession]): stated only
    when every source sits in one filing and their plain sum is the shown value (a pure-sum claim); otherwise () and
    the checker falls back to the registry identity over the filing's facts (or NEEDS_READ)."""
    if len(sources) < 2:
        return ()
    accs = {str(s[3]) for s in sources}
    vals = [Decimal(str(s[2])) for s in sources if s[2] is not None]
    if len(accs) != 1 or len(vals) != len(sources) or sum(vals) != shown:
        return ()
    return tuple(
        dc.Part(
            str(s[0]),
            dc.norm_dims(str(s[1] or "")),
            Decimal(str(s[2])),
            str(s[3]),
            r_page,
        )
        for s in sources
    )


def fact_parts(
    facts: Sequence[Sequence],
    shown: Decimal,
    r_page: str,
    accession: str,
    period_end: str,
) -> tuple[dc.Part, ...]:
    """A derived cell's parts from its core.fact sources ([tag, '', value, accession, period end]), matched to the cited
    filing by accession + period + tag: every fact sits in the cited accession, ends within 7 days of the cell's period,
    and the plain sum is the shown value. () otherwise (the checker then reads the filing's identity or NEEDS_READ)."""
    if len(facts) < 2 or not accession:
        return ()
    for f in facts:
        if str(f[3]) != accession or f[2] is None or f[4] is None:
            return ()
        if (
            abs(
                (
                    date.fromisoformat(str(f[4])[:10]) - date.fromisoformat(period_end)
                ).days
            )
            > 7
        ):
            return ()
    return derived_parts(facts, shown, r_page)


def to_cell(row: Sequence) -> dc.Cell:
    """DETAIL_SQL row -> the certifier's Cell. fiscal_year is a label only: the period end's year, or the whole period
    end for a quarter cell (four quarters of one year are four cells). A derived quarter's parts are the inputs its
    display state records (evidence "parts: ..."). Any other derived cell's parts: its fsn.value sources when they sum to
    the shown value, else (only for a role derived_complete judges, with a formula that subtracts nothing) its core.fact
    sources matched to the cited filing."""
    _cid, dp, pe, g, value, acc, r_page, badge, fact_tags, value_src = row[:10]
    evidence = str(row[10] or "") if len(row) > 10 else ""
    fact_src = list(row[11] or []) if len(row) > 11 else []
    shown = Decimal(str(value))
    pe = str(pe)[:10]
    srcs = list(value_src or [])
    tags = [t for t in (fact_tags or "").split(",") if t] + [str(s[0]) for s in srcs]
    rp = dc._rpage(r_page)
    grain = "Q" if g == "Q" else ""
    parts: tuple[dc.Part, ...] = ()
    if grain and badge.startswith("derived:"):
        parts = (
            dc.parse_quarter_parts(evidence) if evidence.startswith("parts:") else ()
        )
    elif badge.startswith("derived:"):
        parts = derived_parts(srcs, shown, rp)
        if (
            not parts
            and dcomp.role_of(dp, badge) is not None
            and not dcomp.formula_has_minus(badge)
        ):
            parts = fact_parts(fact_src, shown, rp, acc, pe)
    return dc.Cell(
        data_point=dp,
        fiscal_year=pe if grain else pe[:4],
        period_end=pe,
        display=dc.SHOWN,
        value=shown,
        accession=acc,
        r_page=rp,
        tag=tags[0] if tags else "",
        parts=parts,
        badge=badge or None,
        grain=grain,
    )


# ---------------------------------------------------------------- causes
def cause_of(a: dck.AutoCheck, shown: Decimal) -> str:
    """A first root-cause class of an AUTO_MISMATCH from the shown and filing values and the checker's method."""
    f = a.filing_value
    if a.method in ("parts", "identity") or "sum" in a.detail or "formula" in a.detail:
        return "derivation (parts, sum or shape)"
    if a.method == "per_share":
        return "implausible per-share value"
    if a.method == "sign" or (f is not None and f != 0 and shown == -f):
        return "sign (polarity)"
    if "rounded" in a.detail:
        return "rounded duplicate chosen"
    if f is not None and f != 0 and shown != 0:
        r = abs(shown / f)
        for m in (
            Decimal(1000),
            Decimal(1000000),
            Decimal("0.001"),
            Decimal("0.000001"),
        ):
            if abs(r - m) / m < Decimal("0.01"):
                return "scale (x1000 or x1e6)"
    if a.method == "label":
        return "combined line differs from printed label"
    if re.search(r"more than one filing", a.detail):
        return "parts from more than one filing"
    return "different element or period (value differs)"


def group_causes(items: Iterable[tuple[str, str]]) -> list[tuple[str, int]]:
    """(cause, anything) -> [(cause, count)] most frequent first."""
    n: dict[str, int] = defaultdict(int)
    for cause, _ in items:
        n[cause] += 1
    return sorted(n.items(), key=lambda kv: (-kv[1], kv[0]))


# ---------------------------------------------------------------- recheck of an audit's wrong cells, and re-draws
STILL_SERVED = "STILL_SERVED"  # the page serves the value the audit read as wrong
CHANGED = "CHANGED"  # the page serves another value (not thereby proven right)
NOT_SHOWN = "NOT_SHOWN"  # the page serves no number for the cell
RECHECK_STATUSES = (STILL_SERVED, CHANGED, NOT_SHOWN)

# what the company page serves (common/display_gate.page_cells_ctes): a number only from analytics.shown_cell, and only
# for a cell whose display state is SHOWN_VALUE
SERVED_SQL = """
with k(cid, dp, pe, g) as (
  select * from unnest(%(cid)s::bigint[], %(dp)s::text[], %(pe)s::date[], %(g)s::text[]))
select k.cid, k.dp, k.pe::text, k.g, s.value::text
from k
join analytics.cell_display_state d
  on d.company_id = k.cid and d.data_point = k.dp and d.period_end = k.pe and d.grain = k.g and d.display = 'SHOWN_VALUE'
join analytics.shown_cell s
  on s.company_id = d.company_id and s.data_point = d.data_point and s.period_end = d.period_end and s.grain = d.grain
where d.company_id = any(%(cid)s::bigint[])
"""
_SEED_LINE = re.compile(r"^- Seed: `([^`]+)`", re.MULTILINE)


def wrong_cells(rows: Iterable[Mapping[str, str]]) -> list[Mapping[str, str]]:
    """The cells of an audit cells CSV that count as wrong (a filing read replaces the machine outcome)."""
    return [
        r
        for r in rows
        if effective_outcome(r["outcome"], r.get("read_verdict") or "")
        == dck.AUTO_MISMATCH
    ]


def cell_key(r: Mapping[str, str]) -> tuple[int, str, str, str]:
    return (int(r["company_id"]), r["data_point"], r["period_end"][:10], r["grain"])


def recheck_status(
    wrong: Sequence[Mapping[str, str]],
    served: Mapping[tuple[int, str, str, str], Decimal],
) -> list[dict[str, str]]:
    """Per wrong cell of an audit: is the value it read as wrong still served?"""
    out = []
    for r in wrong:
        now = served.get(cell_key(r))
        status = (
            NOT_SHOWN
            if now is None
            else STILL_SERVED
            if now == Decimal(r["shown_value"])
            else CHANGED
        )
        filed = r.get("filing_value") or ""
        out.append(
            {
                "status": status,
                "ticker": r.get("ticker", ""),
                "company_id": r["company_id"],
                "data_point": r["data_point"],
                "period_end": r["period_end"],
                "grain": r["grain"],
                "wrong_value": r["shown_value"],
                "served_now": "" if now is None else str(now),
                "audit_filing_value": filed,
                "served_equals_audit_filing_value": "yes"
                if now is not None and filed and abs(now) == abs(Decimal(filed))
                else "",
            }
        )
    return out


def previous_seeds(dirs: Iterable[Path]) -> set[str]:
    """Every seed an earlier population-audit report records in these directories."""
    return {
        s
        for d in dirs
        for f in sorted(Path(d).glob("population-audit-*.md"))
        for s in _SEED_LINE.findall(f.read_text())
    }


def redraw_seed(seed: str | None, previous: set[str], date: str) -> str:
    """The seed of a re-draw: a new random one, or the given one when no earlier draw used it. Refuses when no earlier
    draw is found (the check would prove nothing)."""
    if not previous:
        raise ValueError(
            "no earlier population-audit report with a seed found: cannot tell a fresh seed from a reused one"
        )
    if seed is None:
        seed = f"population-audit-redraw-{date}-{secrets.token_hex(8)}"
    if seed in previous:
        raise ValueError(
            f"seed {seed!r} was used by an earlier draw: a re-draw needs a new one"
        )
    return seed
