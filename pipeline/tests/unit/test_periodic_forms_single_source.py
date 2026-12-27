"""One periodic-form list (common/periodic_forms.py) for the reprocess selectors, identity and the FSN store, and
a short transition period (10-KT) never labelled a full year."""

from datetime import date
from pathlib import Path

import pytest

from scrooner_pipeline.common import nightly_switches
from scrooner_pipeline.common.periodic_forms import PERIODIC_FORMS_ALL
from scrooner_pipeline.fsn_store import company_dir
from scrooner_pipeline.normalizer import identity, periods

pytestmark = pytest.mark.unit
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "reprocess_recent_filers.sh"


@pytest.fixture(autouse=True)
def _switches_on(monkeypatch):
    for name in ("NIGHTLY_NEW_FORMS", "NIGHTLY_LIVE_REFETCH", "NIGHTLY_QUEUE_SCALING", "NIGHTLY_STATUS_NULL_INGEST"):
        monkeypatch.setenv(name, "on")


def test_identity_keeps_every_periodic_form():
    block = {
        "accessionNumber": sorted(PERIODIC_FORMS_ALL),
        "form": sorted(PERIODIC_FORMS_ALL),
        "filingDate": ["2026-10-01"] * len(PERIODIC_FORMS_ALL),
        "reportDate": ["2026-06-30"] * len(PERIODIC_FORMS_ALL),
    }
    assert {r["form"] for r in identity._parse_filings_block(block)} == PERIODIC_FORMS_ALL
    assert {"10-KT", "10-KT/A", "10-QT", "10-QT/A"} <= identity.FORM_ALLOWLIST


def test_the_fsn_store_uses_the_shared_list():
    assert company_dir.PERIODIC_FORMS is PERIODIC_FORMS_ALL


def test_the_reprocess_script_has_no_second_literal_list():
    text = SCRIPT.read_text()
    assert "'10-K'" not in text and '"10-K"' not in text and "'10-Q'" not in text
    assert text.count("reprocess_forms") == 2  # the import and the query parameter


@pytest.mark.parametrize("start", ["2025-07-01", "2025-10-01", "2025-04-01"])
def test_a_transition_stub_is_never_a_full_year(start):
    """FYE moved from June to December: 10-K to 2025-06-30, then a 10-KT stub to 2025-12-31."""
    anchors = [date(2024, 6, 30), date(2025, 6, 30)]
    row = periods.classify_period("2025-12-31", start, anchors, (6, 30))
    assert row["fiscal_period"] != "FY"


def test_without_the_switch_transition_forms_stay_out_and_the_selectors_keep_the_old_four(monkeypatch):
    monkeypatch.setenv("NIGHTLY_NEW_FORMS", "off")
    block = {"accessionNumber": ["a", "b", "c"], "form": ["10-KT", "20-F", "10-K"]}
    assert [r["form"] for r in identity._parse_filings_block(block)] == ["20-F", "10-K"]
    assert nightly_switches.reprocess_forms() == ["10-K", "10-K/A", "10-Q", "10-Q/A"]
