"""Rule proof.independent_reading@1 (proof/independent.py): the filing re-read without the resolver's line choice. Each case
is one class of the 2026-12-21 population audit's served-wrong cells that cell_proof had passed."""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from scrooner_pipeline.common import rule_flags
from scrooner_pipeline.proof import independent as ind
from scrooner_pipeline.proof import rules, runner
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue, PreLine
from scrooner_pipeline.proof.prove import (
    DETECTOR_VERSION,
    DISAGREE,
    PROVEN,
    Proof,
    Shown,
)

END = date(2024, 12, 31)
ADSH = "0000000001-25-000001"


def filing(*rows, qtrs=4, notes=()) -> FilingStructure:
    """rows: (stmt, tag, label, value or None); notes: (tag, value) facts on no statement."""
    st = FilingStructure(ADSH, "0000000001", "10-K", date(2025, 2, 20), END)
    for i, (stmt, tag, label, value) in enumerate(rows, 1):
        st.pre.append(PreLine(2, i, stmt, tag, "us-gaap/2024", label, False))
        q = 0 if stmt == "BS" else qtrs
        if value is not None and not st.num.get((tag, END, q)):
            st.num[(tag, END, q)].append(
                NumValue(tag, "", END, q, "USD", Decimal(value), -3)
            )
    for tag, value in notes:
        st.num[(tag, END, qtrs)].append(
            NumValue(tag, "", END, qtrs, "USD", Decimal(value), -3)
        )
    return st


def read(st, dp, value, grain="FY"):
    return ind.check(st, f"{dp}_resolved", Decimal(value), END, grain)["status"]


def test_total_operating_expenses_served_as_revenue_conflicts():
    st = filing(
        ("IS", "OperatingExpenses", "Total operating expenses", 32_489_000),
        ("IS", "OperatingIncomeLoss", "Loss from operations", -32_489_000),
    )
    assert read(st, "revenue", 32_489_000) == ind.CONFLICT


def test_net_interest_income_served_as_revenue_conflicts_and_gross_revenue_agrees():
    st = filing(
        ("IS", "Revenues", "Total income", 1_000_000),
        ("IS", "InterestExpense", "Total interest expense", 300_000),
        ("IS", "InterestIncomeExpenseNet", "Net interest income", 700_000),
    )
    assert read(st, "revenue", 700_000) == ind.CONFLICT
    st = filing(
        ("IS", "Revenues", "Revenue", 900_000),
        ("IS", "CostsAndExpenses", "Total costs and expenses", 600_000),
        ("IS", "OperatingIncomeLoss", "Operating income", 300_000),
    )
    assert read(st, "revenue", 900_000) == ind.AGREE


def test_other_income_is_pretax_less_operating_income_without_interest():
    st = filing(
        ("IS", "OperatingIncomeLoss", "Operating (loss) income", 80_000),
        ("IS", "InterestExpense", "Interest expense", 23_000),
        ("IS", "OtherNonoperatingIncomeExpense", "Other income", 11_000),
        ("IS", "Pretax", "Income before income taxes", 68_000),
    )
    assert read(st, "other_income_expense_net", 11_000) == ind.AGREE
    assert read(st, "other_income_expense_net", 5_000) == ind.CONFLICT


def test_balance_sheet_totals_are_checked_against_the_other_side():
    st = filing(
        ("BS", "Assets", "Total assets", 100_000),
        ("BS", "Liabilities", "Total liabilities", 60_000),
        ("BS", "StockholdersEquity", "Total stockholders' equity", 40_000),
        (
            "BS",
            "LiabilitiesAndStockholdersEquity",
            "Total liabilities and stockholders' equity",
            100_000,
        ),
    )
    for dp, v in (
        ("total_assets", 100_000),
        ("total_liabilities", 60_000),
        ("stockholders_equity", 40_000),
    ):
        assert read(st, dp, v, "I") == ind.AGREE
        assert read(st, dp, v - 7_000, "I") == ind.CONFLICT


def test_income_to_common_served_as_net_income_conflicts():
    st = filing(
        (
            "IS",
            "NetIncomeLossAvailableToCommonStockholdersBasic",
            "Net income allocable to common shares",
            9_000,
        ),
        ("CF", "ProfitLoss", "Net income", 29_000),
        ("CF", "DividendsPreferred", "Distributions paid on preferred stock", 20_000),
    )
    assert read(st, "net_income", 9_000) == ind.CONFLICT
    # without a cash flow starting from net income, the preferred distribution alone says it
    st = filing(
        (
            "IS",
            "NetIncomeLossAvailableToCommonStockholdersBasic",
            "Net income available to common shareholders",
            9_000,
        ),
        (
            "IS",
            "PreferredStockDividendsIncomeStatementImpact",
            "Preferred stock dividends",
            20_000,
        ),
    )
    assert read(st, "net_income", 9_000) == ind.CONFLICT


def test_a_dna_line_left_out_conflicts_and_the_full_sum_agrees():
    st = filing(
        (
            "CF",
            "D1",
            "Depreciation and amortization, excluding dry dock costs",
            137_000,
        ),
        ("CF", "D2", "Amortization of dry dock costs", 36_000),
        ("CF", "D3", "Amortization of debt discount", 2_000),
        (
            "CF",
            "NetCashProvidedByUsedInOperatingActivities",
            "Net cash provided by operating activities",
            500_000,
        ),
    )
    assert read(st, "depreciation_and_amortization", 137_000) == ind.CONFLICT
    assert read(st, "depreciation_and_amortization", 173_000) == ind.AGREE


def test_receivable_the_filing_states_differently_or_labels_otherwise_conflicts():
    st = filing(
        ("BS", "ReceivablesNetCurrent", "Receivables, net", 722_000),
        qtrs=0,
        notes=(("AccountsReceivableNetCurrent", 626_000),),
    )
    assert read(st, "accounts_receivable", 722_000, "I") == ind.CONFLICT
    st = filing(("BS", "TradingAssets", "Futures contracts receivable", 3_000), qtrs=0)
    assert read(st, "accounts_receivable", 3_000, "I") == ind.CONFLICT


def test_a_line_picked_by_its_printed_label():
    st = filing(
        ("BS", "A", "Inventories", 5_000_000),
        ("BS", "B", "Prepaid expenses", 700_000),
        ("BS", "C", "Total current assets", 9_000_000),
        ("IS", "S", "Selling and marketing", 300_000),
        ("IS", "G", "General and administrative", 200_000),
    )
    assert read(st, "inventory", 5_000_000, "I") == ind.AGREE
    assert read(st, "inventory", 700_000, "I") == ind.CONFLICT
    assert read(st, "current_assets", 9_000_000, "I") == ind.AGREE
    assert read(st, "current_assets", 5_000_000, "I") == ind.CONFLICT
    assert read(st, "sga_expense", 500_000) == ind.AGREE  # the two lines summed
    assert read(st, "sga_expense", 450_000) == ind.CONFLICT


def test_ppe_net_as_gross_less_accumulated():
    st = filing(
        ("BS", "G", "Property and equipment", 900_000),
        ("BS", "A", "Accumulated depreciation", 400_000),
        ("BS", "N", "Property and equipment, net", None),
    )
    assert read(st, "ppe_net", 500_000, "I") == ind.AGREE
    assert read(st, "ppe_net", 400_000, "I") == ind.CONFLICT


def test_interest_paid_is_read_from_the_supplemental_block_only():
    st = filing(
        ("CF", "InterestOnDeposits", "Interest on deposits", 50_000),
        ("CF", "F", "Net cash used in financing activities", -1_000),
        ("CF", "InterestPaidNet", "Cash paid for interest", 70_000),
    )
    assert read(st, "cash_paid_for_interest", 70_000) == ind.AGREE
    assert read(st, "cash_paid_for_interest", 50_000) == ind.CONFLICT


def _later_years():
    this = filing(("BS", "X", "Stock in trade", 5_000), qtrs=0)
    later = filing(("BS", "InventoryNet", "Inventories", 5_000), qtrs=0)
    later.adsh, later.period, later.filed = (
        "0000000001-26-000001",
        date(2025, 12, 31),
        date(2026, 2, 20),
    )
    return this, later


def test_the_next_years_prior_column_is_read_when_this_filing_offers_no_line():
    this, later = _later_years()
    assert (
        ind.check(this, "inventory", Decimal(5_000), END, "I")["status"] == ind.NO_CHECK
    )
    got = ind.check(this, "inventory", Decimal(5_000), END, "I", later)
    assert (got["status"], got["method"]) == (ind.AGREE, "cross_period")
    assert ind.later_filing(this, {this.adsh: this, later.adsh: later}, "I") is later
    assert ind.later_filing(later, {this.adsh: this, later.adsh: later}, "I") is None
    s = Shown(1, "inventory_resolved", "I", END, END, Decimal(5_000), (), this.adsh, ())
    p = Proof(shown=s, verdict=PROVEN)
    ind.apply_independent([p], {this.adsh: this, later.adsh: later}, "dry_run")
    assert p.checks["independent_reading"]["method"] == "cross_period"


def test_an_unflagged_run_does_not_rewrite_a_row_to_drop_the_reading():
    p = _proof()
    stored = {"independent_reading": {"status": "conflict"}}
    assert runner.result_moved(p, PROVEN, None, stored) == []
    ind.apply_independent([p], STRUCTURES, "dry_run")
    assert runner.result_moved(p, PROVEN, None, {}) == ["checks_changed"]


def test_a_cell_nothing_can_test_says_so():
    st = filing(("BS", "Deriv", "Derivative assets", 5_000))
    got = ind.check(st, "derivative_assets_resolved", Decimal(5_000), END, "I")
    assert got["status"] == ind.NO_CHECK and got["why"]
    assert ind.check(None, "revenue", Decimal(1), END, "FY")["status"] == ind.NO_CHECK


def _proof(value=32_489_000, derived=False) -> Proof:
    s = Shown(
        1,
        "revenue_sanity_resolved",
        "FY",
        date(2024, 1, 1),
        END,
        Decimal(value),
        (),
        ADSH,
        (),
        derived,
    )
    return Proof(shown=s, verdict=PROVEN)


STRUCTURES = {
    ADSH: filing(("IS", "OperatingIncomeLoss", "Loss from operations", -32_489_000))
}


def test_modes_off_records_nothing_dry_run_records_on_changes_the_verdict():
    off, dry, on = _proof(), _proof(), _proof()
    assert (
        ind.apply_independent([off], STRUCTURES, "off") == {}
        and "independent_reading" not in off.checks
    )
    assert ind.apply_independent([dry], STRUCTURES, "dry_run") == {"conflict": 1}
    assert (
        dry.verdict == PROVEN
        and dry.checks["independent_reading"]["would_verdict"] == DISAGREE
    )
    ind.apply_independent([on], STRUCTURES, "on")
    assert (
        on.verdict == DISAGREE
        and on.reason_code == ind.CONFLICT_REASON
        and on.reason_text
    )
    derived = _proof(derived=True)
    ind.apply_independent([derived], STRUCTURES, "on")
    assert (
        derived.verdict == PROVEN
        and derived.checks["independent_reading"]["status"] == ind.NO_CHECK
    )


@pytest.mark.parametrize("mode", ["off", "dry_run", "on"])
def test_the_runner_applies_the_flag(monkeypatch, mode):
    class Conn:
        autocommit = False

        def commit(self):
            pass

        def rollback(self):
            pass

        def execute(self, *a, **k):
            return self

        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def fetchall(self):
            return [("0000000001", 1, "3571")]

    proof = _proof()
    cache = type(
        "C",
        (),
        {"loaded": {"2025q1": STRUCTURES}, "fallbacks": [], "missing_quarters": set()},
    )()
    monkeypatch.setattr(runner, "require_zstd", lambda: None)
    monkeypatch.setattr(runner, "StructureCache", lambda *a, **k: cache)
    monkeypatch.setattr(runner, "prove_company", lambda *a, **k: [proof])
    for name in (
        "apply_identities",
        "apply_perimeter",
        "load_printed",
        "load_filing_checks",
        "resolver_debt_flags",
    ):
        monkeypatch.setattr(runner, name, lambda *a, **k: {})
    for env, m in ((rule_flags.ENV_ENABLED, "on"), (rule_flags.ENV_DRYRUN, "dry_run")):
        monkeypatch.delenv(env, raising=False)
        if mode == m:
            monkeypatch.setenv(env, ind.FLAG)
    totals = runner.run(Conn(), {"0000000001"}, fsn_root=Path("."))
    assert totals["errored"] == 0
    assert proof.verdict == (DISAGREE if mode == "on" else PROVEN)
    assert totals.get("independent_reading") == (
        None if mode == "off" else {"conflict": 1}
    )


def test_registering_the_rule_reproves_nothing():
    rule = rules.RULES["independent_reading"]
    # a rule without a selector makes the orchestrator re-prove every company with an open verdict
    assert rule.applies is not None and not rule.applies(_proof().shown)
    dry, on = _proof(), _proof()
    ind.apply_independent([dry], STRUCTURES, "dry_run")
    ind.apply_independent([on], STRUCTURES, "on")
    assert "independent_reading" not in rules.rules_used(dry.shown, dry.checks)
    assert rules.rules_used(on.shown, on.checks)["independent_reading"] == rule.version


def test_a_version_bump_rewrites_only_rows_whose_reading_changes(monkeypatch):
    p = _proof()
    ind.apply_independent([p], STRUCTURES, "dry_run")
    s = p.shown
    stored = json.loads(json.dumps(p.row()["checks"], default=str))

    def scoped(checks):
        row = (1, s.data_point_name, s.period_grain, s.period_start, s.period_end, DETECTOR_VERSION, checks,
               s.value, s.accession, p.verdict, p.reason_code)  # fmt: skip
        conn = type(
            "C", (), {"execute": lambda self, *a: self, "fetchall": lambda self: [row]}
        )()
        return runner.scope_proofs(conn, 1, [p])

    bumped = dataclasses.replace(rules.RULES["independent_reading"], version=99)
    monkeypatch.setitem(rules.RULES, "independent_reading", bumped)
    to_write, _stamp, kept, _why = scoped(stored)
    assert (to_write, kept) == ([], 1)
    changed = {
        **stored,
        "independent_reading": {**stored["independent_reading"], "status": "agree"},
    }
    assert scoped(changed)[0] == [p]


def test_the_two_labels_the_replay_misread():
    st = filing(
        ("BS", "A", "Total assets", 900_000),
        ("BS", "S", "Subordinated debt, net of unamortized issuance costs", 16_000),
        ("BS", "F", "Advances from Federal Home Loan Bank", 67_000),
        ("BS", "C", "Less: unamortized debt issuance costs", 5_000),
        qtrs=0,
    )
    assert read(st, "total_debt", 83_000, "I") == ind.AGREE
    assert read(st, "total_debt", 67_000, "I") == ind.CONFLICT
    st = filing(
        ("BS", "R", "Trade accounts and notes receivable, net", 222_000), qtrs=0
    )
    assert read(st, "accounts_receivable", 222_000, "I") != ind.CONFLICT
    st = filing(
        ("BS", "N", "Accounts and notes receivable from related parties", 222_000),
        qtrs=0,
    )
    assert read(st, "accounts_receivable", 222_000, "I") == ind.CONFLICT


def test_a_change_to_the_reading_bumps_the_rule_version():
    tree = ast.parse(Path(ind.__file__).read_text())
    got = hashlib.sha256(ast.dump(tree).encode()).hexdigest()[:16]
    assert (rules.RULES["independent_reading"].version, got) == (
        5,
        "40ef8f695cc120bc",
    ), (
        "proof/independent.py changed: bump the rule version in proof/rules.py and re-pin here"
    )


# --- the misfires a filing read of 15 dry-run conflicts found (2026-12-26, FILING-CHECKED) ---------------------------


def test_convertible_preferred_stands_outside_stockholders_equity():
    # COMP, 2021-03-31: liabilities 775.4 = 1,367.2 total - (-827.3) deficit - 1,419.1 convertible preferred
    st = filing(
        ("BS", "P", "Convertible preferred stock, $0.00001 par value", 1_419_100),
        ("BS", "StockholdersEquity", "Total stockholders' deficit", -827_300),
        (
            "BS",
            "LiabilitiesAndStockholdersEquity",
            "Total liabilities, convertible preferred stock and stockholders' deficit",
            1_367_200,
        ),
        qtrs=0,
    )
    assert read(st, "total_liabilities", 775_400, "I") == ind.AGREE


def test_hyphenated_lines_of_credit_are_debt():
    # ALGM, 2020-03-27: 25.0 + 43.0 + 17.7 = 85.7
    st = filing(
        ("BS", "Assets", "Total assets", 900_000),
        ("BS", "R", "Current portion of related party debt", 25_000),
        ("BS", "L", "Bank lines-of-credit", 43_000),
        ("BS", "N", "Related party notes payable, less current portion", 17_700),
        qtrs=0,
    )
    assert read(st, "total_debt", 85_700, "I") == ind.AGREE


def test_a_wider_receivable_line_is_not_a_conflict():
    # BKH FY2025 cash flow: one combined change line, which the registry allows with a combined badge
    st = filing(
        (
            "CF",
            "IncreaseDecreaseInAccountsReceivableAndOtherOperatingAssets",
            "Accounts receivable and other current assets",
            45_000,
        ),
    )
    assert read(st, "cf_ar_change", 45_000) != ind.CONFLICT
    # WMB 2015: "Trade and other" under the receivables caption
    st = filing(
        (
            "BS",
            "H",
            "Accounts and notes receivable (net of allowance of $3 and $0):",
            None,
        ),
        (
            "BS",
            "AccountsNotesAndLoansReceivableNetCurrent",
            "Trade and other",
            1_034_000,
        ),
        ("BS", "IncomeTaxesReceivable", "Income tax receivable", 7_000),
        qtrs=0,
    )
    assert read(st, "accounts_receivable", 1_034_000, "I") != ind.CONFLICT
    assert read(st, "accounts_receivable", 7_000, "I") == ind.CONFLICT


def test_the_long_term_part_of_a_receivable_total_is_taken_off():
    # FICO 2026-09-30: current 602.946 on the face; the total element 629.058 holds 26.112 long-term
    st = filing(
        ("BS", "AccountsReceivableNetCurrent", "Accounts receivable, net", 602_946),
        notes=(
            ("AccountsReceivableNet", 629_058),
            ("AccountsReceivableNetNoncurrent", 26_112),
        ),
        qtrs=0,
    )
    assert read(st, "accounts_receivable", 602_946, "I") != ind.CONFLICT
    assert read(st, "accounts_receivable", 629_058, "I") == ind.CONFLICT


def test_goodwill_stated_in_the_note_under_a_combined_face_line():
    # RJF: face "goodwill and identifiable intangible assets" 2,618; note goodwill 1,890, intangibles 728
    st = filing(
        (
            "BS",
            "IntangibleAssetsNetIncludingGoodwill",
            "Goodwill and identifiable intangible assets, net",
            2_618_000,
        ),
        notes=(("Goodwill", 1_890_000),),
        qtrs=0,
    )
    assert read(st, "goodwill", 1_890_000, "I") == ind.AGREE
    assert read(st, "goodwill", 728_000, "I") == ind.CONFLICT


def test_interest_expense_stated_net_of_interest_income():
    # BKH FY2025: 206.9 gross line, 6.8 interest income line, 200.1 stated "Interest expense, net"
    rows = (
        (
            "IS",
            "InterestCostsIncurred",
            "Interest expense incurred net of amounts capitalized",
            206_900,
        ),
        ("IS", "InvestmentIncomeInterest", "Interest income", 6_800),
    )
    st = filing(*rows, notes=(("InterestExpense", 200_100),))
    assert read(st, "interest_expense", 206_900) == ind.AGREE
    st = filing(rows[0], notes=(("InterestExpense", 200_100),))
    assert read(st, "interest_expense", 206_900) == ind.CONFLICT


def test_the_disposal_groups_cash_line_is_part_of_the_cash_tie():
    # AMP Q1 2019: the three sections and FX give the change including the disposal group; the balance-sheet change
    # takes the group's cash off on its own line
    def cf(disposal):
        return filing(
            (
                "CF",
                "NetCashProvidedByUsedInOperatingActivities",
                "Net cash provided by operating activities",
                172_000,
            ),
            (
                "CF",
                "NetCashProvidedByUsedInInvestingActivities",
                "Net cash used in investing activities",
                -481_000,
            ),
            (
                "CF",
                "NetCashProvidedByUsedInFinancingActivities",
                "Net cash provided by financing activities",
                291_000,
            ),
            (
                "CF",
                "EffectOfExchangeRateOnCash",
                "Effect of exchange rate changes on cash",
                7_000,
            ),
            ("CF", "D", disposal, -111_000),
            (
                "CF",
                "CashAndCashEquivalentsPeriodIncreaseDecrease",
                "Net increase (decrease) in cash and cash equivalents",
                100_000,
            ),
        )

    st = cf(
        "Less: Cash and Cash Equivalents of Disposal Group, Period Increase (Decrease)"
    )
    assert read(st, "cash_flow_financing", 291_000) == ind.AGREE
    assert read(cf("Other items"), "cash_flow_financing", 291_000) == ind.CONFLICT


def test_an_interest_line_netting_income_keeps_its_sign():
    # LSTR FY2024: "Interest and debt expense (income)" -5.419 is income: pretax - operating income is all interest
    st = filing(
        ("IS", "OperatingIncomeLoss", "Operating income", 248_907),
        (
            "IS",
            "InterestAndDebtIncomeExpense",
            "Interest and debt expense (income)",
            -5_419,
        ),
        ("IS", "IncomeLossBeforeIncomeTaxes", "Income before income taxes", 254_326),
    )
    assert read(st, "other_income_expense_net", 0) == ind.AGREE
    assert read(st, "other_income_expense_net", 10_838) == ind.CONFLICT


def test_a_negative_add_back_is_not_read_as_depreciation():
    # AMP FY2024: "Depreciation, amortization and accretion, net" -159 nets accretion; it states no D&A
    st = filing(
        (
            "CF",
            "DepreciationAmortizationAndAccretionNet",
            "Depreciation, amortization and accretion, net",
            -159_000,
        ),
        (
            "CF",
            "NetCashProvidedByUsedInOperatingActivities",
            "Net cash provided by operating activities",
            900_000,
        ),
    )
    assert read(st, "depreciation_and_amortization", 159_000) == ind.NO_CHECK


# --- the second filing read (18 cells, 2026-12-26, FILING-CHECKED) ----------------------------------------------------


def _bs(*rows, notes=()):
    return filing(
        ("BS", "Assets", "Total assets", 9_000_000), *rows, qtrs=0, notes=notes
    )


def test_current_debt_and_finance_leases_stated_in_notes_are_debt():
    # HGTY: face holds the noncurrent debt only; the current notes payable is in the note
    st = _bs(
        ("BS", "LongTermDebtNoncurrent", "Long-term debt, net", 91_470),
        notes=(("LongTermDebtCurrent", 5_668),),
    )
    assert read(st, "total_debt", 97_138, "I") == ind.AGREE
    # FICO: finance leases held in accrued liabilities
    st = _bs(
        ("BS", "DebtCurrent", "Current maturities on debt", 95_000),
        ("BS", "LongTermDebtNoncurrent", "Long-term debt", 739_435),
        notes=(
            ("FinanceLeaseLiabilityCurrent", 2_186),
            ("FinanceLeaseLiabilityNoncurrent", 3_076),
        ),
    )
    assert read(st, "total_debt", 839_697, "I") == ind.AGREE
    assert read(st, "total_debt", 836_621, "I") == ind.CONFLICT
    # RL: the noncurrent lease is on the face, the current one in the note
    st = _bs(
        ("BS", "LongTermDebtNoncurrent", "Long-term debt", 1_238_300),
        (
            "BS",
            "FinanceLeaseLiabilityNoncurrent",
            "Long-term finance lease liabilities",
            218_400,
        ),
        notes=(("FinanceLeaseLiabilityCurrent", 20_500),),
    )
    assert read(st, "total_debt", 1_477_200, "I") == ind.AGREE


def test_a_lease_part_inside_a_printed_line_is_not_added_again():
    # LSTR: 137.289 already holds the 67.289 noncurrent finance lease; 239.561 counts it twice
    st = _bs(
        (
            "BS",
            "FinanceLeaseLiabilityCurrent",
            "Current maturities of long-term debt",
            34_983,
        ),
        (
            "BS",
            "LongTermDebtAndCapitalLeaseObligations",
            "Long-term debt, excluding current maturities",
            137_289,
        ),
        notes=(("FinanceLeaseLiabilityNoncurrent", 67_289),),
    )
    assert read(st, "total_debt", 172_272, "I") == ind.AGREE
    assert read(st, "total_debt", 239_561, "I") == ind.CONFLICT


def test_a_printed_debt_total_is_not_added_to_its_parts():
    # ICE: 2,645 + 4,271 = 6,916 printed under them
    st = _bs(
        ("BS", "LongTermDebtCurrent", "Short-term debt", 2_645_000),
        ("BS", "LongTermDebtNoncurrent", "Long-term debt", 4_271_000),
        ("BS", "LongTermDebt", "Long-term debt", 6_916_000),
    )
    assert read(st, "total_debt", 6_916_000, "I") == ind.AGREE
    assert read(st, "total_debt", 13_832_000, "I") == ind.CONFLICT


def test_total_non_operating_income_is_not_operating_income():
    # DGX Q3 2021: 654 pretax - 652 operating + 38 interest = 40 other income
    st = filing(
        ("IS", "OperatingIncomeLoss", "Operating income", 652_000),
        ("IS", "InterestExpenseNonoperating", "Interest expense, net", 38_000),
        ("IS", "OtherNonoperatingIncomeExpense", "Other income, net", 40_000),
        (
            "IS",
            "NonoperatingIncomeExpense",
            "Total non-operating income (expense), net",
            2_000,
        ),
        ("IS", "IncomeLossBeforeIncomeTaxes", "Income before income taxes", 654_000),
    )
    assert read(st, "other_income_expense_net", 40_000) == ind.AGREE


def test_broker_revenue_is_the_net_line_after_the_interest_deduction():
    # RJF FY2017 (ruling 2026-12-26)
    rows = (
        ("IS", "Revenues", "Total revenues", 6_524_875),
        ("IS", "InterestExpense", "Interest expense", -153_778),
        ("IS", "RevenuesNetOfInterestExpense", "Net revenues", 6_371_097),
    )
    st = filing(*rows)

    def broker(value, shown=st, group="broker_am"):
        return ind.check(
            shown, "revenue_sanity_resolved", Decimal(value), END, "FY", group=group
        )["status"]

    assert broker(6_371_097) == ind.AGREE
    assert broker(6_524_875) == ind.CONFLICT
    assert broker(6_371_097, group="general") == ind.CONFLICT
    # no net line printed: total less interest is never taken as revenue
    assert broker(6_371_097, filing(*rows[:2])) != ind.AGREE


def test_secured_financings_and_mortgage_notes_are_debt():
    # CACC 2023-09-30: 102.1 + 4,034.2 + 796.0 + 8.5 = 4,940.8, the debt note's carrying total
    st = _bs(
        ("BS", "LineOfCredit", "Revolving secured lines of credit", 102_100),
        ("BS", "SecuredDebt", "Secured financing", 4_034_200),
        ("BS", "SeniorLongTermNotes", "Senior notes", 796_000),
        ("BS", "OtherBorrowings", "Mortgage note", 8_500),
        notes=(("DebtInstrumentCarryingAmount", 4_940_800),),
    )
    got = ind.check(st, "total_debt_resolved", Decimal(4_940_800), END, "I")
    assert (got["status"], got["method"]) == (ind.AGREE, "debt_note_tie")
    assert read(st, "total_debt", 4_144_800, "I") == ind.CONFLICT


def test_a_drawn_revolver_on_the_face_is_debt():
    # DKS 2015-10-31: 0.575 + 342.400 + 5.477 = 348.452; served 6.052 left the revolver out
    st = _bs(
        (
            "BS",
            "LongTermDebtAndCapitalLeaseObligationsCurrent",
            "Current portion of other long-term debt and leasing obligations",
            575,
        ),
        ("BS", "LongTermLineOfCredit", "Revolving credit borrowings", 342_400),
        (
            "BS",
            "LongTermDebtAndCapitalLeaseObligations",
            "Other long-term debt and leasing obligations",
            5_477,
        ),
    )
    assert read(st, "total_debt", 348_452, "I") == ind.AGREE
    assert read(st, "total_debt", 6_052, "I") == ind.CONFLICT


def test_note_parts_are_not_added_when_a_face_debt_line_has_no_value():
    # AMP 2021: long-term debt is printed only per entity (members); 200 + 40 is not the company's debt
    st = _bs(
        ("BS", "ShortTermBorrowings", "Short-term borrowings", 200_000),
        ("BS", "LongTermDebt", "Long-term debt", None),
        notes=(("FinanceLeaseLiability", 40_000),),
    )
    assert read(st, "total_debt", 240_000, "I") == ind.CONFLICT
