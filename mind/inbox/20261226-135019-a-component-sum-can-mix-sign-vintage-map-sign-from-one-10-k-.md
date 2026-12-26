---
id: a-component-sum-can-mix-sign-vintage-map-sign-from-one-10-k-
title: A component sum can mix sign vintage: map sign from one 10-K, value from a later 10-K that tags the part with the opposite sign (MAN)
kind: gotcha
tags: sign, vintage, restated_later, cell_proof
paths: pipeline/src/scrooner_pipeline/mapper/structural_direct.py
evidence: FILING-CHECKED
source: MAN 0000950170-24-016399 Note 11; 0001193125-26-064113
created: 2026-12-26
verified: 2026-12-26
---
MAN other_income_expense_net FY2022/FY2023 served -89.4M/-163.8M PROVEN; correct +4.4M/-4.4M (the resolver file already held them). restated_later and apply_direct keep a later copy whose shape() is 'other', and one flipped part gives 'other'. cell_proof reuses the map sign (proof/prove.py prove_component). Narrow hold: company_rules.csv cell.hold, reason sign_vintage_mismatch (commit 5766fdcf2).
