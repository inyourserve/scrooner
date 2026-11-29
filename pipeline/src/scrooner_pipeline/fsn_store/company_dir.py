"""Read one `companies/<cik>/` directory (data-team/47-fsn-store/FORMATS-v1.md §1)."""

from __future__ import annotations

import csv
import io
import json
import subprocess
from pathlib import Path
from typing import Any, Iterator

csv.field_size_limit(1 << 24)

TABLES = ("sub", "pre", "num", "cal", "ren", "tag", "dim")
NO_DIM = "0x00000000"
STATEMENT_STMTS = frozenset({"BS", "IS", "CF", "CI", "EQ", "CP", "UN"})
# Domestic 10-K/10-Q family plus the foreign private issuers' annual reports (20-F, 40-F): a 40-F filer in the
# cohort (SHOP, FY2016-FY2023) has no 10-K for those years, and its own annual statements are its history.
PERIODIC_FORMS = frozenset(
    {"10-K", "10-K/A", "10-KT", "10-KT/A", "10-Q", "10-Q/A", "10-QT", "10-QT/A"}
    | {"20-F", "20-F/A", "40-F", "40-F/A"}
)


# The one column of each SEC table that can hold free text, so a tab inside it (SEC rows are tab separated and the
# data sets do not quote) is folded back into that column with a space: a dim.segments with a tab made a 4-field row
# (a list under the DictReader None key) and stopped the universe shard (run 46296667041, 2026-11-29).
FREE_TEXT_COLUMN = {
    "sub": "name",
    "pre": "plabel",
    "num": "footnote",
    "ren": "longname",
    "tag": "doc",
    "dim": "segments",
}


def repair_fields(table: str, header: list[str], fields: list[str]) -> list[str]:
    """A row with more fields than the header had a tab inside its free-text column: join those pieces with one space.
    A short row is padded with empty strings. Pure."""
    n = len(header)
    if len(fields) < n:
        return fields + [""] * (n - len(fields))
    if len(fields) == n:
        return fields
    extra = len(fields) - n
    col = FREE_TEXT_COLUMN.get(table)
    i = header.index(col) if col in header else n - 1
    return fields[:i] + [" ".join(fields[i : i + extra + 1])] + fields[i + extra + 1 :]


def zst_rows(path: Path) -> Iterator[dict[str, str]]:
    """Rows of a (possibly multi-frame) zstd TSV with header (free-text tabs repaired, repair_fields)."""
    table = path.name.split(".")[0].split("_")[-1]
    proc = subprocess.Popen(["zstd", "-dc", str(path)], stdout=subprocess.PIPE)
    assert proc.stdout is not None
    fh = io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace", newline="")
    reader = csv.reader(fh, delimiter="\t", quoting=csv.QUOTE_NONE)
    header = next(reader, None)
    if header is not None:
        for fields in reader:
            if not fields:
                continue
            yield dict(zip(header, repair_fields(table, header, fields)))
    proc.wait()


def read(path: Path, tables: tuple[str, ...] = TABLES) -> dict[str, Any]:
    """{"manifest": {...}, "sub": [rows], "pre": [rows], ...} for one company directory."""
    out: dict[str, Any] = {"manifest": json.loads((path / "manifest.json").read_text())}
    for t in tables:
        f = path / f"{t}.tsv.zst"
        out[t] = list(zst_rows(f)) if f.exists() else []
    return out
