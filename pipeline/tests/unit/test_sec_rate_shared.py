"""The shared SEC gate (audit 2026-12-25 row 30; rulings 2026-12-27): GitHub runners and developer machines share no
file, only the database."""

import sys
import threading
import time
from pathlib import Path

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


SHARED_URL = "postgresql://u:p@db.example.invalid:6543/postgres"


@pytest.fixture
def dev(monkeypatch, tmp_path):
    """A developer machine: not Actions, no test override, no .env of its own."""
    for name in (
        "GITHUB_ACTIONS",
        "SCROONER_SEC_LIMITER",
        "SCROONER_SEC_RUNNER_RPS",
        "SCROONER_SEC_JOB_MAX_RPS",
        "DATABASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sec_rate, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(sec_rate, "_CHECKOUT", tmp_path / "co")
    monkeypatch.setattr(sec_rate, "_gates", {})
    return tmp_path


class _Gate:
    def __init__(self):
        self.taken = 0

    def wait(self):
        self.taken += 1


def test_a_developer_machine_with_the_database_takes_the_shared_gate(dev, monkeypatch):
    (dev / ".env").write_text(f"DATABASE_URL={SHARED_URL}\n")
    gate = _Gate()
    monkeypatch.setattr(sec_rate, "_new_gate", lambda url: gate)
    lim = sec_rate.limiter(2, dev / "a.lock")
    lim.wait()
    assert gate.taken == 1 and lim._min_interval == 0.5


def test_a_developer_setting_a_runner_share_still_takes_the_gate(dev, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", SHARED_URL)
    monkeypatch.setenv("SCROONER_SEC_RUNNER_RPS", "2")
    assert isinstance(sec_rate.limiter(2, dev / "a.lock"), sec_rate.SharedSecLimiter)


def test_a_worktree_reads_the_main_checkouts_env(dev):
    main = dev / "main"
    (main / "pipeline").mkdir(parents=True)
    (main / "pipeline" / ".env").write_text(f'DATABASE_URL="{SHARED_URL}"\n')
    (dev / "co").mkdir()
    (dev / "co" / ".git").write_text(f"gitdir: {main}/.git/worktrees/x\n")
    assert sec_rate.database_url() == SHARED_URL


def test_a_scratch_database_is_not_the_shared_budget(dev, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u@127.0.0.1:5432/scratch")
    assert sec_rate.database_url() == ""
    (dev / ".env").write_text(f"DATABASE_URL={SHARED_URL}\n")
    assert sec_rate.database_url() == SHARED_URL


def test_without_a_database_the_machine_paces_at_half_a_request_a_second(dev):
    lim = sec_rate.limiter(2, dev / "a.lock")
    assert type(lim) is sec_rate.CrossProcessRateLimiter
    assert lim._min_interval == 2.0


def test_an_unreachable_database_falls_back_to_half_a_request_a_second(
    dev, monkeypatch, capsys
):
    monkeypatch.setenv("DATABASE_URL", SHARED_URL)
    tries = []

    class Down:
        def wait(self):
            tries.append(1)
            raise OSError("unreachable")

    monkeypatch.setattr(sec_rate, "_new_gate", lambda url: Down())
    lim = sec_rate.limiter(2, dev / "a.lock")
    lim.wait()
    start = time.monotonic()
    lim.wait()
    assert time.monotonic() - start >= 1.9
    assert tries == [1]  # not retried on every request
    assert "0.5/s" in capsys.readouterr().err


def test_in_actions_a_failed_gate_sends_nothing(actions, monkeypatch, tmp_path):
    class Down:
        def wait(self):
            raise OSError("unreachable")

    monkeypatch.setattr(sec_rate, "_gate", Down)
    with pytest.raises(OSError):
        sec_rate.limiter(2, tmp_path / "a.lock").wait()


def test_a_python_without_psycopg_takes_the_gate_through_the_venv(dev, monkeypatch):
    python = dev / "co" / "pipeline" / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.setitem(sys.modules, "psycopg", None)  # import raises ImportError
    gate = sec_rate._new_gate(SHARED_URL)
    assert isinstance(gate, sec_rate.HelperGate) and gate._python == python


def test_two_clients_together_stay_within_the_total(isolated_database_url):
    """A developer client with psycopg and one through the helper process (the tools' python), at the real SHARED_RPS:
    their grants together are spaced by 1/SHARED_RPS, so the total with the GitHub static shares stays at 2/s."""
    gates = [
        sec_rate.PgSecGate(isolated_database_url),
        sec_rate.HelperGate(isolated_database_url, Path(sys.executable)),
    ]
    for g in gates:
        g.wait()  # connect and start the helper outside the timing
    starts: list[float] = []

    def run(gate):
        for _ in range(4):
            gate.wait()
            starts.append(time.monotonic())

    threads = [threading.Thread(target=run, args=(g,)) for g in gates]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rate = (len(starts) - 1) / (max(starts) - min(starts))
    assert len(starts) == 8
    assert rate <= sec_rate.SHARED_RPS * 1.05
    assert rate + sec_rate.CI_STATIC_RESERVE_RPS <= sec_rate.SEC_RATE_CEILING * 1.03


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
