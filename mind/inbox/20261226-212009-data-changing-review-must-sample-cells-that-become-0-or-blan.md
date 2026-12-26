---
id: data-changing-review-must-sample-cells-that-become-0-or-blan
title: Data-changing review must sample cells that become 0 or blank as their own stratum
kind: lesson
evidence: FILING-CHECKED
created: 2026-12-26
verified: 2026-12-26
---
Source: data-team/strategy/approvals/total-debt-classes-review-2026-12-26.md (hotfix fb25be88c). The debt-classes PASS missed 93 total_debt cells served 0 because an absent consolidated fact was read as a printed dash (Textron FY2016 0 vs 3,680M, 0001104659-17-010809 R4). When reviewing a change that moves served values, sample the cells whose value becomes 0 or blank separately; an absent fact is never a printed zero.
