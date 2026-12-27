"""X160: a face line labelled as a lease liability (no finance/capital) tagged with a debt-role element is an operating lease, not debt, when the
filing has no finance/capital lease fact (BKTI 2022: 'Short-term lease liability' 485 = OtherShortTermBorrowings, 'Long-term lease liability'
1,785 = LongTermDebtAndCapitalLeaseObligations; filing 0001654954-23-003055 has only operating leases; debt excluding them is 6,460).
Also pins NAPD (0001703625-18-000013): 'Total Assets' tagged AssetsNoncurrent is the printed total and ties to L&SE; the Assets tag sits on
'Total Fixed Assets' (21,286 / 2,642), so the checker's 'wrong element' call is a false positive and no partial-assets rule applies."""
import os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import total_debt, resolve


def _f(lines):
    return dict(cik='79', a='0001654954-23-003055', p='2022-12-31', fd='2023-03-30', calc='',
                lines='~'.join(f"{st}|5|{i + 1}|{t}|0|0||{lb}|{'' if v is None else v}" for i, (st, t, lb, v) in enumerate(lines)))


BKTI = [('BS', 'Assets', 'Total assets', 20000), ('BS', 'OtherShortTermBorrowings', 'Short-term lease liability', 485),
        ('BS', 'LinesOfCreditCurrent', 'Line of credit', 6460), ('BS', 'LongTermDebtAndCapitalLeaseObligations', 'Long-term lease liability', 1785),
        ('BS', 'LiabilitiesAndStockholdersEquity', 'Total', 20000)]


def _own(rows):
    return next(r for r in rows if r['column'] == 'own')


def test_x160_operating_lease_lines_with_debt_tags_are_not_debt():
    own = _own(total_debt.run([_f(BKTI)], [], {}))
    assert D(own['value']) == D(6460) and own['tags'] == 'LinesOfCreditCurrent'
    assert 'X160' in own['flags']


def test_x160_a_finance_lease_fact_keeps_the_lease_line():
    vals = [dict(cik='79', a='0001654954-23-003055', p='2022-12-31', vals='FinanceLeaseLiabilityNoncurrent|0|2022-12-31|10')]
    own = _own(total_debt.run([_f(BKTI)], vals, {}))
    # X270: the two lines are claimed, but 'lease liability' does not say whether it is a borrowing: held, never dropped or added
    assert own['value'] == '' and own['flags'] == 'face_caption_unclear: Short-term lease liability | Long-term lease liability'


def test_x160_a_finance_labelled_line_is_debt():
    f = _f([('BS', 'Assets', 'Total assets', 9), ('BS', 'LongTermDebtAndCapitalLeaseObligations', 'Long-term finance lease liability', 50),
            ('BS', 'LiabilitiesAndStockholdersEquity', 'Total', 9)])
    assert D(_own(total_debt.run([f], [], {}))['value']) == D(50)


def test_napd_total_assets_is_the_printed_total_not_the_assets_tag():
    # Total Fixed Assets carries Assets (21,286); the printed Total Assets 29,493 carries AssetsNoncurrent and equals L&SE
    f = dict(cik='1703625', a='0001703625-18-000013', p='2018-04-30', fd='2018-07-30', calc='', lines='~'.join(
        f"BS|2|{i + 1}|{t}|0|0||{lb}|{v}" for i, (t, lb, v) in enumerate([
            ('Assets', 'Total Fixed Assets', 21286), ('AssetsNoncurrent', 'Total Assets', 29493),
            ('Liabilities', 'Total Liabilities', 26063), ('LiabilitiesAndStockholdersEquity', "Total Liabilities and Stockholder's Equity", 29493)])))
    out, _ = resolve.resolve(f)
    assert out['total_assets']['value'] == D(29493)


def test_x161_cpss_face_prints_subordinated_warehouse_and_securitization_debt():
    # CPSS 2016 (0001683168-17-000507): warehouse lines (12-22 DEBT vocabulary) and securitization trust debt (face liability tagged
    # PrincipalAmountOutstandingOnLoansSecuritized, label names debt) are served beside the subordinated debt
    f = _f([('BS', 'Assets', 'Total assets', 3000000), ('BS', 'WarehouseAgreementBorrowings', 'Warehouse lines of credit', 103358),
            ('BS', 'PrincipalAmountOutstandingOnLoansSecuritized', 'Securitization trust debt', 2080900), ('BS', 'SubordinatedDebt', 'Subordinated renewable notes', 14949),
            ('BS', 'LiabilitiesAndStockholdersEquity', 'Total', 3000000)])
    own = _own(total_debt.run([f], [], {}))
    assert D(own['value']) == D(103358 + 2080900 + 14949)


def test_x160_a_whole_debt_line_labelled_debt_and_lease_obligations_stays_debt():
    # ABBV FY2015-18 / CAT FY2020-22 shape: the label names debt, so it is a whole debt line, not a lease-only line
    f = _f([('BS', 'Assets', 'Total assets', 90000), ('BS', 'LongTermDebtAndCapitalLeaseObligationsCurrent', 'Current portion of long-term debt and lease obligations', 1000),
            ('BS', 'LongTermDebtAndCapitalLeaseObligations', 'Long-term debt and lease obligations', 30000),
            ('BS', 'LiabilitiesAndStockholdersEquity', 'Total', 90000)])
    own = _own(total_debt.run([f], [], {}))
    assert D(own['value']) == D(31000) and 'X160' not in own['flags']


def test_x160_a_footnote_reference_is_not_a_debt_word():
    f = _f([('BS', 'Assets', 'Total assets', 9000), ('BS', 'LinesOfCreditCurrent', 'Line of credit', 600),
            ('BS', 'LongTermDebtAndCapitalLeaseObligations', 'Long Term - Lease Liability (note 7)', 400),
            ('BS', 'LiabilitiesAndStockholdersEquity', 'Total', 9000)])
    own = _own(total_debt.run([f], [], {}))
    assert D(own['value']) == D(600) and 'X160' in own['flags']


def test_x160_notes_payable_in_the_label_is_still_a_debt_word():
    f = _f([('BS', 'Assets', 'Total assets', 9000), ('BS', 'LongTermDebtAndCapitalLeaseObligations', 'Notes payable and lease liability (note 7)', 400),
            ('BS', 'LiabilitiesAndStockholdersEquity', 'Total', 9000)])
    own = _own(total_debt.run([f], [], {}))
    assert D(own['value']) == D(400) and 'X160' not in own['flags']
