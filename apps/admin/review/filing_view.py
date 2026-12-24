"""Company page, three layers for one filing: FSN statement lines -> SEC company-API values -> our mapping and served cell.

``build_filing_view`` is pure (rows in, view out) so it is unit-tested without a database; ``load_filing_view`` reads the
rows from the warehouse in one read-only transaction and one round trip.
"""
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from .warehouse import FSN_STMT_NAME, sec_links

STMT_ORDER = {"IS": 0, "CI": 1, "BS": 2, "EQ": 3, "CF": 4}
MAPPED_DECISIONS = {"concept", "component", "combined"}
MAX_COLUMNS = 5


# XBRL dimensional scaffolding the presentation tree carries but the printed statement does not show as a row:
# hypercube tables, axes, domains, members and the [Line Items] container (e.g. "Statement [Table]",
# ProductOrServiceAxis, ProductMember, SegmentDomain, StatementLineItems). Real section headings ("Operating
# expenses:", OperatingExpensesAbstract) stay.
STRUCTURE_TAG_SUFFIXES = ("Table", "Axis", "Domain", "Member", "LineItems")
_STRUCTURE_LABEL = re.compile(r"\[(table|axis|domain|member|line items|abstract)\]\s*$", re.I)


def is_structure_line(line):
    """True for an FSN presentation row that is XBRL structure, not a printed line (see STRUCTURE_TAG_SUFFIXES).

    Only abstract (non-value) rows are ever dropped: a line that carries a value is printed, whatever its tag name.
    A heading whose label is the taxonomy's own "[Abstract]" / "[Table]" text is structure too (the filer printed no
    heading there)."""
    if not line.get("abstract"):
        return False
    tag = line.get("tag") or ""
    if tag.endswith(STRUCTURE_TAG_SUFFIXES):
        return True
    return bool(_STRUCTURE_LABEL.search(line.get("plabel") or ""))


MILLION = Decimal(1_000_000)
SMALL_LIMIT = Decimal(100_000)  # a row whose largest value is below this is shown in full units (e.g. $ per share)


def unit_for(uom, values=(), datatype=None):
    """(label, scale) for one row: the unit a CFA reads the row in and the divisor its values are shown at.

    uom is FSN's unit of measure (USD, shares, USD/shares, pure, EUR ...). Money and share counts are shown in
    millions when the row's largest absolute value is >= 100,000, else in full units; per-share amounts and ratios
    are never scaled."""
    u = (uom or "").strip()
    key = u.lower().replace("-", "/").replace(" ", "")
    datatype = (datatype or "").lower()
    if key in ("usd/shares", "usd/share", "usdpershare") or datatype == "pershare":
        return "$ per share", Decimal(1)
    if key in ("pure", "ratio") or datatype in ("pure", "percent"):
        return "ratio", Decimal(1)
    biggest = max((abs(v) for v in values if v is not None), default=None)
    big = biggest is not None and biggest >= SMALL_LIMIT
    if key == "usd" or (not key and datatype == "monetary"):
        return ("$ millions", MILLION) if big else ("$", Decimal(1))
    if key == "shares" or datatype == "shares":
        return ("shares millions", MILLION) if big else ("shares", Decimal(1))
    if not key:
        return "", Decimal(1)
    if "/" in key:
        return u, Decimal(1)
    return (f"{u} millions", MILLION) if big else (u, Decimal(1))


def _qtrs_from_period(start, end, period_type):
    if period_type == "instant" or start is None or start == end:
        return 0
    return max(1, round((end - start).days / 91.3))


def month_end_key(d):
    """FSN `ddate` is the period end rounded to a month end (2026-09-26 -> 2026-09-30); SEC company-API and served
    periods carry the real date. Match on the nearest month end: last day of the month of (d + 16 days).
    Same rule as the SQL in Warehouse.statement_neighbours."""
    shifted = d + timedelta(days=16)
    return date(shifted.year, shifted.month, 1) - timedelta(days=1)


def column_label(ddate, qtrs):
    if qtrs == 0:
        return f"As of {ddate.isoformat()}"
    if qtrs == 4:
        return f"FY to {ddate.isoformat()}"
    return f"{qtrs * 3}M to {ddate.isoformat()}"


def grain_for_qtrs(qtrs):
    return {0: "I", 4: "FY"}.get(qtrs)


def _era_contains(row, period):
    if period is None:
        return True
    return row["era_from"] <= period and (row["era_to"] is None or row["era_to"] >= period)


def _depths(lines, parent_of):
    tags = {line["tag"] for line in lines}
    depth = {}
    for tag in tags:
        d, seen, current = 0, {tag}, tag
        while current in parent_of and parent_of[current] in tags and parent_of[current] not in seen and d < 6:
            current = parent_of[current]
            seen.add(current)
            d += 1
        depth[tag] = d
    return depth


def build_filing_view(*, company, filing, lines, values, calc_arcs, sec_facts, tag_map, cells,
                      mapping_reviews=None, proposals=None):
    """Return {"statements": [...], "counts": {...}, "links": {...}}.

    mapping_reviews / proposals: dicts keyed by (report, line, tag) -> newest desk row for the viewer (optional).
    """
    mapping_reviews = mapping_reviews or {}
    proposals = proposals or {}
    period = filing.get("period")

    values_by_tag = defaultdict(dict)
    for v in values:
        values_by_tag[v["tag_id"]].setdefault((v["ddate"], v["qtrs"]), v)

    parent_of = {}
    for arc in calc_arcs:
        parent_of.setdefault(arc["child_tag"], arc["parent_tag"])

    sec_by_key = {}
    for fact in sec_facts:
        qtrs = _qtrs_from_period(fact["start_date"], fact["end_date"], fact["period_type"])
        key = (fact["tag"], month_end_key(fact["end_date"]), qtrs)
        # one authoritative row beats non-authoritative copies of the same key
        if key not in sec_by_key or (fact.get("is_authoritative") and not sec_by_key[key].get("is_authoritative")):
            sec_by_key[key] = fact

    map_by_tag_stmt = defaultdict(list)
    map_by_tag = defaultdict(list)
    for row in tag_map:
        if _era_contains(row, period):
            map_by_tag_stmt[(row["tag"], row["stmt"])].append(row)
            map_by_tag[row["tag"]].append(row)

    cell_by_key = {(c["data_point"], c["grain"], month_end_key(c["period_end"])): c for c in cells}

    reports = {}
    structure_hidden = 0
    for line in lines:
        if is_structure_line(line):
            structure_hidden += 1
            continue
        reports.setdefault(line["report"], {"report": line["report"], "shortname": line["shortname"], "stmt": line["stmt"], "lines": []})
        reports[line["report"]]["lines"].append(line)

    counts = {"total": 0, "mapped": 0, "excluded": 0, "unmapped": 0, "proposed": 0, "headings": 0, "reviewed": 0,
              "structure_hidden": structure_hidden}
    data_point_labels = {c["data_point"]: c["display_label"] for c in cells if c.get("display_label")}
    statements = []
    for report in sorted(reports.values(), key=lambda r: (STMT_ORDER.get(r["stmt"], 9), r["report"])):
        tag_ids = {line["tag_id"] for line in report["lines"]}
        # A column is a (date, quarters) the statement itself reports: drop dates only a few shared tags carry
        # (e.g. equity balances at older dates leaking into the balance sheet through StockholdersEquity).
        support = {}
        for tag_id in tag_ids:
            for key in values_by_tag.get(tag_id, {}):
                support[key] = support.get(key, 0) + 1
        top = max(support.values(), default=0)
        floor = 1 if top < 2 else max(2, -(-top // 4))  # >= 2 lines and >= a quarter of the best-covered column
        column_keys = sorted((k for k, n in support.items() if n >= floor), key=lambda k: (-k[0].toordinal(), k[1]))
        if report["stmt"] == "BS":
            column_keys = [k for k in column_keys if k[1] == 0] or column_keys
        else:
            durations = [k for k in column_keys if k[1] > 0]
            column_keys = (durations + [k for k in column_keys if k[1] == 0]) if durations else column_keys
        column_keys = column_keys[:MAX_COLUMNS]
        columns = [{"ddate": d, "qtrs": q, "label": column_label(d, q), "grain": grain_for_qtrs(q)} for d, q in column_keys]
        depths = _depths(report["lines"], parent_of)

        rows = []
        for line in report["lines"]:
            mapping_rows = map_by_tag_stmt.get((line["tag"], line["stmt"])) or map_by_tag.get(line["tag"]) or []
            other_stmt = bool(mapping_rows) and not map_by_tag_stmt.get((line["tag"], line["stmt"]))
            mapped = [m for m in mapping_rows if m["decision"] in MAPPED_DECISIONS]
            if line["abstract"]:
                status = "heading"
            elif mapped:
                status = "mapped"
            elif mapping_rows:
                status = "excluded"
            else:
                status = "unmapped"
            data_points = []
            component_dps = {m["parent_data_point"] for m in mapped if m["decision"] == "component"}
            for m in mapped:
                dp = m["parent_data_point"] if m["decision"] == "component" else m["data_point"]
                if m["decision"] == "combined":
                    dp = "combined: " + ", ".join(m.get("components") or [])
                if dp and dp not in data_points:
                    data_points.append(dp)

            cells_out = []
            for col in columns:
                fsn = values_by_tag.get(line["tag_id"], {}).get((col["ddate"], col["qtrs"]))
                sec = sec_by_key.get((line["tag"], month_end_key(col["ddate"]), col["qtrs"]))
                fsn_value = fsn["value"] if fsn else None
                sec_value = sec["value"] if sec else None
                if fsn_value is None and sec_value is None:
                    sec_state = "none"
                elif sec_value is None:
                    sec_state = "missing"
                elif fsn_value is None:
                    sec_state = "sec_only"
                else:
                    sec_state = "match" if fsn_value == sec_value else "differs"
                served, served_role = None, None
                if col["grain"] and status == "mapped":
                    for dp in data_points:
                        cell = cell_by_key.get((dp, col["grain"], month_end_key(col["ddate"])))
                        if cell is not None:
                            # a component line feeds a total: the served cell is the parent's value, not this line's
                            served, served_role = cell, ("component_of" if dp in component_dps else "line")
                            break
                cells_out.append({
                    "fsn": fsn_value, "dcml": fsn["dcml"] if fsn else None, "uom": fsn["uom"] if fsn else None,
                    "sec": sec_value, "sec_authoritative": sec.get("is_authoritative") if sec else None, "sec_state": sec_state,
                    "served": served,
                    "served_role": served_role,
                    "served_matches": (served_role == "line" and served.get("shown_value") is not None and fsn_value is not None
                                       and served["shown_value"] == fsn_value),
                })

            uoms = [c["uom"] for c in cells_out if c["uom"]]
            unit, scale = unit_for(uoms[0] if uoms else None, [c["fsn"] for c in cells_out], line.get("datatype"))
            key = (line["report"], line["line"], line["tag"])
            review = mapping_reviews.get(key)
            proposal = proposals.get(key)
            if status != "heading":
                counts["total"] += 1
                counts[status] += 1
                if proposal is not None and status != "mapped":
                    counts["proposed"] += 1
                if review is not None:
                    counts["reviewed"] += 1
            else:
                counts["headings"] += 1
            rows.append({
                "report": line["report"], "line": line["line"], "stmt": line["stmt"], "plabel": line["plabel"],
                "tag": line["tag"], "custom": line["custom"], "abstract": line["abstract"], "negating": line["negating"],
                "inpth": line.get("inpth"), "depth": depths.get(line["tag"], 0), "calc_parent": parent_of.get(line["tag"]),
                "status": status, "mapping": mapping_rows, "data_points": data_points, "other_stmt": other_stmt,
                "cells": cells_out, "review": review, "proposal": proposal, "unit": unit, "scale": scale,
                "data_point_labels": [data_point_labels.get(dp, "") for dp in data_points],
            })
        statements.append({
            "report": report["report"], "stmt": report["stmt"], "shortname": report["shortname"],
            "stmt_name": FSN_STMT_NAME.get(report["stmt"], report["stmt"]), "columns": columns, "rows": rows,
            "r_page": f"R{report['report']}.htm",
            "r_link": sec_links(company["cik"], filing["accession"], f"R{report['report']}.htm").get("r_page"),
        })
    return {"statements": statements, "counts": counts, "links": sec_links(company["cik"], filing["accession"]),
            "data_point_labels": data_point_labels}


def pick_filing(filings, accession=None):
    """The requested filing, else the latest 10-K (by period), else the latest filing."""
    if accession:
        for f in filings:
            if f["accession"] == accession:
                return f
    for f in filings:
        if f["form"] in ("10-K", "20-F", "40-F", "10-KT"):
            return f
    return filings[0] if filings else None


def load_filing_view(wh, company_id, accession=None, mapping_reviews=None, proposals=None, filings=None, overlay=None):
    """Read the company page's statements view in one warehouse round trip (Warehouse.company_page) and build it.

    overlay: optional callable(accession) -> (mapping_reviews, proposals) for the picked filing, called after the read
    (the desk's own rows live in the default database). ``filings`` is accepted for callers that already hold the list;
    the list read in the same round trip is used, so the picked filing always comes from one snapshot."""
    page = wh.company_page(company_id, accession)
    company = page["company"]
    if company is None:
        return None
    filings = page["filings"]
    filing = pick_filing(filings, accession)
    cells = page["cells"]
    if filing is None:
        return {"company": company, "filings": filings, "filing": None, "view": None, "cells": cells}
    parts = page
    if page["picked"] is None or page["picked"]["filing_id"] != filing["filing_id"]:
        # Python's pick_filing is the rule; the SQL twin disagreeing would be a bug, so read that filing instead.
        parts = wh.filing_parts(company_id, filing["filing_id"])
    if overlay is not None:
        mapping_reviews, proposals = overlay(filing["accession"])
    view = build_filing_view(company=company, filing=filing, lines=parts["lines"], values=parts["values"],
                             calc_arcs=parts["calc_arcs"], sec_facts=parts["sec_facts"], tag_map=page["tag_map"],
                             cells=cells, mapping_reviews=mapping_reviews, proposals=proposals)
    return {"company": company, "filings": filings, "filing": filing, "view": view, "cells": cells}


def as_date(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value))
