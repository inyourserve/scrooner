import pytest

from scrooner_pipeline.certification.certificate_autoload import select

A, B = "a" * 64, "b" * 64


def reg(t, d, v, h):
    return {"ticker": t, "date": d, "verdict": v, "coverage_sha256": h}


def names(*pairs):
    return [f"{t}-{h[:12]}.json" for t, h in pairs]


def test_loads_latest_pass_not_in_db():
    rows = [reg("X", "2026-11-22", "PASS", A), reg("X", "2026-11-29", "PASS", B)]
    got = select(rows, {"X": [A]}, names(("X", A), ("X", B)))
    assert got == [("X", B, f"X-{B[:12]}.json")]  # latest hash, never the older one


def test_skips_already_loaded_fail_and_latest_non_pass():
    rows = [
        reg("L", "d1", "PASS", A),
        reg("F", "d1", "FAIL", A),
        reg("M", "2026-11-22", "PASS", A),
        reg("M", "2026-11-30", "FAIL", B),
    ]
    assert select(rows, {"L": [A]}, names(("L", A), ("F", A), ("M", A))) == []


def test_multi_hash_or_not_loaded_is_selected_and_missing_file_raises():
    rows = [reg("J", "d", "PASS", A), reg("K", "d", "PASS", B)]
    got = select(rows, {"J": [A, B]}, names(("J", A), ("K", B)))
    assert [g[0] for g in got] == ["J", "K"]
    with pytest.raises(FileNotFoundError):
        select(rows, {}, names(("J", A)))
