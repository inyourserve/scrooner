"""Cell scoreboard: how much of the display grid is verified, and what is left, grouped.

Source: analytics.cell_display_state, the six-stage pipeline's one state per cell (data-team/PIPELINE.md, stage 4):
  SHOWN_VALUE              a value proven against the filing (what the website shows)   -> verified
  HIDDEN_ROW, HIDDEN_YEAR  not shown, with an evidenced reason                          -> resolved
  OPEN                     neither proven nor evidenced yet                             -> remaining
  OUT                      outside the company's template                               -> not in scope
100% means no OPEN cell. Counts are exact; percentages are Decimal, rounded half-up to one place.

The table is about 1 GB, and one roll-up scan took 1 to 3 minutes on the live database (2026-12-26), so no page
request ever runs it. `python manage.py refresh_cell_scoreboard` runs the scan as a job and stores the compact result
as an operations.CellScoreboardSnapshot in Django's own database; the page reads the newest snapshot.
"""

from __future__ import annotations

import re
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal

from django.db import connections, transaction

STATEMENT_TIMEOUT_MS = 10 * 60 * 1000  # a job, not a request; the pooler default (2 min) is too short for this scan
WORK_MEM = "256MB"  # the database default (5MB) makes the roll-up spill to disk
TOP_N = 25
HISTORY_ROWS = 30

GRAIN_LABELS = {"FY": "Annual (FY)", "Q": "Quarter (Q)", "I": "Balance-sheet date (I)"}
BANDS = (("100% done", 100), ("90 to 99.9%", 90), ("75 to 89.9%", 75), ("50 to 74.9%", 50), ("Below 50%", 0))

# One scan of cell_display_state, rolled up five ways in the database. No count(distinct) and no regular expression
# runs in SQL: both pushed this past the statement timeout on the live table (2026-12-26). `reason` is the text before
# the first colon of an OPEN cell's evidence (the resolver and proof write "<cause>: <cell detail>"); normalize_reason
# then folds the same cause on different cells into one group.
SCOREBOARD_SQL = """
with rolled as (
    select case when grouping(company_id) = 0 then 'company' when grouping(grain) = 0 then 'grain'
                when grouping(data_point) = 0 then 'data_point' when grouping(reason) = 0 then 'reason'
                else 'total' end as kind,
           coalesce(company_id::text, grain, data_point, reason) as key,
           count(*) filter (where display = 'SHOWN_VALUE') as shown,
           count(*) filter (where display in ('HIDDEN_ROW', 'HIDDEN_YEAR')) as hidden,
           count(*) filter (where display = 'OPEN') as open,
           max(updated_at) as updated_at
    from (
        select company_id, grain, data_point, display, updated_at,
               case when display = 'OPEN'
                    then left(split_part(coalesce(nullif(btrim(evidence), ''), 'no reason recorded'), ':', 1), 160) end as reason
        from analytics.cell_display_state
        where display in ('SHOWN_VALUE', 'HIDDEN_ROW', 'HIDDEN_YEAR', 'OPEN')
    ) cells
    group by grouping sets ((), (company_id), (grain), (data_point), (reason))
)
select r.kind, r.key, r.shown, r.hidden, r.open, r.updated_at,
       c.primary_ticker as ticker, coalesce(c.display_name, c.company_name) as name
from rolled r
left join core.company c on r.kind = 'company' and c.id::text = r.key
where r.kind <> 'reason' or r.key is not null
"""

_NUMBER = re.compile(r"-?\d[\d,.\-]*")
_LINE_NAME = re.compile(r"\b[a-z]+(?:_[a-z]+)*\b")
_TAG_NAME = re.compile(r"\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b")


def normalize_reason(text: str, line_names: frozenset[str] = frozenset()) -> str:
    """Numbers, data-point names (`line_names`, with or without the proof's `_resolved` suffix) and XBRL tag names
    become #, <line> and <Tag>, so one cause is one group. Any other snake_case word is a reason code and is kept."""
    text = _NUMBER.sub("#", text or "no reason recorded")
    text = _LINE_NAME.sub(lambda m: "<line>" if m.group().removesuffix("_resolved") in line_names else m.group(), text)
    return _TAG_NAME.sub("<Tag>", text)[:120].strip()


def pct(part: int, whole: int) -> Decimal | None:
    if not whole:
        return None
    return (Decimal(part) * 100 / Decimal(whole)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def _row(key: str, shown: int, hidden: int, open_: int, **extra) -> dict:
    scope = shown + hidden + open_
    done = shown + hidden
    return {"key": key, "label": key, "scope": scope, "shown": shown, "hidden": hidden, "done": done, "open": open_,
            "done_pct": pct(done, scope), "shown_pct": pct(shown, scope), "hidden_pct": pct(hidden, scope),
            "open_pct": pct(open_, scope), **extra}


def _rest(items: list[dict], remaining: int) -> dict | None:
    """The open cells in every group after the first TOP_N, so a top-N table still adds up to the total."""
    cells = sum(item["open"] for item in items[TOP_N:])
    return {"groups": len(items) - TOP_N, "open": cells, "share_pct": pct(cells, remaining)} if cells else None


def summarize(payload: dict) -> dict:
    """Pure roll-up of a stored payload (see collect) into the page's sections."""
    total = _row("total", *payload["total"]) if payload.get("total") else None
    grains = [_row(key, *counts) | {"label": GRAIN_LABELS.get(key, key)} for key, *counts in payload.get("grains", [])]
    data_points = [_row(key, *counts) for key, *counts in payload.get("data_points", [])]
    companies = [_row(key, *counts, ticker=ticker, name=name) for key, ticker, name, *counts in payload.get("companies", [])]
    reasons = [{"label": label, "open": cells} for label, cells in payload.get("reasons", [])]
    if total is None or not total["scope"]:
        return {"total": None}

    remaining = total["open"]
    total["companies"] = len(companies)
    total["cells_per_company"] = (Decimal(total["scope"]) / Decimal(total["companies"])).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    total["companies_done"] = sum(1 for c in companies if c["open"] == 0)
    total["companies_open"] = total["companies"] - total["companies_done"]

    def with_share(items):
        running = 0
        for item in items:
            running += item["open"]
            item["share_pct"] = pct(item["open"], remaining)
            item["cumulative_pct"] = pct(running, remaining)
        return items

    reasons.sort(key=lambda r: (-r["open"], r["label"]))
    open_points = sorted((d for d in data_points if d["open"]), key=lambda d: (-d["open"], d["key"]))
    open_companies = [c for c in companies if c["open"]]
    most_open = sorted(open_companies, key=lambda c: (-c["open"], c["ticker"]))
    closest = sorted(open_companies, key=lambda c: (c["open"], -c["scope"], c["ticker"]))

    def band_of(company):
        if company["open"] == 0:
            return 0
        return next(i for i, (_, floor) in enumerate(BANDS) if i and company["done_pct"] >= floor)

    bands = [{"label": label, "companies": 0, "open": 0} for label, _ in BANDS]
    for company in companies:
        band = bands[band_of(company)]
        band["companies"] += 1
        band["open"] += company["open"]
    for band in bands:
        band["companies_pct"] = pct(band["companies"], len(companies))
        band["share_pct"] = pct(band["open"], remaining)

    return {
        "total": total,
        "source_updated_at": payload.get("source_updated_at"),
        "grains": sorted(grains, key=lambda g: -g["scope"]),
        "reasons": with_share(reasons[:TOP_N]),
        "reason_count": len(reasons),
        "reasons_rest": _rest(reasons, remaining),
        "data_points": with_share(open_points[:TOP_N]),
        "data_point_count": len(open_points),
        "data_points_rest": _rest(open_points, remaining),
        "bands": bands,
        "most_open": with_share(most_open[:TOP_N]),
        "closest": closest[:TOP_N],
    }


def collect() -> dict:
    """Run the scan on the warehouse and return the compact, JSON-safe payload a snapshot stores: integer counts
    only, reasons already folded by normalize_reason."""
    with transaction.atomic(using="warehouse"):
        with connections["warehouse"].cursor() as cursor:
            if connections["warehouse"].vendor == "postgresql":
                cursor.execute(f"set local statement_timeout = {int(STATEMENT_TIMEOUT_MS)}")
                cursor.execute(f"set local work_mem = '{WORK_MEM}'")
            cursor.execute(SCOREBOARD_SQL)
            rows = cursor.fetchall()
    payload: dict = {"total": None, "source_updated_at": None, "grains": [], "data_points": [], "companies": []}
    reason_cells: Counter[str] = Counter()
    line_names = frozenset(row[1] for row in rows if row[0] == "data_point")
    for kind, key, shown, hidden, open_, updated_at, ticker, name in rows:
        counts = [int(shown or 0), int(hidden or 0), int(open_ or 0)]
        if kind == "total":
            payload["total"] = counts
            payload["source_updated_at"] = updated_at.isoformat() if updated_at else None
        elif kind == "grain":
            payload["grains"].append([key, *counts])
        elif kind == "data_point":
            payload["data_points"].append([key, *counts])
        elif kind == "reason":
            reason_cells[normalize_reason(key, line_names)] += counts[2]
        elif kind == "company":
            payload["companies"].append([key, ticker or "", name or "", *counts])
    payload["reasons"] = [[label, cells] for label, cells in reason_cells.most_common() if cells]
    return payload


def refresh():
    """Collect and store one snapshot. Returns the saved operations.CellScoreboardSnapshot."""
    from operations.models import CellScoreboardSnapshot

    payload = collect()
    if not payload["total"]:
        raise RuntimeError("analytics.cell_display_state returned no cells; nothing stored")
    shown, hidden, open_ = payload["total"]
    return CellScoreboardSnapshot.objects.create(
        cells_in_scope=shown + hidden + open_, cells_verified=shown, cells_hidden=hidden, cells_open=open_,
        companies=len(payload["companies"]), payload=payload)


def load_cell_scoreboard() -> dict:
    """The newest snapshot, summarized, plus `snapshot` and `history` (newest first, one row per stored snapshot with
    the change in open cells since the one before). `total` is None when no snapshot exists yet."""
    from operations.models import CellScoreboardSnapshot

    recent = list(CellScoreboardSnapshot.objects.order_by("-computed_at").defer("payload")[: HISTORY_ROWS + 1])
    if not recent:
        return {"total": None, "snapshot": None, "history": []}
    board = summarize(CellScoreboardSnapshot.objects.values_list("payload", flat=True).get(pk=recent[0].pk))
    history = []
    for newer, older in zip(recent, recent[1:] + [None]):
        history.append({"computed_at": newer.computed_at, "scope": newer.cells_in_scope, "shown": newer.cells_verified,
                        "hidden": newer.cells_hidden, "open": newer.cells_open, "companies": newer.companies,
                        "done_pct": pct(newer.cells_verified + newer.cells_hidden, newer.cells_in_scope),
                        "open_change": newer.cells_open - older.cells_open if older else None})
    board.update({"snapshot": recent[0], "history": history[:HISTORY_ROWS]})
    return board
