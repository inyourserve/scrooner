"""X142 split-rebased share counts (resolver .95, flag split_basis_derived) fit ONE registry step,
derived:split_rebased(<ratio>, <split filing accession>), are served by structural_direct as the printed count times the
ratio, and are checked against their cited (pre-split) filing divided back. LRCX FY2015: 159,629,000 printed in the FY2015
10-K, 10-for-1 split evidenced by the FY2025 10-K 0000707549-25-000075, served 1,596,290,000 beside the post-split FY2023
1,354,715,000; never the pre-split print beside the post-split one, and never a class-sum badge on a single-class company."""

from dataclasses import replace
from datetime import date
from decimal import Decimal as D

import pytest
from scrooner_pipeline.certification import display_cert as dc
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.metrics import registry as reg

WHY = (
    "WeightedAverageNumberOfDilutedSharesOutstanding=177067000.0000 [R2.htm:21] | why: IS face "
    "WeightedAverageNumberOfDilutedSharesOutstanding; split basis (X142): filed 2015-08-13 before 1 stock split(s) "
    "(10-for-1 between 2024-08-29 and 2025-08-11 [pair:shares_outstanding:0000707549-24-000106>0000707549-25-000075; "
    "pair:weighted_basic_shares:0000707549-23-000102>0000707549-25-000075]): the mapped value 177067000 x 10 = "
    "1770670000 on the post-split basis (derived; EPS is never scaled)"
)
BADGE = "derived:split_rebased(10, 0000707549-25-000075)"


def _row(flags="roles;split_basis_derived", nodes=WHY):
    return {"decision": "derived_not_printed", "flags": flags, "nodes": nodes}


@pytest.mark.parametrize("dp", ["weighted_basic_shares", "weighted_diluted_shares"])
def test_a_split_rebased_count_fits_its_own_step(dp):
    assert reg.badge_for(dp, "general", _row()) == BADGE
    # no ratio or split filing in the text: undecided (OPEN), never another derived step
    with pytest.raises(reg.BadgeUndecided):
        reg.badge_for(dp, "general", _row(nodes="X=1 [R2.htm:3]"))


def test_a_single_class_count_never_takes_the_class_sum_step():
    # LRCX diluted FY2015-22 carried derived:class_a_diluted+class_c_diluted: the only non-sum derived step, taken for
    # any derived row. Without class members in its nodes the row fits no step.
    row = _row(
        flags="roles",
        nodes="WeightedAverageNumberOfDilutedSharesOutstanding=1 [R2.htm:21]",
    )
    with pytest.raises(reg.BadgeUndecided):
        reg.badge_for("weighted_diluted_shares", "general", row)
    goog = _row(
        flags="roles",
        nodes="WeightedAverageNumberOfDilutedSharesOutstanding[StatementClassOfStockAxis=CommonClassAMember]=1 [R4.htm:30]",
    )
    assert (
        reg.badge_for("weighted_diluted_shares", "general", goog)
        == "derived:class_a_diluted+class_c_diluted"
    )


def test_structural_direct_serves_the_printed_count_times_the_ratio(monkeypatch):
    from scrooner_pipeline.mapper import structural_direct as sd
    from scrooner_pipeline.mapper import structural_loader as sl

    tag = "WeightedAverageNumberOfDilutedSharesOutstanding"
    c = sl.Claim(
        ticker="LRCX",
        cik="0000707549",
        data_point="weighted_diluted_shares",
        decision="not_presented",
        parts=(),
        stmts=("",),
        locs=((None, None),),
        accession="0001193125-15-290023",
        period_end=date(2015, 6, 28),
        path=WHY,
        value="1770670000",
        flags="roles;split_basis_derived",
        node_values=("177067000.0000",),
        derived_parts=((1, None, tag),),
        derived_locs=((2, 21),),
    )
    assert sd.derived_claim(c)
    d = replace(c, decision=sd.DERIVED, parts=c.derived_parts, locs=c.derived_locs)
    assert sd.derived_problem(d) is None
    v, ev = sd.derived_value(d, [D(177067000)])
    assert v == D(1770670000) and "x 10" in ev
    # another element is no printed count of the data point
    bad = replace(d, parts=((1, None, "CommonStockSharesOutstanding"),))
    assert "not the printed count" in (sd.derived_problem(bad) or "")
    # no ratio in the text: not servable
    assert sd.derived_problem(replace(d, path="no ratio")) is not None


def _cell(value, badge):
    return dc.Cell(
        data_point="weighted_diluted_shares",
        fiscal_year="2015",
        period_end="2015-06-28",
        display="SHOWN_VALUE",
        value=D(value),
        accession="0001193125-15-290023",
        r_page="R2",
        tag="WeightedAverageNumberOfDilutedSharesOutstanding",
        badge=badge,
    )


def test_the_census_checks_the_cited_print_times_the_ratio():
    assert dck.split_ratio(BADGE) == D(10) and dck.split_ratio("as_printed") is None
    fact = dc.Fact(
        "0001193125-15-290023",
        "WeightedAverageNumberOfDilutedSharesOutstanding",
        "2015-06-28",
        4,
        "",
        D(177067000),
        ("R2",),
    )
    assert dc.check_cell(_cell("1770670000", BADGE), [fact]).result == "MATCH"
    assert dc.check_cell(_cell("1770670001", BADGE), [fact]).result == "MISMATCH"
    # the same shown value without the split badge is the pre-split print shown on the wrong basis
    assert dc.check_cell(_cell("1770670000", "as_printed"), [fact]).result == "MISMATCH"


def _so_claim(parts, values, flags, locs):
    from scrooner_pipeline.mapper import structural_direct as sd
    from scrooner_pipeline.mapper import structural_loader as sl

    c = sl.Claim(
        ticker="LRCX",
        cik="0000707549",
        data_point="shares_outstanding",
        decision="not_presented",
        parts=(),
        stmts=("",),
        locs=((None, None),),
        accession="0001193125-15-290023",
        period_end=date(2015, 6, 28),
        path=WHY.replace("177067000 x 10 = 1770670000", "158531000 x 10 = 1585310000"),
        flags=flags,
        node_values=values,
        derived_parts=parts,
        derived_locs=locs,
    )
    assert sd.derived_claim(c)
    return replace(c, decision=sd.DERIVED, parts=c.derived_parts, locs=c.derived_locs)


def test_shares_outstanding_is_re_based_like_the_weighted_counts():
    # decision 2026-12-22: the instant count too, under the same conditions (a printed page, a plain ratio)
    from scrooner_pipeline.mapper import structural_direct as sd

    assert reg.badge_for("shares_outstanding", "general", _row()) == BADGE
    one = _so_claim(
        ((1, None, "CommonStockSharesOutstanding"),),
        ("158531000",),
        "bs_family;split_basis_derived",
        ((4, 9),),
    )
    assert sd.derived_problem(one) is None
    assert sd.derived_value(one, [D(158531000)])[0] == D(1585310000)
    # no printed page (a parenthetical locator only): OPEN, never the pre-split print
    assert "R page" in (sd.derived_problem(replace(one, locs=((None, None),))) or "")
    # the ruled issued-less-treasury pair is re-based as a whole
    pair = _so_claim(
        ((1, None, "CommonStockSharesIssued"), (-1, None, "TreasuryStockCommonShares")),
        ("200000000", "41469000"),
        "derived_issued_less_treasury;split_basis_derived",
        ((4, 9), (4, 10)),
    )
    assert sd.derived_problem(pair) is None
    assert sd.derived_value(pair, [D(200000000), D(41469000)])[0] == D(1585310000)
    # a pair that is not the ruled one (minus part not treasury shares) is not servable, split or not
    wrong = replace(
        pair, parts=((1, None, "CommonStockSharesIssued"), (-1, None, "Goodwill"))
    )
    assert "not the ruled pair" in (sd.derived_problem(wrong) or "")
