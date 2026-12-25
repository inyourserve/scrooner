---
id: independent-reading-v2-23-percent-of-held-out-cells-unchecke
title: Independent reading v2: 23 percent of held-out cells unchecked; its total_debt label rule drops 'net of issuance costs' debt lines
kind: gotcha
tags: cell_proof, independent_check, total_debt
paths: pipeline/src/scrooner_pipeline/proof/independent.py
evidence: DATA-INFERRED
source: frozen-rule replay 2026-12-26 on population-audit cells
created: 2026-12-26
verified: 2026-12-26
---
proof.independent_reading v2 added label-picked face lines; next-year prior column adds almost nothing (2 of 300) because a filing without the label line usually has none next year either. Frozen rules on 500 unused audit-correct cells: 14 flagged, 30 percent unchecked. Known false-alarm sources to fix in v3: _SECTION total_debt drop 'issuance cost' removes 'Subordinated debt, net of unamortized issuance costs' (ISTR 0001437749-25-007226); _NOT_TRADE 'notes' flags 'Trade accounts and notes receivable' (ENTG). ISTR served total_debt 83,912 omits repurchase agreements 8,376 and junior subordinated debt 8,733 printed on the face.
