"""Which companies' proofs changed, for incremental readers of analytics.cell_proof.

cell_proof has no index on proved_at, and finding its new rows means scanning the whole table (6M rows, 7 GB: about 11
minutes of 100,000-page TID ranges on 2026-12-25). So the proof writer records each write in ops.pipeline_event, in the
same transaction as the proof rows: the event's occurred_at is the rows' proved_at (both are the transaction's now()).
The event is stored already planned, so the orchestrator's planner never takes it.
"""

PROOF_EVENT_SOURCE = "proof.write"
PROOF_EVENT_KEY = "proof_company_id"

_MARK = f"""
insert into ops.pipeline_event (cik, cause, versions, versions_hash, source, planned_at, plan_outcome)
select '*', 'rule_version', v, encode(sha256(convert_to(v::text, 'UTF8')), 'hex'), '{PROOF_EVENT_SOURCE}', now(),
       'no_companies'
from (select jsonb_build_object('{PROOF_EVENT_KEY}', id, 'proved_at', now()) as v
      from unnest(%s::bigint[]) as id) x
on conflict (cik, cause, versions_hash) do nothing
"""


def mark_proved(cur, company_ids) -> None:
    """Record that these companies' proof rows changed. Call inside the transaction that changes them. A database without
    migration 0136 has no incremental reader, so there is nothing to record."""
    ids = sorted(set(company_ids))
    if not ids:
        return
    cur.execute("select to_regclass('ops.pipeline_event') is not null")
    if cur.fetchone()[0]:
        cur.execute(_MARK, (ids,))
