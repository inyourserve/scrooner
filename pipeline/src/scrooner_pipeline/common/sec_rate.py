"""ONE SEC request budget for every caller on this machine: 2 requests per second in total (founder, 2026-11-17;
root CLAUDE.md hard rule), whatever a setting, an env override or a tool's own pacing says.

Stdlib only at import time (no settings, no httpx), so the standalone data-team tools (instance_evidence.py,
text_disclosure.py, lease_instances.py, the exam fetchers) import it under the system python3 as well. Every SEC caller
takes its limiter from here: common.sec_client.SECClient, fsn_store.edgar_fetch.EdgarClient and the tools through
data-team/tags/line_map/tools/sec_pace.py.

Two budgets:
  - this machine: one flock-protected state file (common.rate_limiter), so N processes share it (2/s);
  - across GitHub runners, where each machine has its own file: a runner in GitHub Actions also takes every request
    through ONE Postgres advisory lock held for 1/SHARED_RPS (PgSecGate; no table), so all such jobs together start at
    most SHARED_RPS requests a second however many run. A job with no database secret sets SCROONER_SEC_RUNNER_RPS
    instead, a fixed share of CI_STATIC_RESERVE_RPS. SHARED_RPS + CI_STATIC_RESERVE_RPS = the ceiling
    (pipeline/tests/unit/test_sec_rate_workflows.py adds up the workflows' shares). A GitHub job with neither a database
    nor a share fails at its first request: never a silent own budget.
Outside this: sessions on a developer machine (their own 2/s file), which the CI budget cannot see.

CLI (the agents' one door to sec.gov; replaces the scratchpad `secfetch` helper):
    PYTHONPATH=pipeline/src python3 -m scrooner_pipeline.common.sec_rate fetch URL OUTFILE
    python3 -I data-team/tags/line_map/tools/sec_pace.py fetch URL OUTFILE      (same, under an isolated python3)
sec.gov hosts only; waits on the shared budget; declared User-Agent from SEC_USER_AGENT or pipeline/.env; an OUTFILE
that already exists and is non-empty is never refetched.
"""

from __future__ import annotations

import gzip
import os
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any

from scrooner_pipeline.common.rate_limiter import CrossProcessRateLimiter

SEC_RATE_CEILING = (
    2.0  # requests per second, in total, every process and tool on the machine
)
CI_STATIC_RESERVE_RPS = 0.8  # for the GitHub jobs without a database (their SCROONER_SEC_RUNNER_RPS add up to it at most)
SHARED_RPS = SEC_RATE_CEILING - CI_STATIC_RESERVE_RPS  # every other GitHub job together
SEC_LOCK_KEY = 0x5EC0_0002  # pg advisory lock key of the cross-runner budget

LOCK_PATH = (
    Path(os.environ.get("SCROONER_SEC_LOCK_PATH") or tempfile.gettempdir())
    / "scrooner_sec_rate_limiter.lock"
)


class PgSecGate:
    """The cross-runner budget: one transaction-scoped advisory lock, held for 1/rps before the request starts, so
    request starts of every holder of the database are spaced by 1/rps. Transaction scoped, so it works through the
    transaction pooler. A database error is raised (after one reconnect): no request goes out without the gate."""

    def __init__(self, url: str, rps: float = SHARED_RPS):
        self._url = url
        self._interval = 1.0 / rps
        self._conn: Any = None  # psycopg.Connection, opened on the first request
        self._lock = threading.Lock()

    def _take(self) -> None:
        import psycopg

        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(
                self._url, autocommit=True, connect_timeout=30, prepare_threshold=None
            )
        with self._conn.transaction():
            self._conn.execute("set local statement_timeout = '120s'")
            self._conn.execute("select pg_advisory_xact_lock(%s)", (SEC_LOCK_KEY,))
            self._conn.execute("select pg_sleep(%s)", (self._interval,))

    def wait(self) -> None:
        import psycopg

        with self._lock:
            try:
                self._take()
            except (
                psycopg.OperationalError
            ) as exc:  # an idle connection the pooler dropped
                print(
                    f"sec_rate: gate connection lost ({type(exc).__name__}), reconnecting",
                    file=sys.stderr,
                )
                if self._conn is not None:
                    self._conn.close()
                self._conn = None
                self._take()


_gates: dict[str, PgSecGate] = {}


def _gate() -> PgSecGate:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if not url:
        raise RuntimeError(
            "SEC request in GitHub Actions with neither DATABASE_URL (the shared budget) nor SCROONER_SEC_RUNNER_RPS "
            "(a share of the reserve): see common/sec_rate.py"
        )
    if url not in _gates:
        _gates[url] = PgSecGate(url)
    return _gates[url]


def uses_shared_gate() -> bool:
    """A GitHub Actions job without its own static share. SCROONER_SEC_LIMITER=local is for the test suite."""
    return (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("SCROONER_SEC_LIMITER") != "local"
        and runner_rate() is None
    )


class SharedSecLimiter(CrossProcessRateLimiter):
    """The machine limiter, then the cross-runner gate."""

    def wait(self) -> None:
        super().wait()
        _gate().wait()


def limiter(
    max_per_second: float | None = None, lock_path: Path | None = None
) -> CrossProcessRateLimiter:
    """The shared limiter at `max_per_second` clamped to SEC_RATE_CEILING (None or anything higher = the ceiling) and to
    this runner's static share; in GitHub Actions without a share, also behind the cross-runner gate."""
    rate = SEC_RATE_CEILING if max_per_second is None else float(max_per_second)
    share = runner_rate()
    if share is not None:
        rate = min(rate, share)
    # SCROONER_SEC_JOB_MAX_RPS: an extra per-job cap. It only lowers the rate and, unlike a static share, keeps the job
    # behind the cross-runner gate.
    cap = (os.environ.get("SCROONER_SEC_JOB_MAX_RPS") or "").strip()
    if cap:
        rate = min(rate, float(cap))
    if rate <= 0:
        raise ValueError("SEC rate must be positive")
    cls = SharedSecLimiter if uses_shared_gate() else CrossProcessRateLimiter
    return cls(min(rate, SEC_RATE_CEILING), lock_path or LOCK_PATH)


_shared: CrossProcessRateLimiter | None = None


def wait() -> None:
    """Block until the next request fits the budget. The entry point for callers without a client object."""
    global _shared
    if _shared is None:
        _shared = limiter(runner_rate())
    _shared.wait()


def runner_rate() -> float | None:
    """SCROONER_SEC_RUNNER_RPS: the static share of a GitHub job that has no database. It can only lower the rate
    (limiter() clamps anything higher to the ceiling); unset or empty = no static share."""
    env = (os.environ.get("SCROONER_SEC_RUNNER_RPS") or "").strip()
    return float(env) if env else None


SEC_URL_PREFIXES = (
    "https://www.sec.gov/",
    "https://data.sec.gov/",
    "https://efts.sec.gov/",
)
_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"  # pipeline/.env


def user_agent() -> str:
    """The declared SEC User-Agent (doc 07): SEC_USER_AGENT, else pipeline/.env. Never printed."""
    ua = os.environ.get("SEC_USER_AGENT")
    if ua:
        return ua
    if _ENV_FILE.exists():
        for line in _ENV_FILE.read_text().splitlines():
            if line.startswith("SEC_USER_AGENT="):
                ua = line.split("=", 1)[1].strip().strip('"').strip("'")
                if ua:
                    return ua
    raise SystemExit("SEC_USER_AGENT is not declared (environment or pipeline/.env)")


def fetch(url: str, timeout: float = 60) -> bytes:
    """GET one sec.gov URL through the shared budget, gzip-decoded. The stdlib fetch for tools without a client."""
    if not url.startswith(SEC_URL_PREFIXES):
        raise ValueError(f"sec.gov only: {url}")
    wait()
    req = urllib.request.Request(
        url, headers={"User-Agent": user_agent(), "Accept-Encoding": "gzip"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
    return data


def fetch_to(url: str, out: Path) -> bool:
    """Fetch `url` into `out` unless `out` already holds it (never refetch). True when a request was made."""
    out = Path(out)
    if out.exists() and out.stat().st_size > 0:
        return False
    data = fetch(url)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(out)
    return True


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3 or args[0] != "fetch":
        print("usage: sec_rate fetch URL OUTFILE", file=sys.stderr)
        return 2
    url, out = args[1], Path(args[2])
    try:
        fetched = fetch_to(url, out)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(("fetched" if fetched else "cached"), out, out.stat().st_size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
