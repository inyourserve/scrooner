"""cell_rules serves the LATEST face-column filing, which may exist only in fsn.filing. apply_direct must still hand enforce_resolver
that filing's date (the direct cell's own _filed), or the restated value is held as differs_from_resolver (2026-11-30)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from scrooner_pipeline.mapper import company_tag_map as ctm
from scrooner_pipeline.mapper import structural_direct as sd

PERIODS = {11: (date(2016, 1, 1), date(2016, 12, 31), "duration")}
LATER = "0000764180-19-000014"


class _FakeConn:
    """core.filing knows none of the accessions."""

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        pass

    def fetchall(self):
        return []


def _cell():
    return {
        "canonical_concept_id": 7,
        "period_id": 11,
        "value": Decimal("2811000000"),
        "_accession": LATER,
        "_filed": date(2019, 2, 14),
    }


def test_a_restated_cell_whose_filing_is_only_in_fsn_is_not_held():
    rv = {
        "canonical_concept_id": 7,
        "period_id": 11,
        "value": Decimal("2829000000"),
        "accession": "0000764180-17-000028",
        "concept": "operating_expenses",
        "filed": date(2017, 2, 10),
    }
    stats = {"held": [], "blanks": []}
    sd.apply_direct(_FakeConn(), [], stats, [_cell()])
    filed = stats.pop("_filed_by_accession")
    assert filed[LATER] == date(2019, 2, 14)
    cells = [_cell()]
    sd.enforce_resolver(cells, stats, [rv], PERIODS, ctm._grain, "r@1", filed)
    assert len(cells) == 1 and stats["held"] == []
    assert stats["resolver_kept_restated"][0]["served_accession"] == LATER
