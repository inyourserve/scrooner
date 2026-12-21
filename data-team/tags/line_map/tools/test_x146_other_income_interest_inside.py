"""Resolver rule X146 (Stage 3 Resolve, approver FAIL LLY 2026-11-29): a printed 'other' line whose calc children include interest is
never served as printed. LLY's FY2025 10-K (0000059478-26-000013) prints 'Other-net, (income) expense' (NonoperatingIncomeExpense
-571M, R3.htm:8) with no calc breakdown in that filing, while the FY2024 10-K (0000059478-25-000067) breaks the same element down into
EquitySecuritiesFvNiGainLoss, OtherNonoperatingIncomeExpense, -InterestExpenseNonoperating, InvestmentIncomeInterest and the pension line
(DATA-INFERRED from fsn.calc_arc / fsn.value). The FY2025 filing tags InterestExpenseNonoperating 895M but no InvestmentIncomeInterest:
the line cannot be split ex-interest, so the cell is no_role (open), never mapped. With every interest child's fact present it is split
(component_sum, the company's structure cited). Run: python3 -m pytest data-team/tags/line_map/tools/test_x146_other_income_interest_inside.py.
Mutation-checked: without the company_calc_kids fallback, or without the no_role branch, the LLY test fails."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all

FY24, FY25 = '0000059478-25-000067', '0000059478-26-000013'
KIDS = '~'.join(f'23|NonoperatingIncomeExpense|{c}|{w}' for c, w in (
    ('EquitySecuritiesFvNiGainLoss', 1), ('OtherNonoperatingIncomeExpense', 1), ('InterestExpenseNonoperating', -1),
    ('InvestmentIncomeInterest', 1), ('NetPeriodicDefinedBenefitsExpenseReversalOfExpenseExcludingServiceCostComponent', -1)))


def filing(a, p, calc, extra_lines=()):
    lines = [('IS', 'Revenues', 'Revenue', 45000000000), ('IS', 'NonoperatingIncomeExpense', 'Other-net, (income) expense', -571000000)] + list(extra_lines)
    s = '~'.join(f"{x[0]}|3|{i + 1}|{x[1]}|0|0|terseLabel|{x[2]}|{x[3]}" for i, x in enumerate(lines))
    return dict(cik='0000059478', a=a, p=p, fd=p, lines=s, calc=calc)


def row(a, pe, status='mapped', value=D(-571000000)):
    return dict(cik='0000059478', ticker='LLY', accession=a, period_end=pe, data_point='other_income_expense_net', status=status,
                value=value, tags='NonoperatingIncomeExpense', nodes='NonoperatingIncomeExpense=-571000000 [R3.htm:8]', flags='roles',
                why='IS face NonoperatingIncomeExpense', column='own')


FILINGS = [filing(FY24, '2024-12-31', KIDS), filing(FY25, '2025-12-31', '')]


def test_lly_fy2025_line_holding_interest_without_every_interest_fact_is_open_never_as_printed():
    r = resolve_all.apply_other_income_split([row(FY25, '2025-12-31')], FILINGS, {FY25: 'InterestExpenseNonoperating|4|895000000'})[0]
    assert r['status'] == 'no_role' and r['value'] is None
    assert 'interest_inside_unsplit' in r['flags']
    assert FY24 in r['why'] and 'InvestmentIncomeInterest' in r['why']


def test_every_interest_child_present_splits_the_line_ex_interest_by_the_company_structure():
    notes = 'InterestExpenseNonoperating|4|895000000~InvestmentIncomeInterest|4|100000000'
    r = resolve_all.apply_other_income_split([row(FY25, '2025-12-31')], FILINGS, {FY25: notes})[0]
    # -571 - (-1 * 895 + 1 * 100) = 224 (M): the line less its interest parts, at the calc weights
    assert r['status'] == 'component_sum' and r['value'] == D(224000000)
    assert 'interest_split' in r['flags'] and 'company_calc' in r['flags'] and FY24 in r['why']


def test_interest_printed_on_its_own_face_line_is_not_inside_the_other_line():
    f25 = filing(FY25, '2025-12-31', '', [('IS', 'InterestExpenseNonoperating', 'Interest expense', 895000000)])
    r = resolve_all.apply_other_income_split([row(FY25, '2025-12-31')], [FILINGS[0], f25], {FY25: 'InterestExpenseNonoperating|4|895000000'})[0]
    assert r['status'] == 'mapped' and r['value'] == D(-571000000)


def test_own_breakdown_naming_interest_without_its_fact_is_open():
    # the filing's own calc names the interest children; one has no fact: never a partial split, never as printed
    f25 = filing(FY25, '2025-12-31', KIDS)
    r = resolve_all.apply_other_income_split([row(FY25, '2025-12-31')], [f25], {FY25: 'InterestExpenseNonoperating|4|895000000'})[0]
    assert r['status'] == 'no_role' and 'interest_inside_unsplit' in r['flags']


def test_no_breakdown_anywhere_keeps_the_printed_line():
    f24 = filing(FY24, '2024-12-31', '')
    r = resolve_all.apply_other_income_split([row(FY25, '2025-12-31')], [f24, FILINGS[1]], {FY25: 'InterestExpenseNonoperating|4|895000000'})[0]
    assert r['status'] == 'mapped' and r['value'] == D(-571000000)


def test_another_company_structure_is_never_borrowed():
    other = dict(filing(FY24, '2024-12-31', KIDS), cik='0000000001')
    r = resolve_all.apply_other_income_split([row(FY25, '2025-12-31')], [other, FILINGS[1]], {FY25: 'InterestExpenseNonoperating|4|895000000'})[0]
    assert r['status'] == 'mapped'
