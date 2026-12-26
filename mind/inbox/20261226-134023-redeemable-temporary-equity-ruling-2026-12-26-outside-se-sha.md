---
id: redeemable-temporary-equity-ruling-2026-12-26-outside-se-sha
title: Redeemable temporary equity ruling 2026-12-26: outside SE; shares hold lifts only when the served count includes the redeemable shares
kind: decision
tags: spac, temporary-equity, shares_outstanding
paths: data-team/tags/line_map/tools/resolve_bs.py, pipeline/src/scrooner_pipeline/common/redeemable_common.py
evidence: DOC-CITED
source: doc 02 ruling 2026-12-26; CRAC 0001213900-26-035701 R3/R4
created: 2026-12-26
verified: 2026-12-26
---
Dhairya 2026-12-26: SPAC Class A subject to possible redemption is temporary equity outside stockholders_equity (ASC 480-10-S99); lift the hold where the face prints it on its own line. Trap: the per-class CommonStockSharesOutstanding sum excludes the redeemable shares (CRAC 5,118,750 served against 22,368,750), and those counts had been certified. So the class sum now adds TemporaryEquitySharesOutstanding from the parenthetical (skipped when a permanent class is at least as large, since it may already hold them); a filing tagging only SharesIssued, Authorized or a USD-typed count stays held. BVPS and P/B stay held (AC-31).
