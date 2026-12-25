"""Population audit 2026-12-21, cells still served wrong on 2026-12-25 under the current rules (X200 on). Each fixture is the
real filing's lines (FSN extract format 'stmt|report|line|tag|custom|negating|prole|label|value').
Run: python3 -m pytest data-team/tags/line_map/tools/test_audit_1225_served_wrong.py"""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..', '..', 'pipeline', 'src'))
import resolve_cf


def filing(st, rows, calc='', a='0000000001-25-000001', p='2025-12-31'):
    """rows: (line, tag, custom, negating, label, value); all on one report."""
    lines = '~'.join(f"{st}|7|{n}|{t}|{int(c)}|{int(neg)}||{lb}|{'' if v is None else v}" for n, t, c, neg, lb, v in rows)
    return dict(cik='1', a=a, p=p, fd='2026-02-01', lines=lines, calc=calc)


CF_TOTALS = [(27, 'NetCashProvidedByUsedInOperatingActivities', False, False, 'Net cash used in operating activities', -100),
             (40, 'NetCashProvidedByUsedInInvestingActivities', False, False, 'Net cash used in investing activities', -100),
             (50, 'NetCashProvidedByUsedInFinancingActivities', False, False, 'Net cash provided by financing activities', 100)]


# ---- X200 GTBP FY2022 10-K (0001493152-23-009812) R7 lines 4-6
def test_x200_sbc_lines_naming_recipients_are_summed():
    f = filing('CF', [(4, 'StockBasedCompensationConsultantsAndResearchAndDevelopment', True, False, 'Stock based compensation  consultants and research and development', 2522000),
                      (5, 'StockBasedCompensationOfficersEmployeesAndBoardOfDirectors', True, False, 'Stock based compensation - officers, employees and board of directors', 2092000),
                      (6, 'StockBasedCompensationVestedStockOptions', True, False, 'Stock based compensation - vested stock options', 3032000)] + CF_TOTALS)
    r = resolve_cf.resolve_cf(f, {})['sbc']
    assert r['status'] == 'component_sum' and r['value'] == D(7646000)


def test_x200_sbc_line_naming_another_item_is_not_summed():
    f = filing('CF', [(4, 'ShareBasedCompensation', False, False, 'Stock-based compensation', 10),
                      (5, 'x_SbcAndDepreciation', True, False, 'Stock based compensation and depreciation', 99)] + CF_TOTALS)
    r = resolve_cf.resolve_cf(f, {})['sbc']
    assert r['status'] == 'mapped' and r['value'] == D(10)
