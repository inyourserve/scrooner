---
id: missing-fsn-filing-accessions-were-mostly-filings-sec-lists-
title: Missing fsn.filing accessions were mostly filings SEC lists with isXBRL=0
kind: gotcha
tags: ingest, fsn.filing, orchestrator, isXBRL
evidence: FILING-CHECKED
source: read-only audit 2026-12-26; 10 EDGAR directory listings; commit 887948e83
created: 2026-12-26
verified: 2026-12-26
---
2026-12-26: of 5,845 accessions named by new_filing events and absent from fsn.filing, 5,758 carry isXBRL=0 in the stored SEC submissions payload (10/10 sampled EDGAR directories hold no XBRL), 48 are in exclude history windows. Such filings are never in FSN sets or EDGAR builds. Also: ops.pipeline_event is unique per (cik,cause,versions), so a consumed event is never asked again unless versions change (INGEST_CONTRACT in fsn_store/expectation.py).
