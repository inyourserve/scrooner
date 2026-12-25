"""The cross-runner SEC gate (audit 2026-12-25 row 30): runners share no file, only the database."""

import threading
import time

import pytest
from scrooner_pipeline.common import sec_rate


@pytest.fixture
def actions(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("SCROONER_SEC_LIMITER", raising=False)
    monkeypatch.delenv("SCROONER_SEC_RUNNER_RPS", raising=False)


def test_an_actions_job_goes_through_the_gate(actions, monkeypatch, tmp_path):
    taken = []

    class Gate:
        def wait(self):
            taken.append(1)

    monkeypatch.setattr(sec_rate, "_gate", Gate)
    sec_rate.limiter(2, tmp_path / "a.lock").wait()
    assert taken == [1]


def test_a_static_share_lowers_every_client_and_skips_the_gate(
    actions, monkeypatch, tmp_path
):
    monkeypatch.setenv("SCROONER_SEC_RUNNER_RPS", "0.25")
    lim = sec_rate.limiter(2, tmp_path / "a.lock")
    assert lim._min_interval == 4.0
    assert not isinstance(lim, sec_rate.SharedSecLimiter)


def test_no_database_and_no_share_refuses_the_request(actions, monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="SCROONER_SEC_RUNNER_RPS"):
        sec_rate.limiter(2, tmp_path / "a.lock").wait()


def test_off_actions_stays_on_the_machine_limiter(monkeypatch, tmp_path):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("SCROONER_SEC_LIMITER", raising=False)
    assert (
        type(sec_rate.limiter(2, tmp_path / "a.lock"))
        is sec_rate.CrossProcessRateLimiter
    )


def test_separate_connections_share_one_budget(isolated_database_url):
    """Three runners (own connection each), 4 requests each at 5/s: the 12 starts are at least 11 intervals apart in
    total. Without the lock they would finish in about 4 intervals."""
    starts: list[float] = []
    gates = [sec_rate.PgSecGate(isolated_database_url, rps=5) for _ in range(3)]

    def run(gate):
        for _ in range(4):
            gate.wait()
            starts.append(time.monotonic())

    threads = [threading.Thread(target=run, args=(g,)) for g in gates]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(starts) == 12
    assert max(starts) - min(starts) >= 11 * 0.2 * 0.9


def test_a_dropped_gate_connection_is_reopened(isolated_database_url):
    gate = sec_rate.PgSecGate(isolated_database_url, rps=50)
    gate.wait()
    gate._conn.close()
    gate.wait()
    assert not gate._conn.closed
