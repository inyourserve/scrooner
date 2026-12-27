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
    assert (found[0], found[2], found[4]) == ('Other liabilities', '1:1', 'u')


def test_two_captions_printing_the_figure_leave_the_line_unread():
    two = """<table><tr><td>Cash flows from investing activities:</td></tr>
<tr><td>Other liabilities</td><td>1,064</td></tr><tr><td>Deposits</td><td>1,064</td></tr></table>"""
    assert cc.read_line(_docs(two), {'tag': 'T', 'vals': [1064000]}) == []


def test_a_figure_outside_the_investing_table_is_not_read():
    assert cc.read_line(_docs(PAGE.split('\n')[0]), {'tag': 'T', 'vals': [1064000]}) == []
