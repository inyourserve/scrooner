"""Bulk Correct on the company statements view: a whole column (one period of one filing statement) or a whole row
(one line, every served year) in one confirmed action.

A bulk action writes one ordinary Verdict per covered cell (append-only, same history, same outcomes rules), all tagged
with one BulkAction row. Only "Correct" is bulk; Wrong stays per cell. A served cell is left out, and listed with its
reason, when it is in an open sample batch (those are reviewed one by one), already Wrong, has no FSN position, or any
of FSN / SEC / ours disagree. Everything here is pure (view and desk rows in, plan out) except ``positions`` (one
read-only warehouse query) and ``apply`` (desk writes).
"""
from django.db import transaction

from . import outcomes
from .models import BatchCell, BulkAction, Outcome, ReviewBatch, Verdict
from .warehouse import Query, _best_proofs, _dp_name

# Reasons a served cell is left out of a bulk Correct (shown in the confirm dialog and stored on the BulkAction).
SAMPLE = "in an open sample batch: review it one by one from the queue"
WRONG = "already marked Wrong"
NO_POSITION = "no FSN position for this cell"
SEC_DIFFERS = "FSN and SEC values differ"
OURS_DIFFERS = "our served value differs from the filing (FSN)"
NO_FSN_VALUE = "the filing column has no FSN value for this line"


def cell_key(cell):
    return (int(cell["company_id"]), cell["data_point"], cell["grain"], cell["period_end"])


def find_statement(view, report):
    for st in (view or {}).get("statements", []):
        if st["report"] == report:
            return st
    return None


def find_row(statement, line):
    for row in statement["rows"]:
        if row["line"] == line:
            return row
    return None


def line_data_points(row):
    """Served data points this FSN line IS (a component line feeds another line's total; it is not that total)."""
    return sorted({m["data_point"] for m in row.get("mapping") or [] if m.get("decision") == "concept" and m.get("data_point")})


def _shown(view_cell):
    """The served cell behind a line value, only when the website shows it (the view also links hidden cells)."""
    served = view_cell.get("served")
    return served is not None and view_cell.get("served_role") == "line" and served.get("display", "SHOWN_VALUE") == "SHOWN_VALUE"


def _observation(row, view_cell):
    return {"line": row["line"], "label": row["plabel"] or row["tag"], "fsn": view_cell["fsn"],
            "sec_state": view_cell["sec_state"], "served_matches": view_cell["served_matches"]}


def column_candidates(statement, col_index):
    """{key: {"cell", "observations": [...]}} for the served cells shown as a line value in one column."""
    out = {}
    for row in statement["rows"]:
        if row["status"] != "mapped":
            continue
        c = row["cells"][col_index]
        if not _shown(c):
            continue
        entry = out.setdefault(cell_key(c["served"]), {"cell": c["served"], "observations": []})
        entry["observations"].append(_observation(row, c))
    return out


def row_candidates(statement, row, served_cells):
    """Every served cell (all years) of the line's data points; observations from this filing where it shows them."""
    dps = set(line_data_points(row))
    out = {cell_key(c): {"cell": c, "observations": []} for c in served_cells if c["data_point"] in dps}
    for c in row["cells"]:
        if _shown(c):
            entry = out.get(cell_key(c["served"]))
            if entry is not None:
                entry["observations"].append(_observation(row, c))
    return out


def _q_positions(company_id):
    """The FSN position and the filing's value at it, per served cell (same proof choice as Warehouse._q_proofs)."""
    return Query(
        f"""
        select distinct on ({_dp_name('cp.data_point_name')}, cp.period_grain, cp.period_end)
               cp.data_point_name, cp.period_grain, cp.period_end, cp.fsn_line, cp.position_value, cp.shown_value
        from analytics.cell_proof cp
        where cp.company_id = %s and cp.basis = 'latest' and cp.period_grain in ('FY', 'I')
        order by {_dp_name('cp.data_point_name')}, cp.period_grain, cp.period_end,
                 (cp.data_point_name = {_dp_name('cp.data_point_name')}) desc, cp.proved_at desc, cp.id desc
        limit 100000
        """,
        [int(company_id)],
        _best_proofs,
    )


def positions(wh, company_id):
    """{(data_point, grain, period_end): {"fsn_line", "position_value", "shown_value"}}: one read-only round trip."""
    return wh._one(_q_positions(company_id))


def open_sample_keys(company_id):
    return {(c.company_id, c.data_point, c.grain, c.period_end)
            for c in BatchCell.objects.filter(company_id=company_id, batch__status=ReviewBatch.Status.OPEN)}


def exclusion(entry, *, state, mine, sample_keys, position=None, lead=False):
    """The reason a candidate cell cannot be bulk-Correct, or None. ``mine``: the reviewer's live verdict on it."""
    cell = entry["cell"]
    key = cell_key(cell)
    if key in sample_keys:
        return SAMPLE
    if mine is not None and mine.outcome == Outcome.WRONG:
        return WRONG
    if state is not None:
        kind, final_outcome, live = state
        if kind == outcomes.FINAL and final_outcome == Outcome.WRONG:
            return WRONG
        # a lead sees every reviewer; a reviewer must not learn another reviewer's blind verdict from the exclusions
        if lead and any(v.outcome == Outcome.WRONG for v in live.values()):
            return WRONG
    if cell.get("fsn_line") is None:
        return NO_POSITION
    for obs in entry["observations"]:
        if obs["sec_state"] == "differs":
            return SEC_DIFFERS
        if obs["fsn"] is None:
            return NO_FSN_VALUE
        if not obs["served_matches"]:
            return OURS_DIFFERS
    if not entry["observations"]:
        # outside the filing on screen: the proof's FSN value at the cell's position must equal what we serve
        pos = position or {}
        if pos.get("fsn_line") is None or pos.get("position_value") is None:
            return NO_POSITION
        if pos["position_value"] != cell.get("shown_value"):
            return OURS_DIFFERS
    return None


def plan(candidates, *, user, states, positions_by_key=None, sample_keys=frozenset(), lead=False):
    """Split candidates into (eligible, already, excluded) lists of dicts, ordered by data point then period."""
    positions_by_key = positions_by_key or {}
    eligible, already, excluded = [], [], []
    for key in sorted(candidates, key=lambda k: (k[1], k[2], k[3])):
        entry = candidates[key]
        cell = entry["cell"]
        state = states.get(key)
        mine = state[2].get(user.id) if state else None
        reason = exclusion(entry, state=state, mine=mine, sample_keys=sample_keys,
                           position=positions_by_key.get(key[1:]), lead=lead)
        item = {"key": key, "cell": cell, "label": (entry["observations"][0]["label"] if entry["observations"] else
                                                     (cell.get("display_label") or cell["data_point"].replace("_", " ")))}
        if reason:
            excluded.append({**item, "reason": reason})
        elif mine is not None and mine.outcome == Outcome.CORRECT:
            already.append(item)
        else:
            eligible.append(item)
    return eligible, already, excluded


def apply(*, user, company, scope, accession, eligible, excluded, note="", statement=None, column=None, row=None):
    """Write one BulkAction and one Correct Verdict per eligible cell, atomically. Returns the BulkAction."""
    with transaction.atomic():
        previous = {}
        keys = [i["key"] for i in eligible]
        for v in Verdict.objects.filter(reviewer=user, company_id=company["company_id"],
                                        data_point__in={k[1] for k in keys}).order_by("created_at", "id"):
            previous[v.key] = v
        action = BulkAction.objects.create(
            reviewer=user, company_id=company["company_id"], ticker=company.get("ticker") or "", scope=scope,
            accession=accession, report=statement["report"] if statement else None, stmt=statement["stmt"] if statement else "",
            period=column["ddate"] if column else None, qtrs=column["qtrs"] if column else None,
            line=row["line"] if row else None, data_points=line_data_points(row) if row else [],
            label=(row["plabel"] or row["tag"]) if row else (column["label"] if column else ""),
            count=len(eligible), note=note[:2000],
            excluded=[{"data_point": i["key"][1], "grain": i["key"][2], "period_end": i["key"][3].isoformat(),
                       "reason": i["reason"]} for i in excluded])
        rows = []
        for item in eligible:
            c = item["cell"]
            rows.append(Verdict(
                company_id=company["company_id"], ticker=company.get("ticker") or "", cik=company.get("cik") or "",
                data_point=c["data_point"], statement=c.get("statement") or "", grain=c["grain"], period_end=c["period_end"],
                reviewer=user, outcome=Outcome.CORRECT, served_value=c.get("shown_value"),
                accession=c.get("evidence_accession") or c.get("shown_accession") or accession,
                pipeline_verdict=c.get("pipeline_verdict") or "", supersedes=previous.get(item["key"]), bulk=action,
                note=f"Bulk: {action.get_scope_display()} ({accession})"))
        for r in rows:
            r.full_clean()
        Verdict.objects.bulk_create(rows, batch_size=500)
    return action
