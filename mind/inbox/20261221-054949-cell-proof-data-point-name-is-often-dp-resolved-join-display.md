---
id: cell-proof-data-point-name-is-often-dp-resolved-join-display
title: cell_proof.data_point_name is often <dp>_resolved; join display/queue cells on the base name
kind: gotcha
tags: certification, cell_proof, exception_queue, sql
paths: pipeline/src/scrooner_pipeline/common/cell_contract.py, pipeline/src/scrooner_pipeline/certification/exception_queue.py
evidence: DATA-INFERRED
created: 2026-12-21
verified: 2026-12-21
---
cell_display_state.data_point and exception_queue.data_point use the plain name (stockholders_equity); most analytics.cell_proof rows use data_point_name = '<dp>_resolved' (MRK/BMY: 67 of 80 latest NOT_PRESENTED proofs). A join on exact equality silently drops them: the M1 requeue sync (c00e70b1d) counted 39 template DISAGREE cells instead of 159 and left 19 unqueued, and the first 0140 shown_cell not_presented branch would have lost most evidenced hides. Join on data_point_name in (dp, dp||'_resolved') or common/cell_contract.base_name_sql (revenue_sanity_resolved -> revenue). Also join on period_grain: Q-grain proofs share period_end with FY cells (AMZN FY2023 vs its Q4 proof). Positive-control any zero-count join.
