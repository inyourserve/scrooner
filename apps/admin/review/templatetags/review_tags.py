from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django import template

from review.hidden_reason import hidden_reason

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


@register.filter
def hidden_label(cell):
    """Why a hidden cell is hidden, from the row's own reason; never the hide_class name."""
    return hidden_reason(cell.get("hide_class"), cell.get("evidence"))[1]


@register.simple_tag
def cell_url(company_id, cell):
    from django.urls import reverse
    return reverse("review:cell", args=[company_id, cell["data_point"], cell["grain"], cell["period_end"].isoformat()])


# ---- plain language for a CFA reviewer ---------------------------------------------------------------------------------
# Data point names are snake_case identifiers; the stock page's own label (analytics.statement_line.display_label) is the
# right text when the view has it. These words are spelled the way an analyst writes them when it does not.
_WORDS = {
    "eps": "EPS", "ppe": "PP&E", "sga": "SG&A", "rnd": "R&D", "ebit": "EBIT", "ebitda": "EBITDA",
    "fcf": "FCF", "dps": "DPS", "ttm": "TTM", "us": "US", "oci": "OCI", "aoci": "AOCI", "nci": "NCI", "ltd": "LTD",
    "capex": "capex", "fx": "FX", "roe": "ROE", "roa": "ROA", "roic": "ROIC",
}
GRAIN_LABELS = {"FY": "Fiscal year", "Q": "Quarter", "I": "As of date", "TTM": "Trailing 12 months", "H": "Half year"}
POSITION_SOURCE_LABELS = {
    "fsn_pre_calc": "Found by the filing's own presentation and calculation structure",
    "slot_record": "Found by the pipeline's slot record for this line (the line it was assigned to)",
    "face_total": "The total printed on the statement face",
}
FSN_STMT_LABELS = {
    "IS": "Income statement", "BS": "Balance sheet", "CF": "Cash flow statement", "CI": "Comprehensive income",
    "EQ": "Statement of equity", "UN": "Note / detail table", "CP": "Cover page",
}
_BADGE_PREFIXES = {
    "as_printed": "As printed in the filing",
    "derived": "Derived by Scrooner",
    "restated": "Restated by a later filing",
    "standard": "Standard definition",
}


def humanize_name(name):
    words = [w for w in str(name or "").replace("-", "_").split("_") if w]
    text = " ".join(_WORDS.get(w.lower(), w.lower()) for w in words)
    return text[:1].upper() + text[1:]


@register.filter
def dp_label(name, labels=None):
    """Data point name -> what a reviewer reads: the stock page label when known (dict arg), else plain words.
    accounts_payable -> "Accounts payable"; research_and_development -> "Research and development"."""
    if name is None or name == "":
        return ""
    if isinstance(labels, dict) and labels.get(name):
        return labels[name]
    if isinstance(name, str) and name.startswith("combined: "):
        return "Combined: " + ", ".join(dp_label(part.strip(), labels) for part in name[len("combined: "):].split(","))
    return humanize_name(name)


@register.filter
def grain_label(grain):
    return GRAIN_LABELS.get(str(grain or ""), str(grain or ""))


@register.filter
def badge_label(badge):
    """as_printed -> "As printed in the filing"; derived:q4_subtraction -> "Derived by Scrooner (q4 subtraction)"."""
    if not badge:
        return ""
    head, _, rest = str(badge).partition(":")
    phrase = _BADGE_PREFIXES.get(head.strip().lower(), humanize_name(head))
    return f"{phrase} ({humanize_name(rest).lower()})" if rest.strip() else phrase


@register.filter
def position_source_label(source):
    if not source:
        return ""
    return POSITION_SOURCE_LABELS.get(str(source), humanize_name(source))


@register.filter
def fsn_stmt_label(stmt):
    """FSN statement code -> name. Blank or unknown codes give ""."""
    return FSN_STMT_LABELS.get(str(stmt or "").upper(), "")


@register.filter
def unit_label(uom, values=None):
    """FSN unit of measure -> "$ millions" / "shares millions" / "$ per share" / "ratio" (values: a number or list of
    numbers that decides whether money and shares are shown in millions)."""
    from ..filing_view import unit_for
    if values is None:
        values = []
    elif not isinstance(values, (list, tuple)):
        values = [values]
    return unit_for(uom, [d for d in (_dec(v) for v in values) if d is not None])[0]


@register.filter
def scaled(value, scale):
    """Value divided by the row's scale (1,000,000 for "… millions"), exact, thousands separators; "" for no value."""
    d = _dec(value)
    if d is None:
        return ""
    s = _dec(scale) or Decimal(1)
    if s == 1:
        return _plain(d)
    shown = d / s
    if shown != shown.to_integral_value():
        shown = shown.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)  # a value off the filer's millions grid keeps one decimal
    return _plain(shown)


@register.filter
def anchor_of(table):
    """The highlighted (anchor) line of a Warehouse.cell_table result, or None."""
    for line in (table or {}).get("lines") or []:
        if line.get("is_anchor"):
            return line
    return None


@register.filter
def anchor_unit(table):
    line = anchor_of(table)
    return line.get("unit", "") if line else ""
