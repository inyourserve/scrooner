from scrooner_pipeline.certification.registry_check import compare

A, B = "a" * 64, "b" * 64


def reg(t, d, v, h):
    return {"ticker": t, "date": d, "verdict": v, "coverage_sha256": h}


def test_clean():
    assert (
        compare(
            {"JNJ": [A]},
            [reg("JNJ", "2026-11-22", "PASS", A), reg("BA", "2026-11-30", "FAIL", B)],
        )
        == []
    )


def test_stale_hash_uses_latest_pass():
    rows = [reg("JNJ", "2026-11-22", "PASS", A), reg("JNJ", "2026-11-29", "PASS", B)]
    assert [m[1] for m in compare({"JNJ": [A]}, rows)] == ["STALE_HASH"]
    assert compare({"JNJ": [B]}, rows) == []


def test_latest_non_pass_with_valid_cert():
    rows = [reg("MO", "2026-11-22", "PASS", A), reg("MO", "2026-11-30", "FAIL", B)]
    assert [m[1] for m in compare({"MO": [A]}, rows)] == ["NOT_PASS"]
    assert compare({}, rows) == []


def test_no_registry_multi_and_not_loaded():
    assert [m[1] for m in compare({"X": [A]}, [])] == ["NO_REGISTRY"]
    assert [m[1] for m in compare({"J": [A, B]}, [reg("J", "d", "PASS", A)])] == [
        "MULTI_HASH"
    ]
    assert [m[1] for m in compare({}, [reg("J", "d", "PASS", A)])] == ["NOT_LOADED"]
