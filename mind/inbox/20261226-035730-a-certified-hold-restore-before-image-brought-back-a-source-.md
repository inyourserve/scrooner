---
id: a-certified-hold-restore-before-image-brought-back-a-source-
title: A certified hold (restore-before-image) brought back a source kind the resolver had dropped: cell goes DISAGREE with unchanged value
kind: gotcha
tags: certified-guard, text_stated, stale_resolve
paths: pipeline/src/scrooner_pipeline/mapper/certified_guard.py
evidence: CODE-CHECKED
source: ops.work_item 9379 HELD_CERTIFIED; BMY accounts_receivable 2026-12-26
created: 2026-12-26
verified: 2026-12-26
---
Proof of text_stated/stated_zero cells reads the CURRENT resolver row. restore-before-image restores the whole company when any certified value moves, so an unrelated same-value cell kept the dropped family. stale_resolve compared values only. Fixed: --keep-source-kind on the guard hold, kind_drift in producers.
