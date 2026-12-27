"""raw.company_universe on real SQL (CI: Postgres 16): nothing stored is lost, the floor's baseline is the last accepted
list, and the collector refuses the old shape. 0159 waits in db/pending (doc 53), so the test applies it itself."""

from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.collector import universe
from scrooner_pipeline.operations import load_operational_snapshot, snapshot_as_dict

pytestmark = pytest.mark.integration
DB = Path(__file__).resolve().parents[2] / "db"
MIGRATION = next(DB.glob("*/0159_raw_company_universe_history.sql"))


@pytest.fixture
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        c.execute("drop table if exists raw.company_universe_history")
        c.execute("delete from raw.company_universe")
        c.execute("delete from raw.collector_runs where job = 'company_universe'")
        c.commit()
        yield c


@pytest.fixture
def migrated(conn):
    conn.execute(MIGRATION.read_text())
    conn.commit()
    return conn


def _rows(*pairs):
    return [{"cik": c, "ticker": f"T{c}", "company_name": n} for c, n in pairs]


def test_without_the_migration_nothing_is_fetched_or_written(conn, monkeypatch):
    def fetch():
        raise AssertionError("fetched without the history table")

    monkeypatch.setattr(universe, "SECClient", fetch)
    with pytest.raises(RuntimeError, match="migration 0159 is not applied"):
        universe.collect_company_universe(conn)


def test_a_second_refresh_keeps_the_old_name_readable(migrated):
    universe.require_history_table(migrated)
    universe.upsert_company_universe(migrated, _rows(("1", "Old Name")), "p1")
    first = migrated.execute(
        "select collected_at from raw.company_universe"
    ).fetchone()[0]
    migrated.commit()

    universe.upsert_company_universe(migrated, _rows(("1", "New Name")), "p2")

    current = migrated.execute(
        "select company_name, collected_at > %s from raw.company_universe", (first,)
    ).fetchall()
    assert current == [("New Name", True)]
    history = migrated.execute(
        "select company_name, collected_at from raw.company_universe_history"
    ).fetchall()
    assert history == [("Old Name", first)]


def test_floor_baseline_is_the_last_accepted_list(migrated):
    assert universe.last_list_cik_count(migrated) == 0
    universe.upsert_company_universe(
        migrated, _rows(("1", "A"), ("2", "B"), ("3", "C")), "p1"
    )
    assert universe.last_list_cik_count(migrated) == 3
    # "3" stays in the table but is not in the latest list
    universe.upsert_company_universe(migrated, _rows(("1", "A"), ("2", "B")), "p2")
    assert universe.last_list_cik_count(migrated) == 2


def _universe(conn):
    report = snapshot_as_dict(load_operational_snapshot(conn))
    conn.commit()
    return next(f for f in report["freshness"] if f["source"] == "company_universe")


def test_only_an_accepted_refresh_ends_warn_only(migrated, monkeypatch):
    migrated.execute(
        "insert into raw.company_universe (cik, ticker, company_name) values ('1', 'A', 'x'), ('2', 'B', 'y')"
    )
    migrated.commit()
    assert _universe(migrated)["state"] == "warn_only"

    class Fake:
        content = b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def get(self, url):
            return self

        def upload(self, path, body):
            return path

    monkeypatch.setattr(universe, "SECClient", Fake)
    monkeypatch.setattr(universe, "SupabaseStorageClient", Fake)
    one_of_two = b'{"0": {"cik_str": 1, "ticker": "A", "title": "x"}}'
    universe.upsert_company_universe(
        migrated, _rows(("0000000001", "x"), ("0000000002", "y")), "p0"
    )
    migrated.execute("delete from raw.collector_runs where job = 'company_universe'")
    migrated.commit()
    for content in (b"{}", one_of_two):
        Fake.content = content
        with pytest.raises(ValueError, match="rejected"):
            universe.collect_company_universe(migrated)
        assert _universe(migrated)["state"] == "warn_only"

    Fake.content = (
        b'{"0": {"cik_str": 1, "ticker": "A", "title": "x"},'
        b' "1": {"cik_str": 2, "ticker": "B", "title": "y"}}'
    )
    universe.collect_company_universe(migrated)
    assert _universe(migrated)["state"] == "fresh"
    migrated.execute(
        "update raw.collector_runs set finished_at = now() - interval '9 days' where job = 'company_universe'"
    )
    migrated.commit()
    assert _universe(migrated)["state"] == "stale"
