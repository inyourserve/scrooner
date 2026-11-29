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


IDENT = {"approver": "Ritwik (cloud)", "claude_session_url": "S1"}


def _sel(approver, session, refused):
    rows = [reg("X", "d", "PASS", A)]
    return select(
        rows,
        {},
        names(("X", A)),
        lambda n: approver,
        lambda t, h: session,
        IDENT,
        refused,
    )


def test_identity_required_for_load():
    r: list = []
    assert [g[0] for g in _sel("Ritwik (cloud)", "S1", r)] == ["X"] and not r


def test_pass_row_from_another_session_or_approver_is_refused():
    for ap, se in (
        ("Ritwik (cloud)", "S2"),
        ("Ritwik (cloud)", None),
        ("scrooner-data-verifier (agent)", "S1"),
    ):
        r: list = []
        assert _sel(ap, se, r) == [] and [x[0] for x in r] == ["X"]


def test_doc02_names_the_configured_identity():
    from scrooner_pipeline.certification.certificate_autoload import ROOT, identity

    doc = (ROOT / "doc/foundational/02_Scrooner_Decision_Register.md").read_text()
    assert identity()["approver"] in doc and identity()["claude_session_url"] in doc
    assert "certificate autoload" in doc and "load any certificate Ritwik passes" in doc


def test_withdrawal_rows_opened_for_db_valid_unbacked_cert():
    from scrooner_pipeline.certification.registry_check import compare, exception_rows

    rows = [reg("MO", "2026-11-22", "PASS", A), reg("MO", "2026-11-30", "FAIL", B)]
    out = exception_rows(compare({"MO": [A]}, rows), rows)
    assert [(o.ticker, o.root_cause_family) for o in out] == [
        ("MO", "cert_withdrawal:NOT_PASS")
    ]
    assert (
        exception_rows(compare({}, [reg("J", "d", "PASS", A)]), []) == []
    )  # NOT_LOADED is not a withdrawal
