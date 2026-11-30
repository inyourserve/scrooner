"""A tab inside a free-text column (dim.segments) must not break the shard (run 46296667041, 2026-11-29)."""

import subprocess
from pathlib import Path

import pytest

from scrooner_pipeline.fsn_store.company_dir import repair_fields, zst_rows


def test_repair_folds_the_tab_into_the_free_text_column():
    header = ["dimhash", "segments", "segt"]
    assert repair_fields("dim", header, ["h", "A=B", "C=D", "1"]) == ["h", "A=B C=D", "1"]
    assert repair_fields("dim", header, ["h", "A=B", "1"]) == ["h", "A=B", "1"]
    assert repair_fields("dim", header, ["h", "A=B"]) == ["h", "A=B", ""]


def test_zst_rows_reads_a_dim_row_with_a_tab_in_segments(tmp_path: Path):
    if subprocess.run(["which", "zstd"], capture_output=True).returncode:
        pytest.skip("zstd not installed")
    raw = b"dimhash\tsegments\tsegt\nh1\tAxis=Mem\tber\t0\nh2\tAxis=Ok\t0\n"
    f = tmp_path / "2020q1_dim.tsv.zst"
    f.write_bytes(subprocess.run(["zstd", "-q", "-c"], input=raw, capture_output=True).stdout)
    rows = list(zst_rows(f))
    assert rows == [
        {"dimhash": "h1", "segments": "Axis=Mem ber", "segt": "0"},
        {"dimhash": "h2", "segments": "Axis=Ok", "segt": "0"},
    ]


def test_first_per_key_drops_a_repeated_report_row():
    from scrooner_pipeline.fsn_store.load import _first_per_key

    rows = [{"adsh": "a", "report": "21", "n": 1}, {"adsh": "a", "report": "21", "n": 2}, {"adsh": "a", "report": "22", "n": 3}]
    assert [r["n"] for r in _first_per_key(rows, lambda r: (r["adsh"], r["report"]))] == [1, 3]
