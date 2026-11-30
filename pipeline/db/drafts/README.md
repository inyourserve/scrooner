Unnumbered draft migrations. Nothing here is replayed or applied: scripts/ci/replay_pending_migrations.py reads only
pipeline/db/pending/NNNN_*.sql and scripts/check_migrations.py only pipeline/db/migrations. To schedule a draft, claim the next number in
doc/planning/53_Multi_Session_Collaboration_Plan_2026-10-13.md and `git mv` it to pipeline/db/pending/NNNN_name.sql.
