# PRs 37, 40, 41, 42 (successors and delistings) approver read, 2026-12-27

Approver: Ritwik (cloud), session_01GLmSDz8UUfjBrVex2j8ugb. These are ingest/status changes, outside certification. Read on request; the rulings are on design points only. CI is green on all four heads; mutation counts are the preparer's.

PR 37, 1a4474fb8 (successor is not a delisting): ACCEPTED.
- A failed or unparseable Form 15 fetch leaves the status unchanged and lists the CIK under cover_page_unread (warning, exit 0). That is fail closed on status: an unread page never delists. A later report or successor notice still settles the status.
- update-status --dry-run is the documented first step.
- The real un-flag of 3 companies is a production write, so it needs the founder's typed words.

PR 40, 4931fbaf4: the two-year margin for the reason `no_public_filing_for_period`. ACCEPTED for duration periods, NOT for instants as is.
- A 10-K prints two prior years for the income and cash-flow statements, but only ONE prior year-end for the balance sheet. So the margin must be grain-aware: durations 2 years before the earliest loaded predecessor report, instants 1 year.
- Removing the reason from a cell must never leave a bare blank. A cell that loses `no_public_filing_for_period` must end with a value (from the predecessor's comparative columns) or another reason.
- Before any reload: simulate the resulting values for BlackRock (400 cells, 58 shown) and Exxon (157 cells, 27 shown), and report how many end as value, as another reason, and as bare blank. 0 bare blanks is required. Filing-check a 0/blank stratum of 5 from those that gain a value.

PR 41, caf477005 (successor re-key tool, dry run by default): ACCEPTED, with one guard in CODE, not just procedure.
- The known hazard: if the old CIK's directory is still built, a full FSN load deletes company 3388's stored filings. So the apply must REFUSE unless the old CIK is absent from the universe and shard files it is about to use. That needs a test.
- Any apply (Navient: 1 company row, 1 history row, 585 tag-map rows) is a production write on the founder's typed words.

PR 42, 4af6fad64 (Form 15 plus LLC conversion to a review queue, nothing automatic): ACCEPTED.

Corteva (21 predecessor filings owned by company 351, old DuPont, still active under its own CIK): not an approver decision. Moving filings between two live companies is a data-ownership ruling for Dhairya. history_reassign refusing is the safe default until then.
