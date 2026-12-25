"""Rule-scoped re-prove selects a cell for a rule only its FRESH proof ran (M1, 2026-11-29).

ORCL cost_of_revenue FY2024: the stored row (DISAGREE, identity_break) carries the record {identities: 1, text_stated: 1}.
The fixed proof also records identity_costs_and_expenses v1, a check-key rule with no Shown predicate, so its key exists
only in the fresh checks. scope_proofs judged the stored checks alone and kept the stale DISAGREE (scrooner-79 run:
rewritten 0, kept 4149). Mutation: drop fresh_rules_moved from scope_proofs and the cell is kept, not written."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from scrooner_pipeline.proof import runner
from scrooner_pipeline.proof.prove import (
    DETECTOR_VERSION,
    DISAGREE,
    PROVEN,
    Proof,
    Shown,
)
from scrooner_pipeline.proof.rules import RULES_KEY, rules_used

START, END = date(2023, 6, 1), date(2024, 5, 31)


class _Conn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, *_a, **_k):
        return self

    def fetchall(self):
        return self.rows


def _proof(name: str, checks: dict) -> Proof:
    s = Shown(1, name, "FY", START, END, Decimal(15_143_000_000), (), "acc", ())
    p = Proof(shown=s, verdict=PROVEN)
    p.checks = checks
    return p


def test_a_rule_only_the_fresh_proof_ran_selects_the_cell():
    stored_checks = {
        RULES_KEY: {"identities": 1, "text_stated": 1},
        "identity": {"name": "operating_income"},
    }
    row = (
        9, "cost_of_revenue_resolved", "FY", START, END, DETECTOR_VERSION, stored_checks,
        Decimal(15_143_000_000), "acc", DISAGREE, "identity_break",
    )  # fmt: skip
    fresh = _proof(
        "cost_of_revenue_resolved",
        {
            "identity_costs_and_expenses": {
                "relation": "revenue - operating_expenses = operating_income"
            }
        },
    )
    assert "identity_costs_and_expenses" in rules_used(fresh.shown, fresh.checks)
    to_write, to_stamp, kept, why = runner.scope_proofs(_Conn([row]), 1, [fresh])
    assert to_write == [fresh] and kept == 0 and why["identity_costs_and_expenses"] == 1


def test_a_cell_whose_fresh_rules_match_its_record_is_kept():
    fresh = _proof("revenue_sanity_resolved", {})
    rec = rules_used(fresh.shown, fresh.checks)
    row = (
        9, "revenue_sanity_resolved", "FY", START, END, DETECTOR_VERSION, {RULES_KEY: rec},
        Decimal(15_143_000_000), "acc", PROVEN, None,
    )  # fmt: skip
    to_write, _stamp, kept, _why = runner.scope_proofs(_Conn([row]), 1, [fresh])
    assert to_write == [] and kept == 1
    assert DISAGREE != PROVEN
