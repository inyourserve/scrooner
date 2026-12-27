"""Captions read in a filing's printed document: the one pipeline reader of the X270 printed-caption store
(data-team/tags/line_map/rules). FSN and the R viewer can carry only the element's label where the page prints another
(FIBK: 'Payments for (Proceeds from) Productive Assets' for 'Capital expenditures, net of sales').

printed_caption.csv (balance sheet) and printed_caption_cashflow.csv hold committed rows; printed_caption_read.csv.gz, when fetched from Storage (caption_store.py), the
machine-read ones. A reviewed (accession, element) wins. A machine-read row counts only when its face row prints the
line's own figure. Columns: accession cik tag printed_caption header row face_row source."""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

RULES = (
    Path(__file__).resolve().parents[4] / "data-team" / "tags" / "line_map" / "rules"
)
_SCALES = (1, 1_000, 1_000_000)


@lru_cache(maxsize=1)
def _store() -> dict[tuple[str, str], list[tuple[str, str, str | None]]]:
    """{(accession, element): [(caption, heading above it, face row of a machine read, None when reviewed)]}."""
    out: dict[tuple[str, str], list[tuple[str, str, str | None]]] = {}
    for name in ("printed_caption.csv", "printed_caption_cashflow.csv"):
        path = RULES / name
        if not path.exists():
            continue
        with open(path, newline="") as fh:
            for r in csv.DictReader(fh):
                out.setdefault((r["accession"], r["tag"]), []).append(
                    (r["printed_caption"], r.get("header") or "", None)
                )
    read = RULES / "printed_caption_read.csv.gz"
    if not read.exists():
        return out
    manifest = RULES / "printed_caption_read.manifest.json"
    if manifest.exists():  # only the published bytes are read
        want = json.loads(manifest.read_text())["sha256"]
        if hashlib.sha256(read.read_bytes()).hexdigest() != want:
            raise RuntimeError(f"{read}: sha256 is not the manifest's")
    reviewed = set(out)
    with gzip.open(read, "rt", newline="") as fh:
        for r in csv.DictReader(fh):
            if (r["accession"], r["tag"]) not in reviewed:
                out.setdefault((r["accession"], r["tag"]), []).append(
                    (r["printed_caption"], r.get("header") or "", r["face_row"])
                )
    return out


def _prints(face_row: str, value: Decimal) -> bool:
    for cell in face_row.split("|"):
        try:
            figure = Decimal(re.sub(r"[$,()\s]", "", cell))
        except InvalidOperation:
            continue
        if any(abs(figure * s) == abs(value) for s in _SCALES):
            return True
    return False


def read_captions(accession: str, tag: str, value: Decimal) -> list[tuple[str, str]]:
    """(caption, heading above it) as the filing page prints this line; [] when nobody has read it."""
    return sorted(
        {
            (caption, heading)
            for caption, heading, face_row in _store().get((accession, tag), ())
            if face_row is None or _prints(face_row, value)
        }
    )
