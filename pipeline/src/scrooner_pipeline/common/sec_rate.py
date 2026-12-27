"""ONE SEC request budget across every reader: 2 requests per second in total (founder, 2026-11-17; root CLAUDE.md
hard rule), whatever a setting, an env override or a tool's own pacing says.

Stdlib only at import time (no settings, no httpx), so the standalone data-team tools (instance_evidence.py,
text_disclosure.py, lease_instances.py, the exam fetchers) import it under the system python3 as well. Every SEC caller
takes its limiter from here: common.sec_client.SECClient, fsn_store.edgar_fetch.EdgarClient and the tools through
data-team/tags/line_map/tools/sec_pace.py.

ONE shared budget (founder order; rulings 2026-12-27):
  - everyone with the database, GitHub runners AND developer machines, takes every request through ONE Postgres
    advisory lock held for 1/SHARED_RPS (PgSecGate; no table), so all of them together start at most SHARED_RPS
    requests a second however many run. Under a python without psycopg (the tools' system python3) a helper process of
    the repo's pipeline/.venv takes the gate;
  - a GitHub job with no database secret sets SCROONER_SEC_RUNNER_RPS instead, a fixed share of CI_STATIC_RESERVE_RPS.
    SHARED_RPS + CI_STATIC_RESERVE_RPS = the ceiling (pipeline/tests/unit/test_sec_rate_workflows.py adds up the
    workflows' shares). A GitHub job with neither a database nor a share fails at its first request;
  - a developer machine or cloud session whose database is missing or unreachable falls back to its own flock at
    NO_DB_RPS (common.rate_limiter), with a line on stderr. That machine is then outside the shared budget.
Every process also passes this machine's flock (common.rate_limiter). A checkout older than this module's version still
paces on its flock alone.

CLI (the agents' one door to sec.gov; replaces the scratchpad `secfetch` helper):
    PYTHONPATH=pipeline/src python3 -m scrooner_pipeline.common.sec_rate fetch URL OUTFILE
    python3 -I data-team/tags/line_map/tools/sec_pace.py fetch URL OUTFILE      (same, under an isolated python3)
sec.gov hosts only; waits on the shared budget; declared User-Agent from SEC_USER_AGENT or pipeline/.env; an OUTFILE
that already exists and is non-empty is never refetched.
"""

from __future__ import annotations

import gzip
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from scrooner_pipeline.common.rate_limiter import CrossProcessRateLimiter

SEC_RATE_CEILING = (
    2.0  # requests per second, in total, every process and tool on the machine
)
CI_STATIC_RESERVE_RPS = 0.8  # for the GitHub jobs without a database (their SCROONER_SEC_RUNNER_RPS add up to it at most)
SHARED_RPS = (
    SEC_RATE_CEILING - CI_STATIC_RESERVE_RPS
)  # everyone with the database, together
NO_DB_RPS = 0.5  # a developer machine or cloud session without the database
SEC_LOCK_KEY = 0x5EC0_0002  # pg advisory lock key of the shared budget
GATE_STATEMENT_TIMEOUT = "30s"  # covers the queue for the lock, then one interval
GATE_RETRY_AFTER = (
    60.0  # seconds a developer machine stays on NO_DB_RPS before trying the gate again
)

_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"  # pipeline/.env
_CHECKOUT = Path(__file__).resolve().parents[4]

LOCK_PATH = (
    Path(os.environ.get("SCROONER_SEC_LOCK_PATH") or tempfile.gettempdir())
    / "scrooner_sec_rate_limiter.lock"
)


class PgSecGate:
    """The shared budget: one transaction-scoped advisory lock, held for 1/rps before the request starts, so request
    starts of every holder of the database are spaced by 1/rps. The whole transaction is sent as one query: one round
    trip, and the lock is held for the interval only, however far the client is. Transaction scoped, so it works through
    the transaction pooler. A database error is raised (after one reconnect): no request goes out through a failed
    gate."""

    def __init__(self, url: str, rps: float = SHARED_RPS):
        self._url = url
        self._interval = 1.0 / rps
        self._conn: Any = None  # psycopg.Connection, opened on the first request
        self._lock = threading.Lock()

    def _take(self) -> None:
        import psycopg

        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(
                self._url, autocommit=True, connect_timeout=15, prepare_threshold=None
            )
        self._conn.execute(
            f"begin; set local statement_timeout = '{GATE_STATEMENT_TIMEOUT}'; "
            f"select pg_advisory_xact_lock({SEC_LOCK_KEY}); select pg_sleep({self._interval:.6f}); commit"
        )

    def _drop(self) -> None:
        if self._conn is not None:
            self._conn.close()
        self._conn = None

    def wait(self) -> None:
        import psycopg

        with self._lock:
            try:
                self._take()
            except (
                psycopg.OperationalError
            ) as exc:  # an idle connection the pooler dropped, or a long queue
                print(
                    f"sec_rate: gate failed ({type(exc).__name__}), reconnecting",
                    file=sys.stderr,
                )
                self._drop()
                try:
                    self._take()
                except psycopg.Error:
                    self._drop()
                    raise


_HELPER = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from scrooner_pipeline.common import sec_rate; sec_rate.serve_gate()"
)


def serve_gate() -> None:
    """The helper's loop: one gate grant per input line, answered "ok" or "err <type>". Ends with its parent."""
    gate = PgSecGate(os.environ["DATABASE_URL"])
    for _ in sys.stdin:
        try:
            gate.wait()
            print("ok", flush=True)
        except Exception as exc:  # noqa: BLE001  the type only: a message can carry the URL
            print(f"err {type(exc).__name__}", flush=True)


class HelperGate:
    """PgSecGate for a python without psycopg: a child process of a python that has it takes the gate."""

    def __init__(self, url: str, python: Path):
        self._url = url
        self._python = python
        self._proc: Any = None
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                src = str(Path(__file__).resolve().parents[2])
                self._proc = subprocess.Popen(
                    [str(self._python), "-I", "-c", _HELPER, src],
                    env={**os.environ, "DATABASE_URL": self._url},
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    text=True,
                )
            self._proc.stdin.write("\n")
            self._proc.stdin.flush()
            answer = self._proc.stdout.readline().strip()
            if answer != "ok":
                raise RuntimeError(f"gate helper: {answer or 'ended'}")


def _checkouts() -> list[Path]:
    """This checkout, then (from a git worktree, which has no .env and no .venv) the main one."""
    roots = [_CHECKOUT]
    dot_git = _CHECKOUT / ".git"
    if dot_git.is_file():
        git_dir = Path(dot_git.read_text().partition("gitdir:")[2].strip())
        if git_dir.parent.name == "worktrees":
            roots.append(git_dir.parent.parent.parent)
    return roots


def _env_value(path: Path, name: str) -> str:
    if path.exists():
        for line in path.read_text().splitlines():
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def on_actions() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


def database_url() -> str:
    """The database that holds the shared budget, "" when this caller has none. In GitHub Actions: DATABASE_URL.
    Elsewhere: DATABASE_URL, else pipeline/.env, skipping a database on this machine (a scratch database would be a
    private budget)."""
    env = (os.environ.get("DATABASE_URL") or "").strip()
    if on_actions():
        return env
    files = [_ENV_FILE] + [r / "pipeline" / ".env" for r in _checkouts()]
    for url in [env] + [_env_value(f, "DATABASE_URL") for f in files]:
        if url and urllib.parse.urlsplit(url).hostname not in (
            None,
            "localhost",
            "127.0.0.1",
            "::1",
        ):
            return url
    return ""


_gates: dict[str, Any] = {}


def _new_gate(url: str) -> Any:
    try:
        import psycopg  # noqa: F401
    except ImportError:
        for root in _checkouts():
            python = root / "pipeline" / ".venv" / "bin" / "python"
            if python.exists():
                return HelperGate(url, python)
        raise RuntimeError("no psycopg and no pipeline/.venv") from None
    return PgSecGate(url)


def _gate() -> Any:
    url = database_url()
    if not url:
        raise RuntimeError(
            "SEC request in GitHub Actions with neither DATABASE_URL (the shared budget) nor SCROONER_SEC_RUNNER_RPS "
            "(a share of the reserve): see common/sec_rate.py"
        )
    if url not in _gates:
        _gates[url] = _new_gate(url)
    return _gates[url]


def _local_only() -> bool:
    """SCROONER_SEC_LIMITER=local is for the test suite."""
    return os.environ.get("SCROONER_SEC_LIMITER") == "local"


def uses_shared_gate() -> bool:
    """Everyone with a database, except a GitHub Actions job that has its own static share."""
    if _local_only():
        return False
    if on_actions():
        return runner_rate() is None
    return bool(database_url())


class SharedSecLimiter(CrossProcessRateLimiter):
    """The machine limiter, then the shared gate. Off GitHub Actions a failed gate means the machine limiter at
    NO_DB_RPS; in Actions it raises."""

    _down_until = 0.0

    def wait(self) -> None:
        if time.monotonic() >= self._down_until:
            super().wait()
            try:
                _gate().wait()
                return
            except Exception as exc:
                if on_actions():
                    raise
                print(
                    f"sec_rate: no shared gate ({type(exc).__name__}), this machine alone at {NO_DB_RPS}/s",
                    file=sys.stderr,
                )
                self._down_until = time.monotonic() + GATE_RETRY_AFTER
        CrossProcessRateLimiter(
            min(NO_DB_RPS, 1.0 / self._min_interval), self._lock_path
        ).wait()


def limiter(
    max_per_second: float | None = None, lock_path: Path | None = None
) -> CrossProcessRateLimiter:
    """The shared limiter at `max_per_second` clamped to SEC_RATE_CEILING (None or anything higher = the ceiling) and to
    this runner's static share; behind the shared gate when this caller has the database (uses_shared_gate), and at
    NO_DB_RPS at most on a developer machine or cloud session without it."""
    rate = SEC_RATE_CEILING if max_per_second is None else float(max_per_second)
    share = runner_rate()
    if share is not None:
        rate = min(rate, share)
    # SCROONER_SEC_JOB_MAX_RPS: an extra per-job cap. It only lowers the rate and, unlike a static share, keeps the job
    # behind the shared gate.
    cap = (os.environ.get("SCROONER_SEC_JOB_MAX_RPS") or "").strip()
    if cap:
        rate = min(rate, float(cap))
    if rate <= 0:
        raise ValueError("SEC rate must be positive")
    shared = uses_shared_gate()
    if not shared and not on_actions() and not _local_only():
        rate = min(rate, NO_DB_RPS)
    cls = SharedSecLimiter if shared else CrossProcessRateLimiter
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


def user_agent() -> str:
    """The declared SEC User-Agent (doc 07): SEC_USER_AGENT, else pipeline/.env. Never printed."""
    ua = os.environ.get("SEC_USER_AGENT")
    if ua:
        return ua
    ua = _env_value(_ENV_FILE, "SEC_USER_AGENT")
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
