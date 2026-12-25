---
id: proof-side-independent-reading-proof-independent-reading-1-f
title: Proof-side independent reading (proof.independent_reading@1): flag-gated, dry run; covers only ~44% of cells
kind: lesson
tags: cell_proof, prove, independent_check
paths: pipeline/src/scrooner_pipeline/proof/independent.py
evidence: DATA-INFERRED
source: replay on population-audit-2026-12-21 cells vs fsn.* 2026-12-26
created: 2026-12-26
verified: 2026-12-26
---
cell_proof re-reads the resolver's own line. proof/independent.py re-reads the filing by identity, cross-statement tie, label-picked section sum or label role. Replay: 33 of 36 real value errors flagged (in-sample: built after seeing them); 3 of 300 unseen audit-correct cells flagged; 169 of 300 have no independent check (PP&E, inventory, SG&A, payables, working-capital lines, current assets/liabilities, shares outstanding). Gotcha: a new proof rule with applies=None makes the orchestrator re-prove every company with an open verdict (planner.ProofRuleUsage selectorless); a flag-gated rule needs a never-true applies.
