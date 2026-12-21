"""IFRS filers (ifrs-full) tag the cash paid for income taxes and interest by classification
(IncomeTaxesPaidRefundClassifiedAsOperatingActivities, InterestPaidClassifiedAsFinancingActivities ...): the resolver
reads them as the data point, so CLS/CRH/TEAM/FLUT cells are no longer OPEN 'no cash_paid ... line' (2026-12-22)."""
import os, sys
from decimal import Decimal as D

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import resolve_all as ra


def _role(dp, notes):
    R = next(r for r in ra.ROLES if r['data_point'] == dp)
    return ra.role({}, [], {}, notes, R)


def test_ifrs_operating_tax_cash_flow_is_cash_paid_for_income_taxes():
    r = _role('cash_paid_for_income_taxes', {('IncomeTaxesPaidRefundClassifiedAsOperatingActivities', 4): D('27800000')})
    assert r['status'] == 'mapped' and r['value'] == D('27800000')


def test_ifrs_operating_plus_investing_tax_is_summed():
    r = _role('cash_paid_for_income_taxes', {('IncomeTaxesPaidRefundClassifiedAsOperatingActivities', 4): D('30'),
                                             ('IncomeTaxesPaidRefundClassifiedAsInvestingActivities', 4): D('5')})
    assert r['status'] == 'component_sum' and r['value'] == D('35')


def test_us_gaap_net_still_wins():
    r = _role('cash_paid_for_income_taxes', {('IncomeTaxesPaidNet', 4): D('9'), ('IncomeTaxesPaidClassifiedAsOperatingActivities', 4): D('7')})
    assert r['tags'] == 'IncomeTaxesPaidNet'


def test_ifrs_financing_interest_is_cash_paid_for_interest():
    r = _role('cash_paid_for_interest', {('InterestPaidClassifiedAsFinancingActivities', 4): D('120')})
    assert r['status'] == 'mapped' and r['value'] == D('120')
