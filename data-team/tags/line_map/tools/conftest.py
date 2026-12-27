"""The face gate reads the caption the 10-K prints (rules/printed_caption.csv). Many tests here build filings in code, or edit a
real filing's lines, to test one claim rule: for those, a line with no recorded caption prints its own label. The tests of the
gate itself (CAPTION_TESTS) get no stand-in, so a line with no recorded caption is unread there."""
import pytest

import total_debt

CAPTION_TESTS = {'test_debt_primary_facts', 'test_face_dash', 'test_debt_x270_v6'}


@pytest.fixture(autouse=True)
def _synthetic_filings_print_their_labels(request, monkeypatch):
    if request.module.__name__.rsplit('.', 1)[-1] in CAPTION_TESTS:
        return
    real = total_debt.printed_row
    monkeypatch.setattr(total_debt, 'printed_row', lambda a, tag, label, v: real(a, tag, label, v)
                        or dict(row=tag, printed_caption=label, header=''))
