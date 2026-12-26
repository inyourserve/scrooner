---
id: predictor-label-demote-runs-after-a-company-override-by-desi
title: Predictor label_demote runs after a company override by design; dividend equivalents are common dividends
kind: rule
tags: predictor, label_demote, dividends_paid, override
paths: data-team/tags/exam/tools/predict.py, data-team/tags/rules/cf.csv
evidence: CODE-CHECKED
created: 2026-12-25
verified: 2026-12-25
---
predict.py applies <dp>.label_demote after a company override (line ~147): a label may demote, never promote (doc 02 2026-11-01 item 2) holds under an override; fix a wrong label rule in the rule, not with an override. cf.dividends_paid.label_demote v2 (cc340fb17) no longer matches 'equivalent': 'dividends and dividend equivalents' = common dividends (founder 2026-11-01, CF-PERSHARE-PORT-2026-11-01.md). Backtest without pipeline/.env: build --groups-csv from core.company.sector (read-only) with backtest.SECTOR_GROUP and the s2_group_audit sample.
