"""raw.company_universe on real SQL (CI: Postgres 16): nothing stored is lost, the floor's baseline is the last accepted
list, and the collector refuses the old shape. 0159 waits in db/pending (doc 53), so the test applies it itself."""

from pathlib import Path

import psycopg
import pytest

from scrooner_pipeline.collector import universe

pytestmark = pytest.mark.integration
DB = Path(__file__).resolve().parents[2] / "db"
MIGRATION = next(DB.glob("*/0159_raw_company_universe_history.sql"))


@pytest.fixture
def conn(isolated_database_url):
    with psycopg.connect(isolated_database_url) as c:
        c.execute("drop table if exists raw.company_universe_history")
        c.execute("delete from raw.company_universe")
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
    universe.upsert_company_universe(migrated, _rows(("1", "Old Name")))
    first = migrated.execute(
        "select collected_at from raw.company_universe"
    ).fetchone()[0]
    migrated.commit()

    universe.upsert_company_universe(migrated, _rows(("1", "New Name")))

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
    universe.upsert_company_universe(migrated, _rows(("1", "A"), ("2", "B"), ("3", "C")))
    assert universe.last_list_cik_count(migrated) == 3
    # "3" stays in the table but is not in the latest list
    universe.upsert_company_universe(migrated, _rows(("1", "A"), ("2", "B")))
    assert universe.last_list_cik_count(migrated) == 2
