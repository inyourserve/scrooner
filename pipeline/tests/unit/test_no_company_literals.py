"""No ticker or CIK literal in pipeline logic (audit 2026-12-25 row 31). A per-company exception is a row of
common/company_rules.csv. Scans Python string and number constants (docstrings and comments are not logic), SQL and
shell files without their comments. Data files (csv/json) and tests are not scanned. A justified literal goes in
company_literal_allowlist.csv with its reason; a row that no longer matches anything fails too."""

from __future__ import annotations

import ast
import csv
import re
from pathlib import Path

import pytest
from scrooner_pipeline.common import company_rules

REPO = Path(__file__).resolve().parents[3]
ROOTS = ("pipeline/src", "scripts", "data-team/tags/line_map/tools")
ALLOWLIST = Path(__file__).with_name("company_literal_allowlist.csv")
TICKER_SOURCE = REPO / "data-team/strategy/data/cohort_v1_1_proposal_2026-10-24.csv"
# cohort tickers that are also ordinary code words (statement codes, units, statuses): not evidence of a company
CODE_WORDS = frozenset(
    [
        "ALL",
        "ANY",
        "ARE",
        "BE",
        "CAN",
        "CAT",
        "CF",
        "COST",
        "DAY",
        "ED",
        "EQ",
        "FOR",
        "GAP",
        "HAS",
        "IT",
        "KEY",
        "LOW",
        "MAIN",
        "NET",
        "NEW",
        "NOW",
        "ON",
        "ONE",
        "OPEN",
        "OUT",
        "PAY",
        "PLUS",
        "POST",
        "PASS",
        "REAL",
        "RUN",
        "SO",
        "SUM",
        "TAP",
        "TECH",
        "TRUE",
        "TWO",
        "UN",
        "USD",
        "WELL",
    ]
)
CIK = re.compile(r"(?<![\w.\-/])0{2,}[1-9]\d{3,}(?![\w\-/])")
SQL_COMPANY = re.compile(
    r"""\b(?:cik|ticker)\w*\s*(?:=|<>|!=|\bin\b)\s*\(?\s*'?([0-9]{4,10}|[A-Z]{1,5})\b'?""",
    re.IGNORECASE,
)


def _tickers() -> frozenset[str]:
    with open(TICKER_SOURCE, newline="") as fh:
        found = {row["ticker"] for row in csv.DictReader(fh)}
    return frozenset(t for t in found if len(t) >= 3 and t not in CODE_WORDS)


def _is_cik(value: str) -> bool:
    return (
        len(value) == 10
        and value.isdigit()
        and value.startswith("000")
        and int(value) > 999
    )


def _sql_hits(text: str) -> list[str]:
    hits = []
    for m in SQL_COMPANY.finditer(text):
        v = m.group(1)
        if v.isdigit() or (v.isupper() and "'" in m.group(0)):
            hits.append(v)
    return hits


def _python_literals(source: str, tickers: frozenset[str]) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    docstrings = {
        id(n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
    }
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and id(node) not in docstrings:
            v = node.value
            if isinstance(v, str):
                code = "\n".join(line.split("--")[0] for line in v.split("\n"))
                if _is_cik(v) or v in tickers:
                    out.append((node.lineno, v))
                else:
                    out += [(node.lineno, h) for h in _sql_hits(code)]
        # int(cik) compared with a number, or a number listed under a name that says cik / ticker
        elif isinstance(node, (ast.Compare, ast.Assign, ast.AnnAssign)):
            if isinstance(node, ast.Compare):
                named, values = (
                    [node.left, *node.comparators],
                    [node.left, *node.comparators],
                )
            else:
                named = node.targets if isinstance(node, ast.Assign) else [node.target]
                values = [node.value] if node.value is not None else []
            names = " ".join(
                n.id if isinstance(n, ast.Name) else n.attr
                for root in named
                for n in ast.walk(root)
                if isinstance(n, (ast.Name, ast.Attribute))
            ).lower()
            if not re.search(r"(^|_| )(cik|ciks|ticker|tickers)(_|$| )", names):
                continue
            for root in values:
                for c in ast.walk(root):
                    if (
                        isinstance(c, ast.Constant)
                        and type(c.value) is int
                        and c.value > 999
                    ):
                        out.append((c.lineno, str(c.value)))
                    elif (
                        isinstance(c, ast.Constant)
                        and isinstance(c.value, str)
                        and re.fullmatch(r"[A-Z]{1,5}", c.value)
                        and c.value not in CODE_WORDS
                    ):
                        out.append((c.lineno, c.value))
    return out


def _text_literals(text: str, comment: str) -> list[tuple[int, str]]:
    out = []
    for number, line in enumerate(text.split("\n"), 1):
        code = line.split(comment)[0]
        out += [(number, h) for h in CIK.findall(code) + _sql_hits(code)]
    return out


def scan(repo: Path = REPO) -> set[tuple[str, str]]:
    tickers = _tickers()
    found: set[tuple[str, str]] = set()
    for root in ROOTS:
        for path in sorted((repo / root).rglob("*")):
            rel = path.relative_to(repo).as_posix()
            if path.name.startswith("test_") or "/tests/" in rel or not path.is_file():
                continue
            if path.suffix == ".py":
                hits = _python_literals(path.read_text(encoding="utf-8"), tickers)
            elif path.suffix in (".sql", ".sh"):
                hits = _text_literals(
                    path.read_text(encoding="utf-8"),
                    "--" if path.suffix == ".sql" else "#",
                )
            else:
                continue
            found |= {(rel, value) for _, value in hits}
    return found


def _allowed() -> dict[tuple[str, str], str]:
    with open(ALLOWLIST, newline="") as fh:
        return {(r["path"], r["literal"]): r["reason"] for r in csv.DictReader(fh)}


def test_no_company_literal_outside_the_allow_list():
    new = scan() - set(_allowed())
    assert not new, (
        "ticker/CIK literal in logic. Make it a row of pipeline/src/scrooner_pipeline/common/company_rules.csv "
        f"(or justify it in {ALLOWLIST.name}): {sorted(new)}"
    )


def test_allow_list_rows_have_a_reason_and_still_match():
    allowed = _allowed()
    assert all(reason.strip() for reason in allowed.values())
    assert not set(allowed) - scan(), "stale allow-list rows: remove them"


@pytest.mark.parametrize(
    "source",
    [
        'SKIP = {"0000320193"}',
        'def f(t):\n    return t == "MSFT"',
        "def f(cik):\n    return int(cik) == 320193",
        'def f(ticker):\n    return ticker in {"ZZ"}',
        "Q = \"select 1 from core.company where ticker = 'ZZZ'\"",
    ],
)
def test_scanner_finds_each_form_of_literal(source):
    assert _python_literals(source, _tickers())


def test_scanner_ignores_docstrings_and_comments():
    assert not _python_literals(
        '"""CIK 0000320193, MSFT."""\n# "0000320193"\nX = 1', _tickers()
    )
    assert not _text_literals("select 1 -- cik 0000320193", "--")


def test_a_new_rule_row_is_enough_for_another_company(tmp_path):
    path = tmp_path / "company_rules.csv"
    path.write_text(
        "rule,cik,value,reason,evidence\nfacts.extraction_excluded,0000000001,,r,e\n"
    )
    assert "0000000001" in company_rules.load(path)["facts.extraction_excluded"]


@pytest.mark.parametrize(
    "row",
    [
        "nope,0000000001,,r,e",
        "sector.override,1,Financials,r,e",
        "sector.override,0000000001,Financials,,e",
        "sector.override,0000000001,Financials,r,",
        "sector.override,0000000001,F,r,e\nsector.override,0000000001,F,r,e",
    ],
)
def test_a_bad_rule_row_stops_the_load(tmp_path, row):
    path = tmp_path / "company_rules.csv"
    path.write_text(f"rule,cik,value,reason,evidence\n{row}\n")
    with pytest.raises(ValueError):
        company_rules.load(path)
