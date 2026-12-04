"""Rule authority_copy_role v3 (2026-12-05): a copy tagged with the including-NCI variant of a parent measure that equals the
shown value plus an NCI part of the same filing and period is the consolidated total, no authority (nci_inclusive_total).
VZ FY2025 parent equity 104,460 shown (total equity 105,741 - MinorityInterest 1,281); PG, T the same; SUI/BXP net income.
Pure part and DB part (load_nci_parts). Mutation-checked: fails with the nci_inclusive_total branch removed."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import psycopg
import pytest
from scrooner_pipeline.proof import shown as sh

from tests.unit.test_cell_proof_claims_db import CASES, _world

D = Decimal
INCL = "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"


@pytest.mark.unit
def test_total_equity_copy_that_is_shown_plus_nci_is_no_disagreement():
    triples = [("A", D("105741000000"), INCL)]
    kept, skipped = sh.authority_skips(
        [("A", "105741000000")],
        D("104460000000"),
        "stockholders_equity_resolved",
        triples,
        {},
        {"A": {"MinorityInterest": {D("1281000000")}}},
    )
    assert kept == []
    assert skipped == (("A", "105741000000", "nci_inclusive_total"),)


@pytest.mark.unit
def test_copy_that_differs_by_something_else_still_disagrees():
    triples = [("A", D("105741000000"), INCL)]
    kept, skipped = sh.authority_skips(
        [("A", "105741000000")],
        D("104460000000"),
        "stockholders_equity_resolved",
        triples,
        {},
        {"A": {"MinorityInterest": {D("1280000000")}}},
    )
    assert kept == [("A", "105741000000")] and skipped == ()


@pytest.mark.unit
def test_a_plain_equity_tag_copy_is_never_skipped_and_no_nci_part_means_disagree():
    triples = [("A", D("105741000000"), "StockholdersEquity")]
    kept, _ = sh.authority_skips(
        [("A", "105741000000")],
        D("104460000000"),
        "stockholders_equity_resolved",
        triples,
        {},
        {"A": {"MinorityInterest": {D("1281000000")}}},
    )
    assert kept == [("A", "105741000000")]
    triples = [("A", D("105741000000"), INCL)]
    kept, _ = sh.authority_skips(
        [("A", "105741000000")],
        D("104460000000"),
        "stockholders_equity_resolved",
        triples,
        {},
        None,
    )
    assert kept == [("A", "105741000000")]


@pytest.mark.unit
def test_net_income_profit_loss_copy_is_skipped_the_same_way():
    triples = [("B", D("-5000"), "ProfitLoss")]
    kept, skipped = sh.authority_skips(
        [("B", "-5000")],
        D("-5606"),
        "net_income_resolved",
        triples,
        {},
        {"B": {"NetIncomeLossAttributableToNoncontrollingInterest": {D("606")}}},
    )
    assert kept == [] and skipped[0][2] == "nci_inclusive_total"


@pytest.mark.integration
def test_load_nci_parts_reads_the_nci_facts_of_the_filing(isolated_database_url):
    case = dict(CASES["share_count"])
    case["facts"] = [(INCL, "105741000000"), ("MinorityInterest", "1281000000")]
    case["kind"] = "instant"
    with psycopg.connect(isolated_database_url) as conn:
        cid = _world(conn, "0000000961", case, "104460000000")
        conn.commit()
        parts = sh.load_nci_parts(conn, cid, date(2015, 1, 1))
    assert any(
        v.get("MinorityInterest") == {D("1281000000")} for v in parts.values()
    ), parts
    assert not any(INCL in v for v in parts.values())
