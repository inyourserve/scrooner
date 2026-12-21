---
id: restate-check-a-renamed-part-tag-is-matched-through-one-tag-
title: Restate check: a renamed part tag is matched through ONE tag-equivalence map, gated by the two filings' face lines
kind: rule
tags: restate, decision-12, tag-equivalence, successor
paths: pipeline/src/scrooner_pipeline/certification/tag_equivalence.py, data-team/tags/library/tag-equivalence.csv
evidence: DATA-INFERRED
source: restate REVIEW census 2026-12-06, 15 coverage files: 82 REVIEW, 16 settled (PFE 3, TMO 4, SCHW 1, CAT 2, GILD 2, MA 2, MRK 1, BMY 1), 0 new FAIL
created: 2026-12-06
verified: 2026-12-06
---
Map = data-team/tags/library/tag-equivalence.csv (filer retags with face-line evidence) + every successor in taxonomy/deprecations.csv. A pair is used for a cell only when the later face-column filing no longer prints the old element, the base filing does not print the new one, and both sit on the same statement as the same printed line (normalized label equal, or same line position under a shared calc parent and weight). Remaining REVIEWs are NOT renames: split lines (TMO/MRK D&A = Depreciation + Amortization; SCHW short-term borrowings = other ST borrowings + FHLB), lines dropped from the later face (PFE buybacks printed 0), and note-only parts; those need identities, not equivalence.
