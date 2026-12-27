"""Population audit: sampling (stratified, seeded, order-free) and the error bounds."""

from __future__ import annotations

import math
import random
import subprocess
import sys
from decimal import Decimal as D
from pathlib import Path

import pytest
from scrooner_pipeline.certification import draw_check as dck
from scrooner_pipeline.certification import population_audit as pa

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/population_audit.py"
STMT = {
    "revenue": "income_statement",
    "total_assets": "balance_sheet",
    "cfo": "cash_flow",
}
RANKS = {1: 5, 2: 450, 3: 3000}  # company 4 is unranked


def _frame(n_years: int = 10) -> list[pa.FrameKey]:
    rows = []
    for cid in (1, 2, 3, 4):
        for dp in STMT:
            for y in range(2015, 2015 + n_years):
                badge = (
                    "derived:x"
                    if (cid + y) % 7 == 0
                    else ("combined:y" if (cid + y) % 5 == 0 else "as_printed")
                )
                rows.append(
                    (
                        cid,
                        dp,
                        f"{y}-12-31",
                        "I" if dp == "total_assets" else "FY",
                        badge,
                    )
                )
    return pa.build_frame(rows, RANKS, STMT)


def test_rank_band_edges() -> None:
    assert pa.rank_band(1) == pa.rank_band(100) == "r0001-0100"
    assert pa.rank_band(101) == pa.rank_band(1000) == "r0101-1000"
    assert pa.rank_band(1001, 5000) == pa.rank_band(5000, 5000) == "r1001-5000"
    assert pa.rank_band(5001, 5000) == pa.rank_band(None) == pa.UNRANKED


def test_badge_class() -> None:
    assert pa.badge_class_of("derived:sum(a)") == "derived"
    assert pa.badge_class_of("combined:Accounts payable") == "combined"
    assert pa.badge_class_of("as_printed") == pa.badge_class_of(None) == "as_printed"


def test_draw_is_seeded_and_order_free() -> None:
    f = _frame()
    a = pa.draw_frame(f, 40, "s1")
    shuffled = list(f)
    random.Random(9).shuffle(shuffled)
    assert pa.draw_frame(shuffled, 40, "s1") == a
    assert pa.draw_frame(f, 40, "s2") != a
    assert pa.frame_sha256(shuffled) == pa.frame_sha256(f)


def test_draw_is_stratified_and_proportional() -> None:
    f = _frame()
    sizes = pa.stratum_sizes(f)
    n = 60
    d = pa.draw_frame(f, n, "seed")
    assert len(d) == n and len(set(d)) == n
    got = pa.stratum_sizes(d)
    assert set(got) == set(sizes)  # every stratum drawn at least once (n >= strata)
    for s, k in got.items():
        assert k <= sizes[s]
        # one guaranteed, the rest within 2 of the proportional share of the remainder
        share = (n - len(sizes)) * (sizes[s] - 1) / (len(f) - len(sizes))
        assert abs(k - 1 - share) < 2
    assert {k.band for k in d} == {
        "r0001-0100",
        "r0101-1000",
        "r1001-5000",
        pa.UNRANKED,
    }


def test_draw_census_when_n_exceeds_frame() -> None:
    f = _frame(2)
    assert sorted(pa.draw_frame(f, 10_000, "s")) == sorted(f)


def test_clopper_pearson_known_values() -> None:
    # zero errors: 1 - 0.05 ** (1 / n)
    for n in (32, 199, 2400):
        assert pa.clopper_pearson_upper(0, n) == pytest.approx(
            1 - 0.05 ** (1 / n), rel=1e-6
        )
    assert pa.clopper_pearson_upper(0, 199) <= 0.015 < pa.clopper_pearson_upper(0, 198)
    # 12 errors in 2,400 (0.5%): exact one-sided 95% upper bound ~0.80%
    assert pa.clopper_pearson_upper(12, 2400) == pytest.approx(0.008, abs=0.0004)
    assert (
        pa.clopper_pearson_upper(5, 5) == 1.0 and pa.clopper_pearson_upper(0, 0) == 1.0
    )


def test_wilson_upper() -> None:
    assert pa.wilson_upper(0, 0) == 1.0
    z = pa.Z_95_ONE_SIDED
    assert pa.wilson_upper(0, 100) == pytest.approx(z * z / (100 + z * z), rel=1e-9)
    k, n = 12, 2400
    p = k / n
    want = (
        p + z * z / (2 * n) + z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    ) / (1 + z * z / n)
    assert pa.wilson_upper(k, n) == pytest.approx(want)
    # both bounds sit above the point estimate and shrink with n
    assert p < pa.wilson_upper(k, n) < pa.wilson_upper(k // 2, n // 2)


def test_tally_counts_reads_apart_and_never_as_matches() -> None:
    res = (
        [("a", dck.AUTO_MATCH)] * 97
        + [("a", dck.AUTO_MISMATCH)] * 1
        + [("b", dck.NEEDS_READ)] * 2
    )
    ts, pooled = pa.tally(res, {"a": 900, "b": 100, "c": 5})
    by = {t.name: t for t in ts}
    assert (pooled.drawn, pooled.match, pooled.mismatch, pooled.needs_read) == (
        100,
        97,
        1,
        2,
    )
    assert pooled.rate == pytest.approx(1 / 98)
    assert by["b"].rate is None and by["b"].decided == 0
    assert by["c"].drawn == 0 and by["c"].population == 5
    assert pooled.upper_bound == pytest.approx(pa.clopper_pearson_upper(3, 100))
    assert pooled.upper_bound > pooled.read_cells_upper_cp
    assert pa.weighted_rate(ts) == pytest.approx(1 / 98)
    bands = pa.roll_up(
        [
            pa.Tally("x|s|derived", 10, 3, 2, 1, 0),
            pa.Tally("x|t|as_printed", 5, 2, 2, 0, 0),
        ],
        1,
    )
    assert [(t.name, t.drawn, t.mismatch) for t in bands] == [("x", 5, 1)]
    assert [t.name for t in pa.roll_up(bands, 0)] == ["x"]


def test_derived_parts_only_for_a_pure_sum_in_one_filing() -> None:
    src = [["CostA", "", "60", "0001-26-1"], ["CostB", "", "40", "0001-26-1"]]
    parts = pa.derived_parts(src, D(100), "R4")
    assert [(p.tag, p.value, p.sign) for p in parts] == [
        ("CostA", D(60), 1),
        ("CostB", D(40), 1),
    ]
    assert (
        pa.derived_parts(src, D(20), "R4") == ()
    )  # a difference is not a pure sum: identity check instead
    assert (
        pa.derived_parts([src[0], ["CostB", "", "40", "0002-26-1"]], D(100), "R4") == ()
    )
    assert pa.derived_parts(src[:1], D(60), "R4") == ()


def test_to_cell_and_cause() -> None:
    c = pa.to_cell(
        (
            1,
            "revenue",
            "2020-12-31",
            "FY",
            "1000",
            "0001-21-1",
            "R4.htm",
            "as_printed",
            "us-gaap:Revenues",
            [],
        )
    )
    assert (c.value, c.r_page, c.tag, c.fiscal_year, c.parts) == (
        D(1000),
        "R4",
        "us-gaap:Revenues",
        "2020",
        (),
    )
    mk = lambda m, f, d="": dck.AutoCheck("revenue", "2020", dck.AUTO_MISMATCH, m, f, d)
    assert pa.cause_of(mk("family", D(-1000)), D(1000)) == "sign (polarity)"
    assert pa.cause_of(mk("family", D(1)), D(1000)) == "scale (x1000 or x1e6)"
    assert (
        pa.cause_of(mk("parts", D(5), "parts sum to 5"), D(1000))
        == "derivation (parts, sum or shape)"
    )
    assert (
        pa.cause_of(mk("label", D(7)), D(1000))
        == "combined line differs from printed label"
    )
    assert (
        pa.cause_of(mk("family", D(990)), D(1000))
        == "different element or period (value differs)"
    )


def test_cover_company_draw_reaches_every_company_and_statement_family() -> None:
    # one large filer beside nine one-cell filers in the same band: the default strata do not reach them all
    rows = [
        (10, dp, f"{y}-12-31", "FY", "as_printed")
        for dp in STMT
        for y in range(1900, 2100)
    ]
    rows += [
        (c, dp, "2020-12-31", "FY", "as_printed") for c in range(11, 20) for dp in STMT
    ]
    f = pa.build_frame(rows, {c: 3000 for c in range(10, 20)}, STMT)
    pairs = {(k.company_id, k.statement) for k in f}
    n = pa.coverage_pairs(f)
    assert n == len(pairs) == 30
    d = pa.draw_frame(f, n, "seed", cover_company=True)
    assert {(k.company_id, k.statement) for k in d} == pairs
    assert pa.draw_frame(list(reversed(f)), n, "seed", cover_company=True) == d
    assert {(k.company_id, k.statement) for k in pa.draw_frame(f, n, "seed")} != pairs


def test_shards_partition_the_covering_draw_by_company() -> None:
    f = _frame()
    pairs = pa.coverage_pairs(f)
    drawn = pa.draw_frame(f, pairs + 20, "s1", cover_company=True)
    assert pa.uncovered_pairs(f, drawn) == []
    parts = [pa.shard_draw(drawn, (i, 3)) for i in (1, 2, 3)]
    assert sorted(k for p in parts for k in p) == sorted(
        drawn
    )  # a partition: nothing lost, nothing twice
    for i, p in enumerate(parts, 1):
        assert all(k.company_id % 3 == i - 1 for k in p)
    assert pa.parse_shard(None) == (1, 1) and pa.parse_shard("2/4") == (2, 4)
    for bad in ("0/4", "5/4", "1/5"):
        with pytest.raises(ValueError):
            pa.parse_shard(bad)


def test_bound_is_finite_at_large_n() -> None:
    # comb(14002, i) as an integer overflowed float (audit row 25)
    up = pa.clopper_pearson_upper(240, 14002)
    assert 240 / 14002 < up < 0.02
    assert up == pytest.approx(pa.wilson_upper(240, 14002), rel=0.02)


def _cells_csv(tmp_path, rows: list[tuple[str, str]]):
    f = tmp_path / "cells.csv"
    f.write_text(
        "stratum,outcome,read_verdict\n" + "".join(f"s,{o},{v}\n" for o, v in rows)
    )
    return f


def _run(cells) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--from-cells", str(cells)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_program_fails_while_unread_cells_put_the_bound_above_the_bar(tmp_path) -> None:
    # 390 matches and 10 unread: 0 wrong of the read cells, but the bound must count the 10 (audit row 25)
    rows = [(dck.AUTO_MATCH, "")] * 390 + [(dck.NEEDS_READ, "")] * 10
    r = _run(_cells_csv(tmp_path, rows))
    assert r.returncode == 1, r.stdout + r.stderr
    assert "unread 10" in r.stdout and "ABOVE the 1.5% bar" in r.stdout


def test_program_passes_once_the_reads_match(tmp_path) -> None:
    rows = [(dck.AUTO_MATCH, "")] * 390 + [(dck.NEEDS_READ, "MATCH")] * 10
    r = _run(_cells_csv(tmp_path, rows))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "unread 0" in r.stdout and "within the 1.5% bar" in r.stdout


def test_a_read_mismatch_counts_as_an_error() -> None:
    _t, pooled = pa.score_cells(
        [
            {"stratum": "s", "outcome": dck.NEEDS_READ, "read_verdict": "MISMATCH"},
            {"stratum": "s", "outcome": dck.AUTO_MISMATCH, "read_verdict": "MATCH"},
            {"stratum": "s", "outcome": dck.NEEDS_READ, "read_verdict": "REVIEW"},
        ]
    )
    assert (pooled.match, pooled.mismatch, pooled.needs_read) == (1, 1, 1)
