"""Reviewer changes -> the pipeline, and the pipeline's status -> the reviewer (founder decision 2026-12-25).

Contract (built on the pipeline side by migration 0151; the desk only INSERTs into review.change and SELECTs):

  review.change         append-only, one row per desk change, unique desk_item_id ('verdict:123', 'proposal:45', ...)
  review.change_status  append-only, written by the pipeline: received / checking / confirmed_wrong / rule_proposed /
                        live / proof_failed / needs_human / superseded / withdrawn, with a plain sentence for the reviewer
  review.change_current newest status row per change

Desk side
* A desk save writes a ``HandoffItem`` (outbox, desk DB) in the same transaction as the desk row. Then one publish
  attempt runs; a failure never breaks the save. ``manage.py publish_review_changes`` retries what is not yet sent.
* What is sent: a Wrong verdict -> value_wrong; a Wrong mapping review or a mapping proposal -> mapping_change; a
  reviewer addition -> new_field. A revision is a new change whose ``supersedes`` is the open change of the same
  chain (same owner, same cell / line / addition). A Correct (or Unsure) verdict is never sent; if it replaces a sent
  Wrong, a withdraw change is sent instead.
* ``REVIEW_LEAD_GATE`` (default off): when on, nothing is sent on the reviewer's save; a lead's Wrong adjudication or
  Confirmed decision is sent instead (the pre-2026-12-25 behaviour).
* Publish = ``insert ... on conflict (desk_item_id) do nothing`` (idempotent; the desk never updates or deletes), all
  values parameterized, in one short read-write transaction with its own statement_timeout. Money is Decimal.
"""
import logging
from datetime import date

from django.conf import settings
from django.db import DatabaseError
from django.urls import reverse

from .fields import to_decimal
from .models import LeadDecision, Outcome
from .models_handoff import HandoffItem, HandoffReceipt
from .warehouse import Query, Warehouse, WarehouseUnavailable, base_data_point, psycopg

log = logging.getLogger(__name__)


class HandoffUnavailable(WarehouseUnavailable):
    """The pipeline's review tables could not be reached or refused the change. ``transient`` = try again later
    as-is (connection / timeout); otherwise this change itself was refused (constraint, permission, missing table)."""

    def __init__(self, message, transient=True):
        super().__init__(message)
        self.transient = transient


# ---- the contract ---------------------------------------------------------------------------------------------------
COLUMNS = ("desk_item_id", "kind", "company_id", "cik", "ticker", "data_point", "grain", "period_end", "accession",
           "fsn_report", "fsn_line", "tag", "proposed_data_point", "proposed_value", "proposed_unit", "served_value",
           "served_proof_id", "reason", "note", "reviewer")
DECIMAL_COLUMNS = frozenset({"proposed_value", "served_value"})
INT_COLUMNS = frozenset({"company_id", "fsn_report", "fsn_line", "served_proof_id"})

# One statement per change: insert (idempotent), link the superseded change by its desk_item_id, return review.change.id
# whether this call inserted the row or an earlier one did.
INSERT_SQL = (
    "with ins as (insert into review.change (" + ", ".join(COLUMNS) + ", supersedes) values ("
    + ", ".join(["%s"] * len(COLUMNS))
    + ", (select p.id from review.change p where p.desk_item_id = %s)) on conflict (desk_item_id) do nothing returning id) "
    "select id from ins union all "
    "select c.id from review.change c where c.desk_item_id = %s and not exists (select 1 from ins)"
)

STATUS_SQL = """
select c.id as change_id, c.desk_item_id, c.kind, c.company_id, c.ticker, c.data_point, c.grain, c.period_end,
       c.reviewer, c.submitted_at, s.status, s.detail, s.filing_value, s.new_value, s.rule_id, s.proof_id,
       s.cell_state, s.created_at as status_at
from review.change c
left join review.change_current s on s.change_id = c.id
where {where}
order by c.submitted_at desc, c.id desc
limit %s
"""
STATUS_MAX_ROWS = 2000

# ---- status words (plain language) --------------------------------------------------------------------------------
UNSENT = "unsent"
SENT = "sent"
STATUS_LABELS = {
    UNSENT: "Not yet sent",
    SENT: "Sent, waiting for the pipeline",
    "received": "Received",
    "checking": "Checking against the filing",
    "confirmed_wrong": "Filing confirms you're right — fix queued",
    "rule_proposed": "Rule proposed",
    "live": "Live",
    "proof_failed": "Filing doesn't support this",
    "needs_human": "Needs a person",
    "withdrawn": "Withdrawn",
    "superseded": "Superseded",
}
TERMINAL = frozenset({"live", "proof_failed", "withdrawn", "superseded"})
STATUS_TONE = {UNSENT: "warn", SENT: "warn", "received": "warn", "checking": "warn", "confirmed_wrong": "ok",
               "rule_proposed": "warn", "live": "ok", "proof_failed": "bad", "needs_human": "bad", "withdrawn": "muted",
               "superseded": "muted"}
KIND_LABELS = {"value_wrong": "Wrong value", "mapping_change": "Mapping change", "new_field": "New value or field",
               "withdraw": "Withdrawal"}


def label_of(status):
    return STATUS_LABELS.get(status, (status or "").replace("_", " ").capitalize())


# ---- transport ----------------------------------------------------------------------------------------------------
class Handoff(Warehouse):
    """The `handoff` database alias (role review_desk_writer). Reads run READ ONLY like the warehouse; writes are the
    INSERT above only, in one read-write transaction with a short local statement_timeout, one round trip."""

    alias = "handoff"
    unavailable = HandoffUnavailable

    def __init__(self, connection=None, timeout_ms=None):
        configured = getattr(settings, "REVIEW_HANDOFF_TIMEOUT_MS", 5000)
        super().__init__(connection=connection, timeout_ms=configured if timeout_ms is None else timeout_ms)

    @staticmethod
    def _guard(run):
        try:
            return run()
        except HandoffUnavailable:
            raise
        except WarehouseUnavailable as exc:  # raised by the shared transport (e.g. a non-Postgres alias)
            raise HandoffUnavailable(str(exc)) from exc
        except DatabaseError as exc:  # Django-wrapped errors of the live connection
            transient = exc.__class__.__name__ == "OperationalError"
            raise HandoffUnavailable(_problem(exc, transient), transient=transient) from exc
        except Exception as exc:
            if psycopg is not None and isinstance(exc, psycopg.Error):
                transient = isinstance(exc, psycopg.OperationalError) and not isinstance(exc, psycopg.errors.InsufficientPrivilege)
                raise HandoffUnavailable(_problem(exc, transient), transient=transient) from exc
            raise

    def _fetch(self, queries):
        return self._guard(lambda: Warehouse._fetch(self, queries))

    def _write(self, statements):
        def run():
            with self._raw() as raw:
                opener = [("begin", None), (f"set local statement_timeout = {int(self.timeout_ms)}", None)]
                return self._send(raw, opener + list(statements) + [("commit", None)])[2:-1]
        return self._guard(run)

    def insert_changes(self, payloads):
        """payloads: [(payload dict, supersedes desk_item_id or None)] -> review.change.id per payload (None = not
        visible yet). One transaction: all or nothing."""
        if not payloads:
            return []
        results = self._write([(INSERT_SQL, insert_params(payload, supersedes)) for payload, supersedes in payloads])
        return [rows[0]["id"] if rows else None for rows in results]

    def statuses(self, company_id=None, reviewer=None, change_ids=None, limit=500):
        """Changes with their newest pipeline status (status None = no status row yet), newest first, bounded."""
        where, params = [], []
        if company_id is not None:
            where.append("c.company_id = %s")
            params.append(int(company_id))
        if reviewer is not None:
            where.append("c.reviewer = %s")
            params.append(str(reviewer))
        if change_ids is not None:
            ids = sorted({int(i) for i in change_ids})
            if not ids:
                return []
            where.append("c.id = any(%s)")
            params.append(ids)
        limit = max(1, min(int(limit), STATUS_MAX_ROWS))
        return self._one(Query(STATUS_SQL.format(where=" and ".join(where) or "true"), params + [limit]))


def _problem(exc, transient):
    if "statement timeout" in str(exc):
        return "The pipeline database took too long to answer. Try again in a minute."
    if transient:
        return "The pipeline database is not reachable right now. Your change is saved and will be sent automatically."
    return f"The pipeline refused the change ({exc.__class__.__name__}). It stays saved on the desk; an admin has to look."


# ---- payloads -----------------------------------------------------------------------------------------------------
def _clean(column, value):
    """One review.change value -> JSON-safe outbox form (decimals and dates as text; empty text -> None)."""
    if value is None or value == "":
        return None
    if column in DECIMAL_COLUMNS:
        return format(to_decimal(value), "f")
    if column in INT_COLUMNS:
        return int(value)
    if column == "period_end":
        return value.isoformat() if isinstance(value, date) else str(value)
    return str(value)


def build_payload(values):
    return {column: _clean(column, values.get(column)) for column in COLUMNS}


def insert_params(payload, supersedes=None):
    """Outbox payload -> INSERT parameters (Decimal for money, date for period_end; never float)."""
    params = []
    for column in COLUMNS:
        value = payload.get(column)
        if value is not None and column in DECIMAL_COLUMNS:
            value = to_decimal(value)
        elif value is not None and column == "period_end":
            value = date.fromisoformat(value)
        params.append(value)
    return params + [supersedes, payload["desk_item_id"]]


def _join(*parts):
    return " · ".join(p.strip() for p in parts if p and p.strip())


def _words(name):
    return (name or "").replace("_", " ")


def _verdict_values(v, served_proof_id=None, value=None, reason=None, note=None):
    period = v.period_end.isoformat()
    return HandoffItem.Kind.VALUE_WRONG, f"{_words(v.data_point)} · {v.grain} {period}", {
        "company_id": v.company_id, "cik": v.cik, "ticker": v.ticker, "data_point": base_data_point(v.data_point),
        "grain": v.grain, "period_end": v.period_end, "accession": v.accession,
        "proposed_value": getattr(v, "reviewer_value", None) if value is None else value,
        "served_value": v.served_value, "served_proof_id": served_proof_id,
        "reason": v.reason if reason is None else reason,
        "note": _join(getattr(v, "location_note", ""), v.note) if note is None else note}


def _line_values(r):
    return {"company_id": r.company_id, "cik": r.cik, "ticker": r.ticker, "period_end": r.period, "accession": r.accession,
            "fsn_report": r.report, "fsn_line": r.line, "tag": r.tag}


def _mapping_review_values(r):
    target = r.right_data_point if r.right_target_kind == r.Target.DATA_POINT else ""
    values = _line_values(r)
    values.update({"data_point": r.our_data_point, "proposed_data_point": target, "reason": r.right_target_kind,
                   "note": _join(f"Our decision: {r.our_decision}" if r.our_decision else "", r.note)})
    arrow = target or r.get_right_target_kind_display().lower()
    return HandoffItem.Kind.MAPPING_CHANGE, f"{r.plabel or r.tag} → {arrow}", values


def _proposal_values(p):
    if p.kind == p.Kind.EXISTING:
        target = p.data_point
    elif p.kind == p.Kind.CUSTOM_FIELD and p.custom_field_id:
        target = p.custom_field.name
    else:
        target = p.new_field_name
    values = _line_values(p)
    values.update({"proposed_data_point": target, "proposed_unit": p.unit, "reason": p.kind,
                   "note": _join(f"Definition: {p.definition}" if p.definition else "",
                                 f"Statement: {p.statement}" if p.statement else "", p.note)})
    return HandoffItem.Kind.MAPPING_CHANGE, f"{p.plabel or p.tag} → {target}", values


def _addition_values(a):
    if a.maps_to_data_point:
        target = a.maps_to_data_point
    elif a.custom_field_id:
        target = a.custom_field.name
    else:
        target = a.label
    return HandoffItem.Kind.NEW_FIELD, f"{a.label} · {a.grain} {a.period_end.isoformat()}", {
        "company_id": a.company_id, "cik": a.cik, "ticker": a.ticker, "data_point": a.maps_to_data_point,
        "grain": a.grain, "period_end": a.period_end, "accession": a.accession, "tag": a.xbrl_tag,
        "proposed_data_point": target, "proposed_value": a.value, "proposed_unit": a.unit, "reason": a.kind,
        "note": _join(a.label, f"Statement: {a.statement}", f"Where: {a.location}",
                      f"As printed {format(a.value_as_printed, 'f')} × {format(a.scale, 'f')}", a.note)}


# ---- outbox -------------------------------------------------------------------------------------------------------
def lead_gate():
    return bool(getattr(settings, "REVIEW_LEAD_GATE", False))


def open_item(chain_key):
    """The newest item of a chain, unless the chain ends in a withdrawal."""
    head = HandoffItem.objects.filter(chain_key=chain_key).order_by("-created_at", "-id").first()
    if head is None or head.kind == HandoffItem.Kind.WITHDRAW:
        return None
    return head


def _enqueue(*, desk_item_id, kind, label, values, source_type, source_id, chain_key, owner, supersedes=None):
    existing = HandoffItem.objects.filter(desk_item_id=desk_item_id).first()
    if existing is not None:
        return existing
    payload = build_payload({**values, "desk_item_id": desk_item_id, "kind": kind, "reviewer": owner.get_username()})
    item = HandoffItem(desk_item_id=desk_item_id, kind=kind, source_type=source_type, source_id=source_id, chain_key=chain_key,
                       company_id=payload["company_id"], ticker=payload["ticker"] or "", reviewer=owner, label=label[:500],
                       data_point=payload["data_point"] or "", grain=payload["grain"] or "",
                       period_end=values.get("period_end"), accession=payload["accession"] or "",
                       fsn_report=payload["fsn_report"], fsn_line=payload["fsn_line"], supersedes=supersedes, payload=payload)
    item.save()
    return item


IDENTITY = ("company_id", "cik", "ticker", "data_point", "grain", "period_end", "accession", "fsn_report", "fsn_line", "tag")


def withdraw(item, owner, note=""):
    """Record the withdrawal of ``item`` (the open head of its chain). Returns the withdraw item, or None when the item
    is not open any more (already withdrawn or revised)."""
    if item.kind == HandoffItem.Kind.WITHDRAW or open_item(item.chain_key) != item:
        return None
    values = {column: item.payload.get(column) for column in IDENTITY}
    values["note"] = note
    return _enqueue(desk_item_id=f"withdraw:{item.desk_item_id}", kind=HandoffItem.Kind.WITHDRAW, label=item.label,
                    values=values, source_type="withdraw", source_id=item.pk, chain_key=item.chain_key, owner=owner,
                    supersedes=item)


def _cell_chain(owner_key, row):
    return f"{owner_key}:cell:{row.company_id}|{base_data_point(row.data_point)}|{row.grain}|{row.period_end.isoformat()}"


def _line_chain(owner_key, kind, row):
    return f"{owner_key}:{kind}:{row.company_id}|{row.accession}|{row.report}|{row.line}|{row.tag}"


def _change_or_withdraw(*, publish, chain_key, desk_item_id, source_type, source_id, owner, built, withdraw_note):
    current = open_item(chain_key)
    if publish:
        kind, label, values = built()
        return _enqueue(desk_item_id=desk_item_id, kind=kind, label=label, values=values, source_type=source_type,
                        source_id=source_id, chain_key=chain_key, owner=owner, supersedes=current)
    if current is not None:
        return withdraw(current, owner, withdraw_note)
    return None


def record_verdict(verdict, served_proof_id=None):
    """After a reviewer's verdict is saved (same transaction). Wrong -> value_wrong; anything else only withdraws the
    reviewer's open change on the cell. Nothing under the lead gate."""
    if lead_gate():
        return None
    return _change_or_withdraw(
        publish=verdict.outcome == Outcome.WRONG, chain_key=_cell_chain(f"u{verdict.reviewer_id}", verdict),
        desk_item_id=f"verdict:{verdict.pk}", source_type="verdict", source_id=verdict.pk, owner=verdict.reviewer,
        built=lambda: _verdict_values(verdict, served_proof_id),
        withdraw_note=f"The reviewer changed the verdict to {verdict.get_outcome_display()}.")


def record_mapping_review(review):
    if lead_gate():
        return None
    return _change_or_withdraw(
        publish=review.outcome == Outcome.WRONG, chain_key=_line_chain(f"u{review.reviewer_id}", "map", review),
        desk_item_id=f"mapping_review:{review.pk}", source_type="mapping_review", source_id=review.pk,
        owner=review.reviewer, built=lambda: _mapping_review_values(review),
        withdraw_note=f"The reviewer changed the mapping review to {review.get_outcome_display()}.")


def record_proposal(proposal):
    if lead_gate():
        return None
    return _change_or_withdraw(
        publish=True, chain_key=_line_chain(f"u{proposal.reviewer_id}", "proposal", proposal),
        desk_item_id=f"proposal:{proposal.pk}", source_type="proposal", source_id=proposal.pk, owner=proposal.reviewer,
        built=lambda: _proposal_values(proposal), withdraw_note="")


def record_addition(addition):
    if lead_gate():
        return None
    chain_key = f"u{addition.reviewer_id}:addition:{addition.pk}"
    if addition.supersedes_id:
        previous = HandoffItem.objects.filter(source_type="addition", source_id=addition.supersedes_id).first()
        if previous is not None:
            chain_key = previous.chain_key
    return _change_or_withdraw(
        publish=True, chain_key=chain_key, desk_item_id=f"addition:{addition.pk}", source_type="addition",
        source_id=addition.pk, owner=addition.reviewer, built=lambda: _addition_values(addition), withdraw_note="")


def record_adjudication(adjudication, served_proof_id=None):
    """Lead gate only: a lead's Wrong adjudication is the change; a later non-Wrong adjudication withdraws it."""
    if not lead_gate():
        return None
    return _change_or_withdraw(
        publish=adjudication.outcome == Outcome.WRONG, chain_key=_cell_chain("lead", adjudication),
        desk_item_id=f"adjudication:{adjudication.pk}", source_type="adjudication", source_id=adjudication.pk,
        owner=adjudication.lead,
        built=lambda: _verdict_values(adjudication, served_proof_id, value=adjudication.correct_value,
                                      note=_join(f"Adjudicated by lead {adjudication.lead.get_username()}", adjudication.note)),
        withdraw_note=f"A lead adjudicated the cell {adjudication.get_outcome_display()}.")


DECISION_BUILDERS = {LeadDecision.Target.ADDITION: _addition_values, LeadDecision.Target.PROPOSAL: _proposal_values,
                     LeadDecision.Target.MAPPING_REVIEW: _mapping_review_values}


def _chain_root(target):
    root = target
    seen = {root.pk}
    while root.supersedes_id and root.supersedes_id not in seen:
        root = type(target).objects.get(pk=root.supersedes_id)
        seen.add(root.pk)
    return root.pk


def record_lead_decision(decision, target):
    """Lead gate only: Confirmed (with or without correction) sends the reviewer's item, corrected; Rejected withdraws
    what an earlier decision sent."""
    if not lead_gate():
        return None
    confirmed = decision.decision in (LeadDecision.Decision.CONFIRMED, LeadDecision.Decision.CONFIRMED_CORRECTED)
    if decision.target_type == LeadDecision.Target.MAPPING_REVIEW and target.outcome != Outcome.WRONG:
        confirmed = False

    def built():
        kind, label, values = DECISION_BUILDERS[decision.target_type](target)
        if decision.corrected_value is not None:
            values["proposed_value"] = decision.corrected_value
        if decision.corrected_target:
            values["proposed_data_point"] = decision.corrected_target
        values["note"] = _join(values.get("note", ""), f"Confirmed by lead {decision.lead.get_username()}", decision.note)
        return kind, label, values

    return _change_or_withdraw(
        publish=confirmed, chain_key=f"lead:{decision.target_type}:{_chain_root(target)}",
        desk_item_id=f"decision:{decision.pk}", source_type="decision", source_id=decision.pk, owner=target.reviewer,
        built=built, withdraw_note=f"A lead decided: {decision.get_decision_display()}.")


# ---- publish ------------------------------------------------------------------------------------------------------
def publish_pending(items=None, limit=500, batch_size=50, handoff=None):
    """Send outbox items that have no receipt yet, oldest first, ``batch_size`` per transaction. Idempotent: a change
    already in review.change is not inserted again (ON CONFLICT DO NOTHING) and only gets its receipt. An item whose
    superseded item is not sent yet waits. Returns {"published", "waiting", "failed", "error", "disabled"}."""
    result = {"published": 0, "waiting": 0, "failed": 0, "error": "", "disabled": False}
    if not getattr(settings, "REVIEW_PUBLISH_ENABLED", True):
        result["disabled"] = True
        return result
    qs = HandoffItem.objects.filter(receipt__isnull=True).select_related("supersedes")
    if items is not None:
        qs = qs.filter(pk__in=[i.pk for i in items])
    pending = list(qs.order_by("id")[: max(1, int(limit))])
    if not pending:
        return result
    previous_ids = {i.supersedes_id for i in pending if i.supersedes_id}
    sent = set(HandoffReceipt.objects.filter(item_id__in=previous_ids).values_list("item_id", flat=True))
    handoff = handoff or Handoff()
    batch_size = max(1, int(batch_size))
    index = 0
    while index < len(pending):
        chunk = []
        while index < len(pending) and len(chunk) < batch_size:
            item = pending[index]
            index += 1
            # in-chunk predecessors are inserted earlier in the same transaction, so the supersedes lookup sees them
            if item.supersedes_id is None or item.supersedes_id in sent or item.supersedes_id in {c.pk for c in chunk}:
                chunk.append(item)
            else:
                result["waiting"] += 1
        if not chunk:
            continue
        try:
            _send_chunk(handoff, chunk, sent, result)
        except HandoffUnavailable as exc:
            result["error"] = str(exc)
            log.warning("review handoff: %s", exc)
            result["waiting"] += len(pending) - index
            break
    return result


def _send_chunk(handoff, chunk, sent, result):
    supersedes = {i.pk: i.supersedes.desk_item_id if i.supersedes_id else None for i in chunk}
    try:
        ids = handoff.insert_changes([(i.payload, supersedes[i.pk]) for i in chunk])
    except HandoffUnavailable as exc:
        if exc.transient:
            raise
        if len(chunk) == 1:  # this change itself is refused: keep it unsent, carry on with the others
            result["failed"] += 1
            result["error"] = str(exc)
            log.error("review handoff refused %s: %r", chunk[0].desk_item_id, exc.__cause__)
            return
        for item in chunk:  # find the refused one; the rest go through
            if item.supersedes_id is None or item.supersedes_id in sent:
                _send_chunk(handoff, [item], sent, result)
            else:
                result["waiting"] += 1
        return
    receipts = [HandoffReceipt(item=item, change_id=change_id) for item, change_id in zip(chunk, ids) if change_id is not None]
    HandoffReceipt.objects.bulk_create(receipts, ignore_conflicts=True)
    for receipt in receipts:
        sent.add(receipt.item_id)
    result["published"] += len(receipts)
    result["waiting"] += len(chunk) - len(receipts)


def try_publish(items):
    """Right after a reviewer's save: one attempt for these items; never raises (the outbox keeps them for retry)."""
    items = [i for i in items if i is not None]
    if not items:
        return None
    try:
        # a revision or withdrawal needs its predecessor in review.change first: send unsent predecessors too
        chain, seen = list(items), {i.pk for i in items}
        while True:
            missing = {i.supersedes_id for i in chain if i.supersedes_id and i.supersedes_id not in seen}
            if not missing:
                break
            more = list(HandoffItem.objects.filter(pk__in=missing, receipt__isnull=True))
            seen |= missing
            chain += more
        return publish_pending(items=chain)
    except Exception:  # noqa: BLE001 - the reviewer's save is already committed; the retry command picks it up
        log.exception("review handoff: publish attempt failed")
        return None


# ---- status read --------------------------------------------------------------------------------------------------
def _item_url(item):
    try:
        if item.kind == HandoffItem.Kind.VALUE_WRONG and item.data_point and item.grain and item.period_end:
            return reverse("review:cell", args=[item.company_id, item.data_point, item.grain, item.period_end.isoformat()])
        if item.accession and item.fsn_report is not None and item.fsn_line is not None:
            return reverse("review:fsn_line", args=[item.company_id, item.accession, item.fsn_report, item.fsn_line])
        if item.kind == HandoffItem.Kind.NEW_FIELD:
            return reverse("review:company", args=[item.company_id]) + "?view=additions"
        return reverse("review:company", args=[item.company_id])
    except Exception:  # noqa: BLE001 - a malformed key must not break the list
        return ""


def describe(items, handoff=None):
    """Outbox items (not withdrawals) -> rows for the page, with the pipeline's newest status. One read of the pipeline
    database for all of them. Returns (rows, error message or "")."""
    items = [i for i in items if i.kind != HandoffItem.Kind.WITHDRAW]
    if not items:
        return [], ""
    ids = [i.pk for i in items]
    followers = list(HandoffItem.objects.filter(supersedes_id__in=ids).order_by("created_at", "id"))
    withdrawn_by = {f.supersedes_id: f for f in followers if f.kind == HandoffItem.Kind.WITHDRAW}
    replaced_by = {f.supersedes_id: f for f in followers if f.kind != HandoffItem.Kind.WITHDRAW}
    receipts = {r.item_id: r for r in HandoffReceipt.objects.filter(item_id__in=ids + [f.pk for f in followers])}
    change_ids = [r.change_id for r in receipts.values()]
    remote, error = {}, ""
    if change_ids:
        try:
            remote = {row["change_id"]: row for row in (handoff or Handoff()).statuses(change_ids=change_ids, limit=len(change_ids))}
        except WarehouseUnavailable as exc:
            error = str(exc)
    rows = []
    for item in items:
        receipt = receipts.get(item.pk)
        status_row = remote.get(receipt.change_id) if receipt else None
        status = status_row["status"] if status_row and status_row.get("status") else None
        detail = (status_row or {}).get("detail") or ""
        withdrawal = withdrawn_by.get(item.pk)
        if status in TERMINAL:
            pass
        elif withdrawal is not None:
            status = "withdrawn"
            w_receipt = receipts.get(withdrawal.pk)
            detail = detail if w_receipt else "You withdrew this change; the withdrawal is not sent yet."
        elif item.pk in replaced_by:
            status = "superseded"
            detail = detail or "You revised this change; the newer one replaces it."
        elif status is None:
            status = SENT if receipt else UNSENT
            if status == UNSENT:
                detail = "Saved on the desk. It is sent to the pipeline automatically."
        rows.append({
            "item": item, "status": status, "label": label_of(status), "tone": STATUS_TONE.get(status, "warn"),
            "terminal": status in TERMINAL, "detail": detail, "kind_label": KIND_LABELS.get(item.kind, item.kind),
            "filing_value": (status_row or {}).get("filing_value"), "new_value": (status_row or {}).get("new_value"),
            "proposed_value": to_decimal(item.payload.get("proposed_value")),
            "served_value": to_decimal(item.payload.get("served_value")), "unit": item.payload.get("proposed_unit") or "",
            "status_at": (status_row or {}).get("status_at"), "sent_at": receipt.published_at if receipt else None,
            "change_id": receipt.change_id if receipt else None, "url": _item_url(item),
            "can_withdraw": status not in TERMINAL and withdrawal is None and item.pk not in replaced_by,
        })
    return rows, error


def visible_items(user, lead, reviewer_id=None, company_id=None):
    qs = HandoffItem.objects.exclude(kind=HandoffItem.Kind.WITHDRAW).select_related("reviewer")
    if not lead:
        qs = qs.filter(reviewer=user)
    elif reviewer_id:
        qs = qs.filter(reviewer_id=reviewer_id)
    if company_id is not None:
        qs = qs.filter(company_id=company_id)
    return qs


def heads(qs):
    """Only the newest item of each chain (a revised change is shown once, as its newest version)."""
    return qs.exclude(successors__kind__in=[k for k in HandoffItem.Kind.values if k != HandoffItem.Kind.WITHDRAW])


def company_badges(user, lead, company_id, handoff=None):
    """{"cells": {(data_point, grain, period_end): row}, "lines": {(accession, report, line): row}, "error": str}
    for the badges on the company statements view and the cell page. A reviewer sees only their own changes."""
    items = list(heads(visible_items(user, lead, company_id=company_id)).order_by("-created_at", "-id")[:500])
    rows, error = describe(items, handoff)
    cells, lines = {}, {}
    for row in rows:
        item = row["item"]
        targets = []
        if item.kind == HandoffItem.Kind.VALUE_WRONG and item.period_end:
            targets.append((cells, (item.data_point, item.grain, item.period_end)))
        if item.kind == HandoffItem.Kind.NEW_FIELD and item.data_point and item.period_end:
            targets.append((cells, (item.data_point, item.grain, item.period_end)))
        if item.accession and item.fsn_report is not None and item.fsn_line is not None:
            targets.append((lines, (item.accession, item.fsn_report, item.fsn_line)))
        for bucket, key in targets:
            current = bucket.get(key)
            if current is None or (current["terminal"] and not row["terminal"]):  # an open change wins the badge
                bucket[key] = row
    return {"cells": cells, "lines": lines, "error": error}


def open_change_rows(user):
    """The user's changes not yet in a final state (for the home page). Never raises."""
    try:
        items = list(heads(visible_items(user, lead=False)).order_by("-created_at", "-id")[:200])
        rows, _error = describe(items)
    except Exception:  # noqa: BLE001 - the home page must render without the pipeline database
        log.exception("review handoff: open changes read failed")
        return []
    return [r for r in rows if not r["terminal"]]
