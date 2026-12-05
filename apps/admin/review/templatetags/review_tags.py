from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()
MILLION = Decimal(1_000_000)


def _dec(value):
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _plain(d):
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    sign = "-" if text.startswith("-") else ""
    text = text.lstrip("-")
    whole, _, frac = text.partition(".")
    whole = f"{int(whole):,}"
    return sign + whole + ("." + frac if frac else "")


@register.filter
def num(value):
    """Exact full-units number with thousands separators (no rounding)."""
    d = _dec(value)
    return "—" if d is None else _plain(d)


@register.filter
def mm(value):
    """Compact grid value: millions with one decimal when |v| >= 100,000, else exact (per-share, ratios)."""
    d = _dec(value)
    if d is None:
        return ""
    if abs(d) >= 100_000:
        return _plain((d / MILLION).quantize(Decimal("0.1")))
    return _plain(d)


@register.filter
def scale_word(dcml):
    try:
        dcml = int(dcml)
    except (TypeError, ValueError):
        return ""
    return {-3: "thousands", -6: "millions", -9: "billions", 0: "units"}.get(dcml, f"decimals={dcml}")


@register.filter
def get(mapping, key):
    try:
        return mapping.get(key)
    except AttributeError:
        return None


@register.filter
def human(value):
    return str(value or "").replace("_", " ")


@register.simple_tag
def cell_url(company_id, cell):
    from django.urls import reverse
    return reverse("review:cell", args=[company_id, cell["data_point"], cell["grain"], cell["period_end"].isoformat()])
