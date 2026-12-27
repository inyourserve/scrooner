"""The cash flow caption reader. The table shape is InvenTrust 10-Q 0001307748-15-000012 (the page prints 'Other
liabilities' where FSN stores 'Payments for (Proceeds from) Productive Assets'); FILING-CHECKED 2026-12-27."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cashflow_caption as cc  # noqa: E402

PAGE = """<table><tr><td>Restricted cash</td><td>1,064</td></tr></table>
<table><tr><td>Cash flows from investing activities:</td></tr>
<tr><td>Capital expenditures and tenant improvements</td><td>(15,336</td><td>)</td></tr>
<tr><td>Other liabilities</td><td>1,064</td></tr></table>"""


def _docs(page):
    return [('u', cc.tables_of(page))]


def test_the_investing_row_printing_the_figure_is_read():
    found = cc.read_line(_docs(PAGE), {'tag': 'T', 'vals': [-1064000]})
    assert (found[0], found[2], found[4]) == ('Other liabilities', '1:2', 'u')


def test_two_captions_printing_the_figure_leave_the_line_unread():
    two = """<table><tr><td>Cash flows from investing activities:</td></tr>
<tr><td>Other liabilities</td><td>1,064</td></tr><tr><td>Deposits</td><td>1,064</td></tr></table>"""
    assert cc.read_line(_docs(two), {'tag': 'T', 'vals': [1064000]}) == []


def test_a_figure_outside_the_investing_table_is_not_read():
    assert cc.read_line(_docs(PAGE.split('\n')[0]), {'tag': 'T', 'vals': [1064000]}) == []


def test_a_total_is_never_the_line_and_the_row_with_more_figures_wins():
    page = """<table><tr><td>Cash flows from investing activities:</td></tr>
<tr><td>Deposits</td><td>1,064</td><td>7</td></tr>
<tr><td>Other liabilities</td><td>1,064</td><td>12,400</td></tr>
<tr><td>Net cash used in investing activities</td><td>1,064</td><td>12,400</td></tr></table>"""
    found = cc.read_line(_docs(page), {'tag': 'T', 'vals': [1064000, 12400000]})
    assert found[0] == 'Other liabilities'


def test_a_caption_repeated_under_column_titles_is_one_caption():
    page = """<table><tr><td>INVESTING ACTIVITIES</td></tr><tr><td>Capital expenditures</td><td>1,064</td></tr>
<tr><td>Year-To-Date Ended</td></tr><tr><td>Capital expenditures</td><td>1,064</td></tr></table>"""
    assert cc.read_line(_docs(page), {'tag': 'T', 'vals': [1064000]})[0] == 'Capital expenditures'


def test_a_bare_purchases_under_two_headings_is_not_read():
    page = """<table><tr><td>Cash flows from investing activities:</td></tr>
<tr><td>Securities:</td></tr><tr><td>Purchases</td><td>1,064</td></tr>
<tr><td>Premises and equipment:</td></tr><tr><td>Purchases</td><td>1,064</td></tr></table>"""
    assert cc.read_line(_docs(page), {'tag': 'T', 'vals': [1064000]}) == []


def test_an_operating_row_and_a_total_with_the_figure_are_not_the_line():
    page = """<table><tr><td>Operating activities:</td></tr><tr><td>Deferred taxes</td><td>1,064</td></tr>
<tr><td>INVESTMENT ACTIVITIES</td></tr><tr><td>Invested in capital projects</td><td>1,064</td></tr></table>"""
    assert cc.read_line(_docs(page), {'tag': 'T', 'vals': [1064000]})[0] == 'Invested in capital projects'


def test_a_row_above_the_investing_section_is_not_the_line():
    page = """<table><tr><td>Changes in assets and liabilities</td></tr><tr><td>Accrued liabilities</td><td>1,064</td></tr>
<tr><td>Cash flows - investing activities:</td></tr><tr><td>Property additions</td><td>1,064</td></tr></table>"""
    assert cc.read_line(_docs(page), {'tag': 'T', 'vals': [1064000]})[0] == 'Property additions'


def test_a_figure_only_an_operating_row_prints_is_not_read():
    page = """<table><tr><td>Operating activities:</td></tr><tr><td>Deferred taxes</td><td>1,064</td></tr>
<tr><td>Cash flows from investing activities:</td></tr><tr><td>Property additions</td><td>7</td></tr></table>"""
    assert cc.read_line(_docs(page), {'tag': 'T', 'vals': [1064000]}) == []


def test_a_sub_heading_keeps_the_investing_section():
    page = """<table><tr><td>Cash flows from investing activities:</td></tr><tr><td>Premises and equipment:</td></tr>
<tr><td>Purchases</td><td>1,064</td></tr></table>"""
    assert cc.read_line(_docs(page), {'tag': 'T', 'vals': [1064000]})[:2] == ['Purchases', 'Premises and equipment:']
