"""The proof reads ONE currency per filing (USD layer decision 2026-12-25): the filing's own reporting currency, never a mix.
USD_LAYER_SERVES False keeps the unit-strict USD proof (the switch is True since 2026-12-25). Mutation checks: hard-code USD in find_value/uom_matches/dims, or ignore
the switch in fsn_db.filing_currency, and these fail."""

from datetime import date
from decimal import Decimal as D

from scrooner_pipeline.common import reporting_currency as rcur
from scrooner_pipeline.proof import dims, fsn_db
from scrooner_pipeline.proof.fsn import FilingStructure, NumValue
from scrooner_pipeline.proof.prove import find_value, uom_matches

DD = date(2025, 10, 31)


def _s(currency="USD"):
    s = FilingStructure("0001-26-1", "0000000001", "10-K", None, DD, currency=currency)
    for tag, uom, v in (
        ("Assets", "EUR", "100"),
        ("Assets", "USD", "999"),
        ("EarningsPerShareBasic", "EUR/shares", "0.5"),
        ("EarningsPerShareBasic", "USD", "0.4"),
    ):
        s.num[(tag, DD, 0)].append(NumValue(tag, "v", DD, 0, uom, D(v), None))
    s.dim_num[("Assets", DD, 0, "Seg=A;")].append(NumValue("Assets", "v", DD, 0, "EUR", D("7"), None))
    return s


def test_uom_matches_is_per_currency_and_never_mixed():
    assert uom_matches("USD", "money") and not uom_matches("EUR", "money")  # default stays USD
    assert uom_matches("eur", "money", "EUR") and not uom_matches("USD", "money", "EUR")
    assert uom_matches("EUR/shares", "per_share", "EUR") and not uom_matches("USD/shares", "per_share", "EUR")
    assert not uom_matches("EUR/shares", "money", "EUR")  # a ratio unit is never money
    assert uom_matches("shares", "shares", "EUR")


def test_find_value_reads_the_filing_currency_only():
    assert find_value(_s("EUR"), "Assets", DD, 0, "money").value == D("100")
    assert find_value(_s("USD"), "Assets", DD, 0, "money").value == D("999")
    assert find_value(_s("EUR"), "EarningsPerShareBasic", DD, 0, "per_share").value == D("0.5")
    assert find_value(_s("EUR"), "Revenues", DD, 0, "money") is None


def test_structure_value_and_dims_follow_the_currency():
    assert _s("EUR").value("Assets", DD, 0, "USD").value == D("100")  # prefix "USD" means this filing's currency
    assert _s("USD").value("Assets", DD, 0).value == D("999")
    assert dims.find_value_dim(_s("EUR"), "Assets", DD, 0, "money", "Seg=A;").value == D("7")
    assert dims.find_value_dim(_s("USD"), "Assets", DD, 0, "money", "Seg=A;") is None


def test_filing_currency_is_usd_until_the_switch(monkeypatch):
    monkeypatch.setattr(rcur, "USD_LAYER_SERVES", False)
    s = _s("USD")
    s.num.pop(("Assets", DD, 0))
    s.num[("Assets", DD, 0)].append(NumValue("Assets", "v", DD, 0, "EUR", D("1"), None))
    assert fsn_db.filing_currency(s) == "USD"
    monkeypatch.setattr(rcur, "USD_LAYER_SERVES", True)
    assert fsn_db.filing_currency(s) == "EUR"
    s.num[("Assets", DD, 0)].append(NumValue("Assets", "v", DD, 0, "USD", D("1"), None))
    assert fsn_db.filing_currency(s) == "USD"  # a USD anchor: not a non-USD reporter (same rule as the detector)


def test_value_dim_follows_the_currency():
    assert _s("EUR").value_dim("Assets", DD, 0, "Seg=A;").value == D("7")
    assert _s("USD").value_dim("Assets", DD, 0, "Seg=A;") is None


def _finish_case(uom, currency):
    from types import SimpleNamespace

    from scrooner_pipeline.proof.prove import Proof, _finish

    shown = SimpleNamespace(value=D("100"), presentation_scale=0, data_point_name="revenue", tags=("Revenues",))
    p = Proof(shown=shown, verdict="")
    return _finish(p, shown, "money", D("100"), uom, 0, 1, "the printed Revenues line", currency=currency)


def test_finish_unit_scale_uses_the_filing_currency():
    assert _finish_case("EUR", "EUR").verdict == "PROVEN"  # the native unit of a non-USD filing proves
    assert _finish_case("EUR", "EUR").checks["unit_scale"]["status"] == "pass"
    assert _finish_case("USD", "EUR").verdict == "DISAGREE"  # a USD fact in a EUR filing: units never mixed
    assert _finish_case("USD", "USD").verdict == "PROVEN"  # the switch-off path is unchanged
    assert _finish_case("EUR", "USD").verdict == "DISAGREE"
