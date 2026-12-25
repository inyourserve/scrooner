"""X173-X175 (D27-D29, resolver .110; live DISAGREE classes of 2026-12-25). Fixture x173_real_extract_fixture.json: REAL filing records cut from the standard
extracts data/extract-2026-12-06-47562036268 (OXY, PYPL, APO, USB), -47572310765 (STLD), -47617071832 (WCC, XPO, WPC), -47624167347 (AR, DCI, PBF),
-47639765132 (RDNT, WEX): the face lines of the statement and the filing's calc arcs of those reports, nothing else. Expected values read from the
face lines (DATA-INFERRED: the extract's R-page rows, no SEC fetch).
  X173 stockholders_equity: the filer tags TOTAL equity StockholdersEquity and hangs the NCI under it in the calc tree. Parent equity is the printed
       sibling that ties to node - NCI (STLD 2,913.0M 'Total Steel Dynamics, Inc. equity', WCC, AR, RDNT) or node - NCI (XPO, DCI, WEX; no parent line).
       Control WPC FY2020: a printed total above ties to node + NCI, so StockholdersEquity is the parent line and stays.
  X174 income_before_tax: OXY FY2015 -9,684M (was the 317M discontinued-operations child of NetIncomeLoss), PBF FY2014 55.9M (was operating income
       150.7M). Control PYPL FY2020 5,065M: the line is labelled 'Income before income taxes' under IncomeLossAttributableToParent and stays.
  X175 dividends_paid: a line labelled preferred is never added to the common dividend (APO FY2019 435.3M, was 471.9M with 'Dividends to Preferred
       Stockholders' 36.7M). Control USB FY2014 1,726M common beside 243M preferred.
Mutation-checked: with the resolve.py / resolve_cf.py of origin/main (7591cd6d3) the changed cells fail."""
import json, os, sys
from decimal import Decimal as D
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve
from resolve_cf import resolve_cf

FX = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'x173_real_extract_fixture.json')))


def _eq(key): return resolve.resolve(FX[key]['filing'])[0]['stockholders_equity']


def test_total_tagged_stockholders_equity_with_a_printed_parent_sibling():
    for key, v in (('STLD_2014', 2913015000), ('WCC_2014', 1928652000), ('AR_2014', 4383793000), ('RDNT_2017', 61560000)):
        r = _eq(key)
        assert r['status'] == 'mapped' and D(r['value']) == D(v) and 'equity_total_tag_misuse' in r['note'], (key, r['value'])


def test_total_tagged_stockholders_equity_without_a_parent_line_is_derived_minus_nci():
    for key, v in (('XPO_2015', 2717100000), ('DCI_2015', 774769000), ('WEX_2014', 1060325000)):
        r = _eq(key)
        assert r['status'] == 'derived' and D(r['value']) == D(v) and 'equity_parent_derived' in r['note'], (key, r['value'])


def test_stockholders_equity_stays_when_a_printed_total_above_it_includes_the_nci():
    r = _eq('WPC_2020')
    assert r['status'] == 'mapped' and D(r['value']) == D(6876713000) and 'equity_total_tag_misuse' not in r['note']


def test_pretax_is_not_the_discontinued_or_operating_income_child():
    pt = lambda key: resolve.resolve(FX[key]['filing'])[0]['income_before_tax']
    assert D(pt('OXY_2015')['value']) == D(-9684000000)
    assert D(pt('PBF_2014')['value']) == D(55859000)


def test_pretax_labelled_line_under_another_element_stays():
    assert D(resolve.resolve(FX['PYPL_2020']['filing'])[0]['income_before_tax']['value']) == D(5065000000)


def test_preferred_labelled_line_is_never_added_to_the_common_dividend():
    r = resolve_cf(FX['APO_2019']['filing'], {})['dividends_paid']
    assert D(r['value']) == D(435274000), r['value']
    assert D(resolve_cf(FX['USB_2014']['filing'], {})['dividends_paid']['value']) == D(1726000000)


def test_subtotal_before_treasury_stock_is_never_parent_equity():
    # MRSH FY2014 (0000062709-15-000005, extract -47639765132 family): the calc tree has Total equity 7,133M = StockholdersEquitySubtotalBefore
    # TreasuryStock 8,058M (which carries NCI 79M) - treasury 925M. Parent equity = total equity - NCI = 7,054M, never 8,058M or 8,058M - 79M.
    r = _eq('MRSH_2014')
    assert r['status'] == 'derived' and D(r['value']) == D(7054000000), (r['status'], r['value'])
