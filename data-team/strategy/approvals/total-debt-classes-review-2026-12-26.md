# total_debt classes (X238 and the 2026-12-26 doc 02 total_debt rows) approver review: PASS, 2026-12-26

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Reviewed head ddbe18de3 (work/de/total-debt-classes), CI 51979160779 green. Dhairya declared it merge-eligible at 0 served-wrong.

Scope:
- overdrafts (bank IN, book OUT, unknown held); royalty narrowing; end-of-term fees;
- related-party notes, with GIX and HCIC as fixtures, as the approver asked;
- other secured financings (KNX, CMCSA); VIE/CIP (IVZ debt part only, badged; APA parenthetical badge);
- dash = 0; note finance leases (AVAV); the WTRG revolver;
- Ford's sum of segments only when it ties to a printed total, else hold;
- a completeness gate on the primary registrant's consolidated facts only.

Each hold class carries its own gap_ code on the served cell (tested). Holds: 131 cells at 33 companies.

Evidence:
- Round 1 found 8 wrong; the re-verify at 0f9d0a165 has all 8 plus IVZ RIGHT.
- Ford (the only change since): FY2021-25 serve badged, FY2020 and earlier hold, and the FY2014 double count is fixed.
- Approver run of the 9 total-debt tool test files: 131 passed. Preparer single-file mutants all caught.

Ruling, balance-sheet-presented segment lines (PACCAR, Lennar):
- A sum of debt lines PRINTED on the balance-sheet face may serve without a printed total, because they are the face's own lines, not a dimensional split. Such a sum is DERIVED, badge `derived:sum(...)` with its parts and R-page lines cited, never PROVEN.
- It is PROVEN only when it ties to a printed total. This matches the class-sum share ruling.
- Dimensional segment splits keep Ford's rule: tie or hold.

Follow-up: the 5 false holds that showed main serving SHORT are X265 (a separate branch). Those short cells are listed for the next draw of each company.

Verdict: PASS for merge.
