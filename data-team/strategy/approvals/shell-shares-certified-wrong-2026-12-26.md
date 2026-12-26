# FAIL: four certified shells carry a wrong shares_outstanding (2026-12-26)

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Each of these certificates (2026-12-21) certified a shares_outstanding FY2025 cell that the filing contradicts. Under the per-cell rule (condition A), an unchanged certified cell that is wrong falsifies the sample: the verdict is FAIL for the whole company (reason certified_cell_wrong).

| ticker | certificate | served (certified) | filing | cause |
|---|---|---|---|---|
| CCXI | CCXI-5f9a93c75f6d | 14,300,000 | 55,700,000 (0001213900-26-034863) | redeemable Class A missing (no TemporaryEquitySharesOutstanding tag) |
| MMTX | MMTX-02c9f0dc723a | 1,928,100 | 8,828,100 (0001493152-26-006447) | redeemable Class A missing |
| SVAQ | SVAQ-bf3d0823b62a | 8,290,900 | 28,290,900 (0001213900-26-037552) | redeemable Class A missing |
| MKLY | MKLY-6bd8733e4067 | 24,895,603 | 24,344,353 (0001213900-26-021733 R3/R4: 17,250,000 + 551,250 + 6,543,103) | 551,250 counted twice through ClassAOrdinarySharesIncludingSubjectToPossibleRedemption |

Evidence:
- The served values were checked against the certified coverage files on main.
- The filing values are FILING-CHECKED by the preparer (`.runs/2026-12-26-temp-equity-certified-short-counts.md`, on the founder's Mac).
- The approver re-read SVAQ directly. Its R3 shows 20,000,000 Class A shares subject to possible redemption, which is exactly the gap. The others are consistent: MMTX's gap is 6,900,000 and CCXI's is 41,400,000.

Each was a full census (n = 7 or 8), so the original reading of this cell was wrong. Recorded with errors = 1.

Not yet done: invalidating these certificates' cells in analytics.display_cell_certificate is a production write and needs the founder's typed words. Until then registry_check reports NOT_PASS for these four, which is intended.

Re-certification needs the temp-equity ruling (work/fsn/temp-equity-ruling) served for MMTX and SVAQ, a CCXI fix (no temp-equity share tag), and an MKLY class-sum fix.

Also open: AEXA and RNGT are certified with shares_outstanding HIDDEN although tagged counts seem to exist. That is DATA-INFERRED and not acted on; the preparer is filing-checking it.
