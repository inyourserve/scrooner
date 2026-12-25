"""Shared deterministic test fixtures.

Default tests never open a database connection or access the network. Future
database integration tests must request ``isolated_database_url``; its guard
refuses URLs that are not explicitly configured and visibly test-only.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse
from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest


# Production settings are currently instantiated at module-import time. Use
# explicit, unreachable values so importing pure helpers cannot read a local
# .env or accidentally acquire live credentials during the offline suite.
os.environ["DATABASE_URL"] = (
    "postgresql://scrooner_test:unused@127.0.0.1:9/scrooner_test"
)
os.environ["SUPABASE_URL"] = "https://scrooner-test.invalid"
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = "test-only-not-a-secret"
os.environ["SEC_USER_AGENT"] = "Scrooner test suite test@example.invalid"


FIXTURE_ROOT = Path(__file__).parent / "fixtures"


@pytest.fixture
def company_factory():
    def make(**overrides):
        company = {
            "id": 1,
            "cik": "0000320193",
            "name": "Apple Inc.",
            "ticker": "AAPL",
            "status": "active",
        }
        company.update(overrides)
        return company

    return make


@pytest.fixture
def filing_factory():
    def make(**overrides):
        filing = {
            "id": 10,
            "company_id": 1,
            "accession_number": "0000320193-25-000079",
            "form_type": "10-K",
            "filing_date": date(2025, 10, 31),
            "period_end": date(2025, 9, 27),
        }
        filing.update(overrides)
        return filing

    return make


@pytest.fixture
def period_factory():
    def make(**overrides):
        period = {
            "id": 20,
            "company_id": 1,
            "period_type": "duration",
            "start_date": date(2024, 9, 29),
            "end_date": date(2025, 9, 27),
            "fiscal_year": 2025,
            "fiscal_period": "FY",
        }
        period.update(overrides)
        return period

    return make


@pytest.fixture
def fact_factory():
    def make(**overrides):
        fact = {
            "id": 30,
            "company_id": 1,
            "filing_id": 10,
            "period_id": 20,
            "taxonomy": "us-gaap",
            "concept": "RevenueFromContractWithCustomerExcludingAssessedTax",
            "unit": "usd",
            "value": Decimal("416161000000"),
            "is_authoritative": True,
        }
        fact.update(overrides)
        return fact

    return make


@pytest.fixture
def canonical_fact_factory(fact_factory):
    def make(**overrides):
        canonical_fact = {
            "id": 40,
            "company_id": 1,
            "canonical_concept": "revenue",
            "period_id": 20,
            "value": Decimal("416161000000"),
            "source_fact_ids": [fact_factory()["id"]],
        }
        canonical_fact.update(overrides)
        return canonical_fact

    return make


@pytest.fixture
def metric_factory(canonical_fact_factory):
    def make(**overrides):
        metric = {
            "id": 50,
            "company_id": 1,
            "metric_name": "net_margin",
            "formula_version": 1,
            "period_end": date(2025, 9, 27),
            "value": Decimal("0.26915646386855326424"),
            "source_fact_ids": canonical_fact_factory()["source_fact_ids"],
            "calculated_at": datetime(2026, 8, 18, tzinfo=timezone.utc),
        }
        metric.update(overrides)
        return metric

    return make


@pytest.fixture
def price_factory():
    def make(**overrides):
        price = {
            "security_id": UUID("00000000-0000-0000-0000-000000000001"),
            "ticker": "AAPL",
            "as_of": datetime(2026, 8, 17, 19, 45, tzinfo=timezone.utc),
            "price": Decimal("303.69"),
            "currency": "USD",
            "source": "alpaca_delayed_sip",
        }
        price.update(overrides)
        return price

    return make


@pytest.fixture
def companyfacts_payload() -> dict:
    fixture_path = FIXTURE_ROOT / "sec" / "companyfacts_minimal.json"
    return json.loads(fixture_path.read_text())


@pytest.fixture
def isolated_database_url() -> Iterator[str]:
    """Yield a throwaway COPY of the configured test database, refusing ambiguous/production targets.

    Several DB tests drop and recreate the real `core` / `analytics` schemas. On one shared
    database that wrecked the migrated schema for every test that ran after them, and the
    tests that need it skipped silently (found 2026-11-03: three shared-accession tests
    were skipped in CI behind test_expected_period_sql). Each test now gets its own copy
    (create database ... template <configured db>), dropped afterwards.
    """
    url = os.getenv("SCROONER_TEST_DATABASE_URL")
    if not url:
        pytest.skip("SCROONER_TEST_DATABASE_URL is not configured")

    parsed = urlparse(url)
    database_name = parsed.path.removeprefix("/").lower()
    if "test" not in database_name:
        pytest.fail("SCROONER_TEST_DATABASE_URL database name must contain 'test'")

    production_url = os.getenv("DATABASE_URL")
    if production_url and url == production_url:
        pytest.fail("test database URL must not equal DATABASE_URL")

    import psycopg
    from psycopg import sql

    clone = f"{database_name}_{uuid4().hex[:10]}"
    admin_url = parsed._replace(path="/postgres").geturl()
    clone_url = parsed._replace(path=f"/{clone}").geturl()
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("create database {} template {}").format(
                sql.Identifier(clone), sql.Identifier(database_name)
            )
        )
    try:
        yield clone_url
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(
                sql.SQL("drop database if exists {} with (force)").format(
                    sql.Identifier(clone)
                )
            )


# Large generated files (tag library.csv) live in Supabase Storage, not git (common/repo_archive.py, >5 MB rule).
# The placeholder SUPABASE_* above must never count as "Storage configured": a test that needs such a file reads
# real read credentials only from these explicit test variables (CI passes them from repository secrets).
STORAGE_TEST_ENV = ("SCROONER_TEST_STORAGE_URL", "SCROONER_TEST_STORAGE_KEY")


@pytest.fixture
def archived_repo_file(monkeypatch):
    """require(repo_path) -> local Path of the storage-manifest version of an archived repo file.

    Storage not configured (no SCROONER_TEST_STORAGE_URL/KEY): skips with the reason, unless the file is already
    available locally (repo copy or verified cache). Storage configured: the download must succeed; any failure
    (unreachable host, bad key, sha256 mismatch) raises and fails the test, never skips.
    """
    from scrooner_pipeline.common import repo_archive

    def require(repo_path: str, **kw) -> Path:
        url, key = (os.environ.get(n, "").strip() for n in STORAGE_TEST_ENV)
        configured = bool(url and key)
        if configured:
            monkeypatch.setenv("SUPABASE_URL", url)
            monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", key)
        else:
            monkeypatch.delenv("SUPABASE_URL", raising=False)
            monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
        path = repo_archive.resolve(repo_path, **kw)
        if path is None:
            if configured:
                pytest.fail(
                    f"{repo_path}: Storage is configured but resolve returned nothing"
                )
            pytest.skip(
                f"{repo_path} is archived in Supabase Storage and Storage is not configured for tests "
                f"(set {' and '.join(STORAGE_TEST_ENV)} to run this test)"
            )
        return path

    return require


@pytest.fixture
def real_rule_defaults():
    """Request this to see the registered default-on rules (see _legacy_rule_defaults)."""


@pytest.fixture(autouse=True)
def _legacy_rule_defaults(request, monkeypatch):
    """serve.shown_cell_path@1 is default ON in production (M3). The existing unit
    tests were written against the legacy canonical_fact path, so they run with
    that rule registered default-off unless they request ``real_rule_defaults``
    or set the rule explicitly in the environment."""
    if "real_rule_defaults" in request.fixturenames:
        return
    import dataclasses

    from scrooner_pipeline.common import rule_flags

    rid = "serve.shown_cell_path@1"
    monkeypatch.setitem(
        rule_flags.RULES,
        rid,
        dataclasses.replace(rule_flags.RULES[rid], default_on=False),
    )
