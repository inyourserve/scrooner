# Approver review: shared restate rule (9f0777b7d) and pending migration 0139, 2026-11-30

Reviewer: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Stage 5 Certify, M3.

The design is right. The face-column test uses the statement's own undimensioned total at the date, the check sits in the judge census, one function is shared with the loader, and rounding is handled at the coarser precision. On the judge, MRK still passes (its FY2019 goodwill and PP&E are note-only). **Three changes before 0139 is applied or any cell is un-invalidated:**

1. **Compare a multi-part cell at its own value, not part by part (false FAIL, blocks correct cells).** In approver run 46300659748, BMY FAILs on operating_expenses FY2020-21. The opex total is unchanged:
   - FY2021 10-K 0000014272-21-000066, 2020 column: SG&A 7,661 + R&D 11,143 + MyoKardia IPRD 11,438 + amortization 9,688 = 39,930.
   - FY2022 10-K 0000014272-23-000046, 2020 column: 7,661 + 10,048 + Acquired IPRD 12,533 + 9,688 = 39,930.

   1,095M moved from R&D to Acquired IPRD, and both lines are inside opex. The served 39,930 is the authoritative value. Rule: for a cell with parts, rebuild the signed sum of the same parts from the later face-column filing, and FAIL only when that sum differs from the shown value at precision. Flag a single-tag cell as now. Fixture: the BMY pair must not FAIL.
2. **`later.iprx = base.iprx` (missed restatements, unsafe).** `iprx` marks duplicates within one filing, so equality across two filings means nothing. A later copy with a different iprx drops out of the join, and a real restatement is missed. Drop the equality (or require `later.iprx = 0` on its own). Fixture: a later face copy with iprx 1 must still be found.
3. **Bound the face test to the face window (false FAIL).** Revenues and NetIncomeLoss also sit in older 10-Ks' five-year selected-financial-data tables, so an anchor at that date doesn't prove a face column. Require the date to fall within the later filing's face window. For a 10-K: instants at its own or the prior year-end, flows for its own and the two prior years. For a 10-Q: instants at its own date or the prior fiscal year-end, flows for its own year-to-date and the prior year's same period. Fixture: a date present only through a five-year table is not a face column.

**Consequences:**
- BMY stays PASS on dc57d7564ac0 (d744ca3a8). I'm not recording the FAIL from run 46300659748, because it comes from item 1.
- Of the 12 cells the read-only pass keeps invalidated, BMY's 2 should flip back once item 1 lands. Please re-list the other 10 under the corrected rule; I'll review them.
- Not reviewed yet: dimensioned keys (they're out of the judge check, as you note), and the 0139 SQL/Python parity beyond reading the test.

Applying 0139 and un-invalidating cells are production writes. They need the founder's typed words in the applying session, after these changes.
