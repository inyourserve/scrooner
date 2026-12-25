"""No pipeline or backend module reads canonical values by a base name that only the served `*_resolved` concept holds.

Static, over the source tree: (1) no SQL asks canonical_concept for such a base name; (2) a module that reads canonical
values and names such a data point goes through the shared helper, or is on the frozen list below.
"""

import ast
import re
from pathlib import Path

import pytest

from scrooner_pipeline.common.served_names import (
    BASE_ONLY_BY_SERVED_NAME,
    RESOLVED_DATA_POINTS,
    served_name,
)
from scrooner_pipeline.mapper.docmap_loader import served_concept

REPO = Path(__file__).resolve().parents[3]
ROOTS = (REPO / "pipeline/src/scrooner_pipeline", REPO / "apps/backend")
HELPERS = re.compile(r"served_name|served_concept")
# direct reads only: mapper/shown_source.fact_relation() resolves base names itself
READS_VALUES = re.compile(r"(from|join)\s+analytics\.(canonical_fact|shown_cell)\b")
SQL_BY_BASE_NAME = re.compile(
    r"\b(?:cc|cc\d|concept|canonical_concept)\.name\s*(?:=|in\s*\()\s*'(%s)'"
    % "|".join(sorted(BASE_ONLY_BY_SERVED_NAME))
    + r"|from\s+analytics\.canonical_concept\s+where\s+name\s*=\s*'(%s)'"
    % "|".join(sorted(BASE_ONLY_BY_SERVED_NAME))
)

# Modules that name a base data point beside a canonical read on purpose (triaged 2026-12-25). A new module must use
# served_name() instead of being added here.
_WRITERS = """mapper/company_tag_map.py mapper/company_tag_map_plan.py mapper/concept_fallback.py
mapper/conflict_resolution.py corporate_actions/stock_splits.py corporate_actions/share_basis.py
normalizer/cell_loader.py parsers/main_parser.py""".split()  # build the served rows from raw ones, or map names
_READS_BOTH_OR_TAGS = """certification/loader.py mapper/top100_coverage.py orchestrator/producers.py
statements/classify.py mapper/coverage_matrix.py sanity/period_completeness.py common/display_gate.py""".split()  # ask for served names too
_MANUAL_ONE_SHOTS = """mapper/bs_anchor_dryrun.py mapper/ttm_guards_dryrun.py mapper/interest_expense_era_release.py
mapper/slot_is_not_presented.py""".split()  # not imported or scheduled; fix before any rerun (base rows are gone)
ALLOWED = set(_WRITERS + _READS_BOTH_OR_TAGS + _MANUAL_ONE_SHOTS)


def _modules():
    for root in ROOTS:
        for path in sorted(root.rglob("*.py")):
            if "tests" not in path.parts and ".venv" not in path.parts:
                yield str(path.relative_to(root)), path.read_text()


def _names_a_base_data_point(source: str) -> bool:
    return any(
        isinstance(node, ast.Constant) and node.value in BASE_ONLY_BY_SERVED_NAME
        for node in ast.walk(ast.parse(source))
    )


def _offenders(modules) -> set[str]:
    return {
        name
        for name, source in modules
        if READS_VALUES.search(source)
        and _names_a_base_data_point(source)
        and not HELPERS.search(source)
    }


@pytest.mark.unit
def test_no_sql_asks_for_a_base_name():
    found = {
        name: m.group(0)
        for name, source in _modules()
        # a module whose only reads go through fact_relation() may look up base concept ids
        if not ("fact_relation()" in source and not READS_VALUES.search(source))
        and (m := SQL_BY_BASE_NAME.search(source))
    }
    assert found == {}


@pytest.mark.unit
def test_no_value_reader_names_a_base_data_point_without_the_helper():
    found = _offenders(_modules())
    assert found - ALLOWED == set(), "read values through served_name()"
    assert ALLOWED - found == set(), "stale ALLOWED entry: remove it"


@pytest.mark.unit
def test_the_scanner_catches_both_shapes():
    reader = 'q = "select 1 from analytics.canonical_fact cf"\nn = "net_income"\n'
    assert _offenders([("m.py", reader)]) == {"m.py"}
    assert _offenders([("m.py", reader + "served_name(n)")]) == set()
    assert SQL_BY_BASE_NAME.search("where cc.name = 'diluted_eps'")
    assert SQL_BY_BASE_NAME.search(
        "from analytics.canonical_concept where name = 'revenue'"
    )
    assert not SQL_BY_BASE_NAME.search("where cc.name = 'diluted_eps_resolved'")


@pytest.mark.unit
def test_served_name_agrees_with_the_loader():
    names = RESOLVED_DATA_POINTS | {f"{n}_resolved" for n in RESOLVED_DATA_POINTS}
    names |= {"revenue_sanity_resolved", "goodwill"}
    for dp in BASE_ONLY_BY_SERVED_NAME | {"goodwill", "total_debt_resolved"}:
        assert served_name(dp) == served_concept(dp, names)
