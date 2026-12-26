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

## Delta b55db3a48 (approver, 2026-12-26): PASS for merge and serve

CI green.
- The label cross-check is in, per the approver's rule. A face-label count serves only when an independent source at the period date agrees. On disagreement it serves the other count only when two independent sources agree (RMNI 2015 now 21,562,500), else it holds with temp_equity_label_count_disagrees.
- Face-label parts cite the R page and line, so gate_ready is kept.
- All years, offline: 390 changed (8 down), 26 newly valued, 19,221 served, 167 held.
- Label cells (254): 169 serve the label, 1 serves the other count, 6 are held as disagreeing, 78 are held with no independent source.
- The pre-serve conditions 1-4 are met (3 downs read RIGHT; 19 of 20 ups, with RMNI fixed by this delta; class sums never PROVEN; holds carry reasons).

Open, not blocking: 4 cells (DFNS, COCH, PFSA, EONR) are held although one source agrees. That is an over-hold on the safe side; explain it and fix it as a follow-up.

Ruling, class sums after X244/X252:
- (a) is accepted now. Class sums come out UNCHECKED (sign_not_established). They are served with the `derived:sum(class shares outstanding)` badge and parts, and counted as unproven in the audit rate.
- (b) is a follow-up: the proof treats a share-class sum as all-positive, landing DERIVED, only when its parts are disjoint classes. No part may be a member or line that includes another part ("including ... subject to redemption", the MKLY pattern). All-positive alone does not rule out a double count. Its test uses MKLY as the negative fixture.

## Follow-ups 3257f4ca0 (approver, 2026-12-26): PASS; merge after the X252 census review

work/fsn/temp-equity-followups, CI 51990876277 green. The approver read the proof delta and tests. It matches the ruling now recorded in doc 02 (428dfa9de):
- A disjoint class sum with no printed all-class total is UNCHECKED, with reason "derived: sum of disjoint share classes, no printed all-class total" and the `derived:sum(class shares outstanding)` badge (coverage label DERIVED).
- PROVEN only on a tie to an all-class total printed at the period date. A cover count, a later date or another number proves nothing (tested).
- MKLY stays unsigned. Preparer mutants caught.
- Offline, 3,639 class-sum cells: 3,031 UNCHECKED-derived, 6 PROVEN by a printed total, 602 unsigned.
- Item 1 is unchanged: DFNS, PFSA and EONR serve; COCH is held.
- Sequencing: component_parts v7 merges after the approver's review of the X252 full census and before the single re-prove. No REPROVE_HOLD extension.
