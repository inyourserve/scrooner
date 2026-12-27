"""Why a hidden row is hidden, in words and as a reason code, from what the row itself carries.

hide_class is the storage class, not the explanation: both currency reasons are stored as `non_usd_reporting` (the table's
CHECK), so a reader that shows the class calls an unverified company a non-USD reporter (PR 34 approval, 2026-12-27).

apps/admin cannot import this package (its image holds apps/admin only), so apps/admin/review/hidden_reason.py is a
byte-identical copy; pipeline/tests/unit/test_hidden_reason.py fails when the two differ. Stdlib only."""

NON_USD_CLASS = "non_usd_reporting"
NON_USD_REASON = "non_usd_reporting"
UNVERIFIED_REASON = "reporting_currency_unverified"
# the row's evidence starts with one of these when it records which currency reason applies
NON_USD_LABEL = "Reported in a non-USD currency (V1 serves USD only)"
UNVERIFIED_LABEL = (
    "Reporting currency not yet verified: a non-USD fact sits beside USD figures"
)
# a currency hide whose evidence text came from another step: neither reason may be claimed
NOT_RECORDED_REASON = "currency_hide_reason_not_recorded"
NOT_RECORDED_LABEL = "Hidden by the reporting-currency rule; this row does not record which reason applies"


def hidden_reason(hide_class: str | None, evidence: str | None) -> tuple[str, str]:
    """(reason code, label) of a hidden row; ('', '') for a row without a hide class."""
    text = (evidence or "").strip()
    if not hide_class:
        return "", ""
    if hide_class == NON_USD_CLASS:
        if text.startswith(UNVERIFIED_LABEL):
            return UNVERIFIED_REASON, UNVERIFIED_LABEL
        if text.startswith(NON_USD_LABEL):
            return NON_USD_REASON, text  # keeps the currency code
        return NOT_RECORDED_REASON, NOT_RECORDED_LABEL
    # every other class has one reason, and the class name is its stored code
    return hide_class, text or "Hidden: no reason text stored on this row"
