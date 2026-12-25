from decimal import Decimal

import pytest

from scrooner_pipeline.mapper.ttm import (
    _growth_value,
    _trailing_quarters,
    _ttm_sum,
    CONCEPT_MATERIALITY_FLOORS,
)


@pytest.mark.unit
@pytest.mark.parametrize(
    "year,quarter,expected",
    [
        (2025, "Q4", [(2025, "Q1"), (2025, "Q2"), (2025, "Q3"), (2025, "Q4")]),
        (2025, "Q1", [(2024, "Q2"), (2024, "Q3"), (2024, "Q4"), (2025, "Q1")]),
    ],
)
def test_trailing_quarter_window_is_fiscal_not_calendar(year, quarter, expected):
    assert _trailing_quarters(year, quarter) == expected


@pytest.mark.unit
def test_ttm_requires_all_four_quarters_and_preserves_lineage():
    complete = {
        (2025, "Q1"): (Decimal("1"), [1], None, None),
        (2025, "Q2"): (Decimal("2"), [2], None, None),
        (2025, "Q3"): (Decimal("3"), [3], None, None),
        (2025, "Q4"): (Decimal("4"), [4], None, None),
    }
    assert _ttm_sum(complete, 2025, "Q4") == (Decimal("10"), [1, 2, 3, 4])

    incomplete = dict(complete)
    incomplete.pop((2025, "Q2"))
    assert _ttm_sum(incomplete, 2025, "Q4") == (None, [])


@pytest.mark.unit
def test_growth_yoy_cagr_and_invalid_bases():
    assert _growth_value(Decimal("120"), Decimal("100"), 1) == (Decimal("0.2"), None)
    cagr, reason = _growth_value(Decimal("1331"), Decimal("1000"), 3)
    assert cagr.quantize(Decimal("0.0000001")) == Decimal("0.1000000")
    assert reason is None
    assert _growth_value(Decimal("10"), Decimal("0"), 1) == (None, "zero_base_value")
    assert _growth_value(Decimal("10"), Decimal("-10"), 3) == (
        None,
        "negative_ratio_undefined_cagr",
    )


@pytest.mark.unit
def test_growth_immaterial_prior_base_is_nulled_not_computed():
    """Root-cause fix, 2026-09-27 (Infleqtion/de-SPAC finding): a tiny
    non-zero prior-period base (e.g. a pre-merger SPAC shell's trivial
    quarterly net_income) must not produce a mathematically-correct but
    economically-meaningless multi-thousand-percent growth figure."""
    # Infleqtion's real shape: Q3 2024 shell net_income = -$69,
    # Q3 2025 real operating-company net_income = -$33,384,811.
    value, reason = _growth_value(
        Decimal("-33384811"), Decimal("-69"), 1, Decimal("1000000")
    )
    assert value is None
    assert reason == "immaterial_prior_base"

    # A materially-sized prior base still computes normally, floor or not.
    value, reason = _growth_value(Decimal("120"), Decimal("100"), 1, Decimal("1"))
    assert value == Decimal("0.2")
    assert reason is None

    # Default floor (0) preserves the original, pre-fix behavior exactly.
    assert _growth_value(Decimal("10"), Decimal("5"), 1) == (Decimal("1"), None)


@pytest.mark.unit
def test_concept_materiality_floors_cover_every_growth_metric_concept():
    from scrooner_pipeline.mapper.ttm import GROWTH_METRICS

    concepts_used = {concept_name for concept_name, _lag in GROWTH_METRICS.values()}
    assert concepts_used <= set(CONCEPT_MATERIALITY_FLOORS)


def _chain_facts(rows, alts=None):
    """FactsByPeriod from (fy, fp, value, start, end) rows in the loader's order (latest end first, the earliest kept)."""
    from scrooner_pipeline.mapper.ttm import FactsByPeriod

    out = FactsByPeriod(
        ((fy, fp), (Decimal(v), [i], s, e)) for i, (fy, fp, v, s, e) in enumerate(rows)
    )
    out.alts = {}
    for i, (fy, fp, v, s, e) in enumerate(rows):
        out.alts.setdefault((fy, fp), []).append((Decimal(v), [i], s, e))
    out.durations = []
    return out


@pytest.mark.unit
def test_ttm_chain_resolves_a_shared_fiscal_label_by_dates_and_rejects_a_gap():
    """M3 dry run 2026-12-25 (66 TTM value diffs): Micron labels the quarter ending 2023-11-30 FY2023 Q1, beside the true FY2023
    Q1 ending 2022-12-01, and Apple FY2021's Q4 carries (2022, Q4). The sum must take the quarter that chains to the anchor, on
    either path; a label whose only period does not chain (the true one is not served) is not summed (a gap is no TTM)."""
    from datetime import date as d

    q = [
        (2022, "Q3", "4", d(2022, 3, 4), d(2022, 6, 2)),
        (2022, "Q4", "2", d(2022, 6, 3), d(2022, 9, 1)),
        # the wrong period listed first: it is the one the dict's last-wins would otherwise leave when read in that order
        (2023, "Q1", "999", d(2023, 9, 1), d(2023, 11, 30)),
        (2023, "Q1", "1", d(2022, 9, 2), d(2022, 12, 1)),
        (2023, "Q2", "3", d(2022, 12, 2), d(2023, 3, 2)),
    ]
    facts = _chain_facts(q)
    facts[(2023, "Q1")] = (Decimal("999"), [2], d(2023, 9, 1), d(2023, 11, 30))
    assert _ttm_sum(facts, 2023, "Q2")[0] == Decimal("10")  # 4 + 2 + 1 + 3, not 999
    only_wrong = _chain_facts([r for r in q if r[2] != "1"])
    assert _ttm_sum(only_wrong, 2023, "Q2") == (
        None,
        [],
    )  # gap: no sum over a non-contiguous chain
