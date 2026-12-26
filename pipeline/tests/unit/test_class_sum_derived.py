"""Ritwik 2026-12-26: a share count summed across classes with no printed total to tie to is DERIVED, not PROVEN."""

from scrooner_pipeline.mapper import top100_coverage as cov


def _row(badge, cls="PROVEN"):
    return {"class": cls, "reason_code": "", "reason": "", "_badge": badge}


def test_a_class_sum_is_derived_and_a_printed_count_stays_proven():
    summed, printed, held = _row(cov.CLASS_SUM_BADGE), _row("as_printed"), _row(cov.CLASS_SUM_BADGE, "HELD")
    cov.demote_untied_class_sums([summed, printed, held])
    assert (summed["class"], summed["reason_code"]) == ("DERIVED", cov.DERIVED_CODE)
    assert (printed["class"], held["class"]) == ("PROVEN", "HELD")
