"""Ritwik 2026-12-26: a share count summed across classes with no printed total to tie to is DERIVED, not PROVEN."""

from decimal import Decimal

from scrooner_pipeline.mapper import top100_coverage as cov


def _row(badge, cls="PROVEN"):
    return {"class": cls, "reason_code": "", "reason": "", "_badge": badge}


def test_a_class_sum_is_derived_and_a_printed_count_stays_proven():
    summed, printed, held = _row(cov.CLASS_SUM_BADGE), _row("as_printed"), _row(cov.CLASS_SUM_BADGE, "HELD")
    cov.demote_untied_class_sums([summed, printed, held])
    assert (summed["class"], summed["reason_code"]) == ("DERIVED", cov.DERIVED_CODE)
    assert (printed["class"], held["class"]) == ("PROVEN", "HELD")


def test_a_class_sum_that_ties_to_the_covers_one_total_stays_proven():
    tied = {**_row(cov.CLASS_SUM_BADGE), "accession": "a", "shown_value": "300"}
    untied = {**_row(cov.CLASS_SUM_BADGE), "accession": "b", "shown_value": "300"}
    cov.demote_untied_class_sums([tied, untied], {"a": Decimal(300), "b": Decimal(200)})
    assert (tied["class"], untied["class"]) == ("PROVEN", "DERIVED")
