from unittest.mock import MagicMock

import pandas as pd
import pytest

from scrooner_pipeline.yfinance_financials import fetch


@pytest.mark.unit
def test_no_transaction_is_open_while_yahoo_is_called(monkeypatch):
    """The server ends a session idle in a transaction; 200 paced fetches take about 10 minutes."""
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.fetchall.return_value = [(1, "0000000001")]
    monkeypatch.setattr(fetch, "resolve_primary_tickers", lambda c, ciks: {"0000000001": "AAA"})
    commits_at_fetch = []

    def fake_fetch(ticker, paced=True):
        commits_at_fetch.append(conn.commit.call_count)
        return {"income": pd.DataFrame()}

    monkeypatch.setattr(fetch, "_fetch_all_statements", fake_fetch)
    monkeypatch.setattr(fetch, "_flatten", lambda df: [])
    stats = fetch.fetch_and_store_statements(conn, [1])
    assert commits_at_fetch == [1]
    assert stats["ok_but_empty"] == 1
