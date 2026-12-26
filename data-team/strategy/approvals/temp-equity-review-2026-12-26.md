# Temp-equity shares ruling (work/fsn/temp-equity-ruling) approver review: PASS for merge, serve conditions, 2026-12-26

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. Reviewed head 8a755beaf, CI 51967488135 green. No DB writes.

What changes: shares_outstanding includes redeemable (temporary equity) Class A shares.
- A structural exclusion rule applies; a zero redeemable line adds nothing.
- A face line or member that says "including ... subject to redemption" already holds the redeemable shares and is never added on top (the MKLY double count).
- A class sum with no all-class total printed at the period date is DERIVED, badge `derived:sum(class shares outstanding)`, not PROVEN (approver ruling 2026-12-26).

Population (offline resolver, all years since 2015, 22,136 filings): 474 counts change (466 up, 8 down), 26 newly valued, 0 lost, 95 held at 77 companies. The 5 earlier false holds now serve (CMRF, KBSR, MAA, SMA, STSR).

Evidence:
- Verifier: 12 of 12 branch counts RIGHT against the filings, and main was wrong on 11 of them. They cover the 5 downs (main counted non-redeemable shares twice), 6 random ups, and RVRF 2025 (a bank ESOP line in temp equity, dollars only, correctly not added).
- Approver run of test_temp_equity_shares, test_class_sum_derived, test_face_label_count and test_temp_equity_untagged: 33 passed. Mutations:
  - a class sum kept PROVEN: caught;
  - the "including ... redemption" member not recognised: caught.

Assessment: 12 of 12 bounds the error rate of the changed counts only loosely (95% upper bound about 22%), but the branch is strictly better than main on the same cells (main 1 of 12 right).

Serve conditions:
1. The 3 downs not yet read are filing-checked before serve. A down removes shares, and a wrong down understates the count.
2. A 20-cell random sample of the other 460 ups is filing-checked before serve. If it finds more than 1 WRONG, stop and report.
3. Badge and proof parts: a 10-cell check that every class-sum cell carries the derived badge with its parts, and that no class sum is PROVEN.
4. The 95 held cells display a reason, never a blank.

Certification: shares_outstanding and total_debt of a shell remain mandatory filing reads at every draw (approver rule after the 8 shell FAILs).

Verdict: PASS for merge. Serve after conditions 1-4.
