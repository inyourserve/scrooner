"""Every analytics.canonical_fact writer is known, and the live one passes the authority gate (mapper/cell_rules.authority_gate).

For a company in analytics.company_value_owner (4,801 companies, 983 of the top 1,000 on 2026-12-22) the DB trigger
company_value_owner_guard lets only the company_tag_map / fsn_cells writers through; company_tag_map runs every cell through the
gate right before its insert. A new writer file fails this test until it is reviewed against the hard rule (is_authoritative =
false is a hard filter) and added here."""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "scrooner_pipeline"
WRITE = re.compile(r"(insert into|update)\s+analytics\.canonical_fact\b", re.I)

# legacy writers (old path): the owner trigger skips them for owned companies, and the population-wide ones fail closed under
# HYBRID_NEW_PATH (fsn_store/new_path.refuse_population_writer). conflict_resolution and dedup_majority_resolver fill from
# non-authoritative facts by design: they must never be pointed at an owned company.
KNOWN = {
    "corporate_actions/stock_splits.py",
    "mapper/balance_identity.py",
    # certified-guard hold only (restore --keep-source-kind): copies family and citations of a row company_tag_map wrote, and
    # gated, in the same run onto the restored row of the SAME value. No value is written.
    "mapper/certified_guard.py",
    "mapper/company_tag_map.py",
    "mapper/concept_fallback.py",
    "mapper/conflict_resolution.py",
    "mapper/dedup_majority_resolver.py",
    "mapper/resolve.py",
    "mapper/revenue_resolvers/net_lease_income.py",
    "normalizer/cell_loader.py",
    "parsers/main_parser.py",
    "sanity/tag_investigator.py",
}


def test_no_unreviewed_canonical_fact_writer():
    found = {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if WRITE.search(p.read_text())}
    assert found == KNOWN


def test_company_tag_map_gates_every_cell_before_its_insert():
    text = (SRC / "mapper" / "company_tag_map.py").read_text()
    gate = text.find("_cr.authority_gate(conn, cells, stats)")
    insert = text.find("insert into analytics.canonical_fact")
    assert 0 < gate < insert
    between = text[gate:insert]
    assert "cells.append" not in between and "cells +=" not in between
