"""X164 on the certificate census side (display_cert.restate_decisions), the same decision as the resolver's
(common/column_tie.tying_source). AMD FY2021 investing filings; the latest print's magnitude is changed to 700M here,
because this census compares a single line by magnitude and AMD's real +686M / -686M already agrees."""

from decimal import Decimal

from scrooner_pipeline.certification import display_cert as dc

CFI = "NetCashProvidedByUsedInInvestingActivities"
OWN, MID, LATE = (
    "0000002488-22-000016",
    "0000002488-23-000047",
    "0000002488-24-000012",
)
PE = "2021-12-31"


def _decide(shown, ties, latest="700000000"):
    prints = [
        (OWN, "2022-02-03", "-686000000"),
        (MID, "2023-02-27", "-686000000"),
        (LATE, "2024-01-31", latest),
    ]
    src = dc.BundleFactSource(
        {
            "restate_prints": [
                [OWN, CFI, PE, 4, a, filed, Decimal(v), -6] for a, filed, v in prints
            ],
            "column_ties": [[a, CFI, PE, 4, "CF", ok] for a, ok in ties.items()],
        }
    )
    cell = ("cash_flow_investing", "2021", PE, 4, OWN, [(CFI, "", 1)], Decimal(shown))
    return dc.restate_decisions([cell], src)


def test_passing_value_is_authoritative_when_the_latest_column_does_not_add_up():
    assert _decide("-686000000", {OWN: True, MID: True, LATE: False}) == []


def test_a_plain_restatement_still_wins():
    (d,) = _decide("-686000000", {OWN: True, MID: True, LATE: True})
    assert (d.severity, d.later_acc, abs(d.later)) == ("FAIL", LATE, Decimal(700000000))
    assert "latest_column_fails_own_tie" not in d.detail


def test_shown_value_still_judged_against_the_latest_passing_column():
    (d,) = _decide("-700000000", {OWN: True, MID: True, LATE: False})
    assert (d.later_acc, d.later) == (MID, Decimal(-686000000))
    assert "latest_column_fails_own_tie" in d.detail
