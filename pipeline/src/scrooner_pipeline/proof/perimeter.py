"""total_debt perimeter, a post-pass of the cell proof (audit R07, founder 2026-11-04 doc 02 item 5).

prove_component proves that the shown value is the sum of the parts the company's map names. It cannot know a part
is missing: MSFT served LongTermDebtCurrent + LongTermDebtNoncurrent in every year and was PROVEN, while the filings
print a face short-term debt line (FY2015-17) and finance lease liabilities in a note (FY2017-26). This pass judges
the PERIMETER: a PROVEN total_debt cell stays PROVEN only if its claim names

  1. every face (BS) short-term / current debt line the filing prints at the cell's column (SHORT_FACE_TAGS), and
  2. the finance-lease liability the filing discloses at that column: FinanceLeaseLiability, or Current +
     Noncurrent (pre-ASC 842: CapitalLeaseObligations, or Current + Noncurrent),
     unless the lease already sits inside a debt line the claim names (double count guard):
       - the filer's location list (FinanceLease{Current,Noncurrent}StatementOfFinancialPositionExtensibleList)
         names a balance-sheet tag the claim carries (MU: DebtCurrent, LongTermDebtAndCapitalLeaseObligations),
         given as `lease_locations` {adsh: {lease tag: (location tags)}}; or
       - the claim carries a LongTermDebtAndCapitalLeaseObligations* line (that tag includes leases); or
       - the lease tag is a calc child of a claim part in the filing.
     The location list is a text fact the FSN num file does not keep, so with no `lease_locations` the last two
     rules are the only guard.
  3. pre-ASC 842 capital lease obligations disclosed only in a note (R07 extension, Dhairya 2026-11-14, MSFT FY2016:
     25M in other current + 761M in other long-term liabilities, total_debt 54,247 not 53,461). Filers often tag
     them CapitalLeaseObligations{Current,Noncurrent} with a single us-gaap:BalanceSheetLocationAxis member and
     no undimensioned fact; the FSN load drops those dimensioned facts, so they come from the filing's instance
     (data-team/tags/line_map/_lease-locations-pre842-2026-11-14.csv: adsh, ddate, tag, member, value). Rule:
       - member names a non-debt line (OtherCurrentLiabilities, OtherNoncurrentLiabilities, AccruedLiabilities...):
         the obligation is outside debt and owed (one figure per member: Current + Noncurrent, else the total);
       - member names a debt line (Debt, Borrowings, NotesPayable, CommercialPaper...): inside, not owed;
       - no member: owed only when a calc arc puts it under a non-debt face line; inside when a calc arc puts it
         under a debt line or the claim carries a lease-named debt line (LongTermDebtAndCapitalLeaseObligations*);
         with no location evidence at all it is NOT owed and the cell goes to a reader (TMUS, WFC, CVS, DIS keep
         capital leases inside their debt-note totals, so absence is not evidence).
     Facts on any other axis (segment, class) are never consolidated amounts and are ignored.

A missing part turns PROVEN into DISAGREE, reason perimeter_incomplete, with checks.perimeter =
{status, missing: [{tag, value, kind}]}. Operating leases are never debt. The pass only ever lowers a verdict.

One decision with the resolver (common/debt_perimeter, 2026-12-22): a note finance lease is inside a claimed debt line
only by the evidence note_lease_inside names (the filer's location list, read back from the resolver row's flag since
FSN does not keep it; a calc arc; the LTD tie; an equal claimed debt line; a debt-and-lease total), else owed; a face
current-debt line is not owed when the claim carries a figure including current maturities that it and a face
noncurrent line add up to (current_inside_total).
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from scrooner_pipeline.common import debt_perimeter as dp
from scrooner_pipeline.common import instance_facts
from scrooner_pipeline.common.tag_aliases import with_aliases
from scrooner_pipeline.proof.fsn import FilingStructure, fsn_ddate
from scrooner_pipeline.proof.prove import (
    DISAGREE,
    PROVEN,
    Proof,
)

REASON = "perimeter_incomplete"

# face short-term / current debt lines (Tag Expert debt rules, data-team/tags/rules/bs.csv debt-lane members)
SHORT_FACE_TAGS = (
    "ShortTermBorrowings",
    "CommercialPaper",
    "DebtCurrent",
    "LongTermDebtCurrent",
    "ShortTermBankLoansAndNotesPayable",
    "OtherShortTermBorrowings",
    "LinesOfCreditCurrent",
    "ConvertibleDebtCurrent",
    "SecuredDebtCurrent",
    "NotesPayableCurrent",
    "LongTermDebtAndCapitalLeaseObligationsCurrent",
)
# (total tag, current tag, noncurrent tag): the total, else the two parts
LEASE_FAMILIES = (
    (
        "FinanceLeaseLiability",
        "FinanceLeaseLiabilityCurrent",
        "FinanceLeaseLiabilityNoncurrent",
    ),
    (
        "CapitalLeaseObligations",
        "CapitalLeaseObligationsCurrent",
        "CapitalLeaseObligationsNoncurrent",
    ),
)
LEASE_IN_DEBT_PREFIX = "LongTermDebtAndCapitalLeaseObligations"
DEBT_MEMBER_RE = re.compile(r"Debt|Borrowing|Notes|CommercialPaper|Loan|Credit")
OUTSIDE_MEMBER_RE = re.compile(r"Liabilit")


def member_kind(member: str) -> str:
    """'us-gaap:OtherCurrentLiabilitiesMember' -> 'outside_debt'; a debt-line member -> 'inside_debt'; else 'other'
    (rule 3: only a member naming a non-debt liability line makes the obligation owed)."""
    name = member.rpartition(":")[2]
    if DEBT_MEMBER_RE.search(name):
        return "inside_debt"
    return "outside_debt" if OUTSIDE_MEMBER_RE.search(name) else "other"


def instance_missing(
    s: FilingStructure,
    claim_tags: set[str],
    ddate,
    facts: dict[instance_facts.Key, instance_facts.InstanceFact] | None = None,
) -> list[dict[str, Any]]:
    """R07 rule 3: located note capital leases of this filing and column (the committed instance-facts file) that sit
    outside debt and that the claim does not name (as the located part, or the plain lease tag). One figure per
    member: Current + Noncurrent, else the total. A lease with no location member is not in the file's located
    set: it is never owed here (absence is not evidence; it goes to a reader)."""
    by_member: dict[str, list[instance_facts.InstanceFact]] = {}
    for f in instance_facts.at_column(s.adsh, ddate, facts):
        if f.axis != instance_facts.LOCATION_AXIS:
            continue  # a sale-leaseback transaction member says nothing about where the obligation is printed
        if f.value == 0 or member_kind(f.member) != "outside_debt":
            continue
        if not any(f.tag == t for fam in LEASE_FAMILIES for t in fam):
            continue
        by_member.setdefault(f.member, []).append(f)
    out: list[dict[str, Any]] = []
    for fs in by_member.values():
        parts = [f for f in fs if f.tag.endswith(("Current", "Noncurrent"))] or fs
        for f in parts:
            if f.part_tag in claim_tags or _names(claim_tags, f.tag):
                continue
            out.append(
                {
                    "tag": f.part_tag,
                    "value": str(f.value),
                    "kind": "instance_capital_lease",
                }
            )
    return out


def _names(claim_tags: set[str], tag: str) -> bool:
    """The claim names this tag, or an alias of it."""
    return any(a in claim_tags for a in with_aliases(tag)) or any(
        tag in with_aliases(c) for c in claim_tags
    )


def _value(s: FilingStructure, tag: str, ddate, qtrs: int) -> Decimal | None:
    for alt in with_aliases(tag):
        v = s.value(alt, ddate, qtrs)
        if v is not None and v.value != 0:
            return v.value
    return None


LEASE_DEBT_PREFIXES = (
    "LongTermDebtAndCapitalLeaseObligations",
    "LongTermDebtAndFinanceLease",
    "DebtAndCapitalLeaseObligations",
    "DebtCurrentAndFinanceLease",
    "LongTermDebtCurrentAndFinanceLease",
)
LEASE_LABEL_RE = re.compile(
    r"(?i)\b(finance|capital) lease|lease obligations|including (finance|capital) leases"
)
CURRENT_LEASE_DEBT_PREFIXES = (
    "LongTermDebtAndCapitalLeaseObligationsCurrent",
    "DebtCurrentAndFinanceLease",
    "LongTermDebtCurrentAndFinanceLease",
)


def _is_noncurrent_lease_debt(tag: str) -> bool:
    return tag in (
        "LongTermDebtAndCapitalLeaseObligations",
        "DebtAndCapitalLeaseObligations",
    ) or (tag.startswith("LongTermDebtAndFinanceLease") and tag.endswith("Noncurrent"))


def lease_in_debt(
    s: FilingStructure, claim_tags: set[str], ddate
) -> dict[str, str] | None:
    """Spec _perimeter-lease-in-debt-spec-2026-11-14 (IBM): the claim's debt lines already hold the finance leases.
    L1 by name: a claim-named line carries a lease-including tag family, or its face label names leases.
    L2 by value: a claim-named line equals a lease-including noncurrent fact of the same filing within rounding, and
    (when the filing reports a lease-including current fact) the claim-named current-debt lines are at least that
    figure minus rounding. Equality with a lease-including element is the evidence, never size. Returns
    {resolved_by, tag, value} or None."""
    for t in sorted(claim_tags):
        if t.startswith(LEASE_DEBT_PREFIXES):
            return {"resolved_by": "lease_in_debt_by_name", "tag": t, "value": ""}
    for ln in s.lines_on("BS"):
        if _names(claim_tags, ln.tag) and LEASE_LABEL_RE.search(ln.label or ""):
            return {
                "resolved_by": "lease_in_debt_by_name",
                "tag": ln.tag,
                "value": ln.label,
            }
    from scrooner_pipeline.common.presentation_scale import presentation_scale

    def tol(*vals: Decimal) -> Decimal:
        return Decimal("1.5") * Decimal(10) ** presentation_scale(list(vals))

    facts: dict[str, Decimal] = {}
    for (tag, dd, qtrs), vals in s.num.items():
        if dd != ddate or qtrs != 0 or not vals:
            continue
        v = vals[0].value
        if v != 0:
            facts[tag] = v
    claim_vals = {t: v for t in claim_tags if (v := _value(s, t, ddate, 0)) is not None}
    match = next(
        (
            (lt, lv, ct)
            for lt, lv in sorted(facts.items())
            if _is_noncurrent_lease_debt(lt)
            for ct, cv in sorted(claim_vals.items())
            if abs(cv - lv) <= tol(cv, lv)
        ),
        None,
    )
    if match is None:
        return None
    lt, lv, _ct = match
    current = [v for t, v in facts.items() if t.startswith(CURRENT_LEASE_DEBT_PREFIXES)]
    if current:
        need = max(current)
        have = sum(
            (v for t, v in claim_vals.items() if t in SHORT_FACE_TAGS), Decimal(0)
        )
        if have < need - tol(have, need):
            return None
    return {"resolved_by": "lease_in_debt_by_value", "tag": lt, "value": str(lv)}


def _parts_carry_total(
    s: FilingStructure,
    claim_tags: set[str],
    parts: tuple[str, str],
    total: Decimal,
    ddate,
) -> bool:
    printed: list[tuple[str, Decimal]] = []
    for t in parts:
        pv = _value(s, t, ddate, 0)
        if pv is not None:
            printed.append((t, pv))
    if not printed or not all(_names(claim_tags, t) for t, _v in printed):
        return False
    from scrooner_pipeline.common.presentation_scale import presentation_scale

    unit = Decimal(10) ** presentation_scale([total, *(v for _t, v in printed)])
    return (
        abs(sum((v for _t, v in printed), Decimal(0)) - total) <= Decimal("1.5") * unit
    )


def missing_parts(
    s: FilingStructure,
    claim_tags: set[str],
    ddate,
    lease_locations: dict[str, tuple[str, ...]] | None = None,
    instance: dict[instance_facts.Key, instance_facts.InstanceFact] | None = None,
    resolved: list[dict[str, str]] | None = None,
    resolver_flags: str | None = None,
) -> list[dict[str, Any]]:
    """Perimeter parts the filing prints at the column that the claim does not name. `resolved` collects the
    lease_in_debt evidence when a lease family is carried by a lease-including debt line."""
    out: list[dict[str, Any]] = []
    face = {ln.tag for ln in s.lines_on("BS")}
    required: dict[str, Decimal] = {}
    for tag in SHORT_FACE_TAGS:
        if tag not in face:
            continue
        v = _value(s, tag, ddate, 0)
        if v is not None:
            required[tag] = v
    for tag, v in required.items():
        if _names(claim_tags, tag):
            continue
        # a total the claim already carries through its children (DebtCurrent over LongTermDebtCurrent), or a
        # total whose children are themselves required, is not owed twice
        parents = s.calc_parents.get(tag, set())
        children = {c for c, _neg in s.calc_children.get(tag, [])}
        if any(_names(claim_tags, p) for p in parents):
            continue
        if children and any(c in required or _names(claim_tags, c) for c in children):
            continue
        # one current-debt line printed under two tags (AMAT: the face's ShortTermBorrowings and the note's
        # LongTermDebtCurrent are both 600M; AMD: DebtCurrent and LinesOfCreditCurrent both 136M): when a
        # claim-named current-debt tag carries the identical figure in the column, it is that line, not a second one
        if any(
            t != tag and _names(claim_tags, t) and _value(s, t, ddate, 0) == v
            for t in SHORT_FACE_TAGS
        ):
            continue
        if _current_inside_claimed_total(s, claim_tags, v, ddate):
            continue
        out.append({"tag": tag, "value": str(v), "kind": "face_short_term_debt"})
    in_debt_family = any(c.startswith(LEASE_IN_DEBT_PREFIX) for c in claim_tags)
    for total, cur, noncur in LEASE_FAMILIES:
        owed: list[tuple[str, Decimal]] = []
        tv = _value(s, total, ddate, 0)
        if tv is not None:
            owed = [(total, tv)]
        else:
            for t in (cur, noncur):
                v = _value(s, t, ddate, 0)
                if v is not None:
                    owed.append((t, v))
        if not owed:
            continue
        if _names(claim_tags, total):
            # the claim carries the family's TOTAL (Current + Noncurrent by definition): a part printed beside it is
            # inside it, never owed again (CRM FY2018: capital leases 295,317 named, the current 102,539 is part of it)
            if resolved is not None:
                resolved.append(
                    {"resolved_by": FAMILY_TOTAL, "tag": total, "value": ""}
                )
            continue
        # the claim names every printed part of the family and the parts add up to the printed total (WMT: Current
        # 551M + Noncurrent 5,816M = CapitalLeaseObligations 6,367M): the total is carried through its parts
        if tv is not None and _parts_carry_total(
            s, claim_tags, (cur, noncur), tv, ddate
        ):
            continue
        held = lease_in_debt(s, claim_tags, ddate)
        if held is not None:
            if resolved is not None:
                resolved.append(held)
            continue
        if total == "FinanceLeaseLiability" and not in_debt_family:
            kind = _note_lease_inside(
                s, claim_tags, ddate, owed, lease_locations, resolver_flags
            )
            if kind is not None:
                if resolved is not None:
                    resolved.append(
                        {
                            "resolved_by": f"note_lease_inside:{kind}",
                            "tag": total,
                            "value": "",
                        }
                    )
                continue
        for t, v in owed:
            if _names(claim_tags, t):
                continue
            locs = (lease_locations or {}).get(t, ())
            if in_debt_family:
                continue
            if locs and any(_names(claim_tags, loc) for loc in locs):
                continue  # the filer's own location list: the lease sits inside a debt line the claim carries
            if any(_names(claim_tags, p) for p in s.calc_parents.get(t, set())):
                continue
            out.append({"tag": t, "value": str(v), "kind": "finance_lease"})
    out.extend(instance_missing(s, claim_tags, ddate, instance))
    return out


FAMILY_TOTAL = "lease_family_total"
# a figure including current maturities, and the face noncurrent lines it can equal with the face current line
INCL_CURRENT_TAGS = (
    "LongTermDebt",
    "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
)
FACE_NONCURRENT_TAGS = (
    "LongTermDebtNoncurrent",
    "LongTermDebtAndCapitalLeaseObligations",
)


def _tol(*vals: Decimal) -> Decimal:
    from scrooner_pipeline.common.presentation_scale import presentation_scale

    return Decimal("1.5") * Decimal(10) ** presentation_scale(list(vals))


def _current_inside_claimed_total(
    s: FilingStructure, claim_tags: set[str], current: Decimal, ddate
) -> bool:
    """VST FY2022: the claim carries LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities 11,971; the face
    prints LongTermDebtCurrent 38 and LongTermDebtNoncurrent 11,933. The face current line is inside the claimed figure."""
    face = {ln.tag for ln in s.lines_on("BS")}
    noncurrent = [
        nv
        for t in FACE_NONCURRENT_TAGS
        if t in face and (nv := _value(s, t, ddate, 0)) is not None
    ]
    if not noncurrent:
        return False
    for t in INCL_CURRENT_TAGS:
        if not _names(claim_tags, t):
            continue
        tv = _value(s, t, ddate, 0)
        if tv is not None and dp.current_inside_total(
            current, noncurrent, tv, _tol(current, tv, *noncurrent)
        ):
            return True
    return False


def _note_lease_inside(
    s: FilingStructure,
    claim_tags: set[str],
    ddate,
    owed: list[tuple[str, Decimal]],
    lease_locations: dict[str, tuple[str, ...]] | None,
    resolver_flags: str | None,
) -> str | None:
    """The shared decision (common/debt_perimeter.note_lease_inside) on this filing's evidence for the finance-lease
    family: the location list (`lease_locations` naming a claimed line, else the resolver row's recorded answer, and
    the company's own list in its other filings, recorded on the same row), calc
    parents, the LTD tie, an equal claimed debt line, a debt-and-lease total."""
    fl = sum((v for _t, v in owed), Decimal(0))
    tags = (
        "FinanceLeaseLiability",
        "FinanceLeaseLiabilityCurrent",
        "FinanceLeaseLiabilityNoncurrent",
    )
    locs = {loc for t in tags for loc in (lease_locations or {}).get(t, ())}
    el = (
        "in"
        if any(_names(claim_tags, loc) for loc in locs)
        else dp.extensible_list_in_flags(resolver_flags)
    )
    parents = {p for t in tags for p in s.calc_parents.get(t, set())}
    claim_vals = {t: v for t in claim_tags if (v := _value(s, t, ddate, 0)) is not None}
    ltd = _value(s, "LongTermDebt", ddate, 0)
    face_ltd = sum(
        (
            v
            for t, v in claim_vals.items()
            if t.startswith("LongTermDebt") and t != "LongTermDebt"
        ),
        Decimal(0),
    )
    facts = {tag for (tag, dd, qtrs) in s.num if dd == ddate and qtrs == 0}
    return dp.note_lease_inside(
        extensible_list=el,
        calc_parents=parents,
        debt_lines={p for p in parents if _names(claim_tags, p)},
        ltd_tie=ltd is not None
        and bool(face_ltd)
        and abs(face_ltd - ltd - fl) <= _tol(face_ltd, ltd, fl),
        equals_debt_line=any(v == fl for v in claim_vals.values()),
        debt_and_lease_total=any(dp.DEBT_AND_LEASE_TOTAL.match(t) for t in facts),
        company_extensible_list=dp.company_extensible_list_in_flags(resolver_flags),
        debt_total=dp.debt_total_in_flags(resolver_flags),
    )


_LOCATOR_TAG = re.compile(r"\b(?:us-gaap|ifrs-full):([A-Z][A-Za-z0-9]+)")


def stated_tags(sh: Any) -> set[str]:
    """The elements a text_stated cell's locator names as its parts ('... (us-gaap:LongTermDebt +
    us-gaap:CapitalLeaseObligations + text_stated financing obligation) of ...'). The served value is that read, not the
    map's claim rows, so the perimeter judges what the value holds (CRM total_debt FY2018). Empty for any other cell."""
    ev = getattr(sh, "text_stated_evidence", None)
    if not getattr(sh, "text_stated", False) or not ev:
        return set()
    return set(_LOCATOR_TAG.findall(str(ev[1] or "")))


def apply_perimeter(
    proofs: list[Proof],
    structures: dict[str, FilingStructure],
    lease_locations: dict[str, dict[str, tuple[str, ...]]] | None = None,
    instance: dict[instance_facts.Key, instance_facts.InstanceFact] | None = None,
    resolver_flags: dict[Any, str] | None = None,
) -> int:
    """Post-pass over a company's proofs (in place). Returns the number of cells turned DISAGREE. `resolver_flags`
    {period_end: flags} of the company's total_debt resolver rows: the filer's location-list answer the resolver
    recorded (FSN does not keep it)."""
    n = 0
    for p in proofs:
        sh = p.shown
        if sh.data_point_name.removesuffix("_resolved") != "total_debt":
            continue
        if p.verdict != PROVEN or sh.claim is None or sh.period_grain != "I":
            continue
        s = structures.get(p.position_accession or "")
        if s is None:
            continue
        c = sh.claim
        stated = stated_tags(sh)
        claim_tags = set(c.tags) | {t for _sg, t in c.parts} | stated
        resolved: list[dict[str, str]] = []
        missing = missing_parts(
            s,
            claim_tags,
            fsn_ddate(sh.period_end),
            (lease_locations or {}).get(s.adsh),
            instance,
            resolved,
            (resolver_flags or {}).get(sh.period_end),
        )
        carried = [x["tag"] for x in resolved if x["resolved_by"] == FAMILY_TOTAL]
        if stated or carried:
            # rule perimeter_family_total (proof/rules.py): recorded so the rule-scoped re-prove selects this cell
            p.checks["perimeter_family_total"] = {
                "stated_tags": sorted(stated),
                "family_total": carried,
            }
        if not missing:
            p.checks["perimeter"] = {"status": "pass"}
            if resolved:
                p.checks["perimeter"]["resolved_by"] = resolved[0]["resolved_by"]
                p.checks["perimeter"]["matched"] = {
                    k: resolved[0][k] for k in ("tag", "value")
                }
            continue
        p.checks["perimeter"] = {"status": "fail", "missing": missing}
        p.verdict, p.reason_code = DISAGREE, REASON
        p.reason_text = (
            "total_debt perimeter incomplete: the filing prints "
            + ", ".join(f"{m['tag']} {m['value']}" for m in missing)
            + " not in the claim"
        )
        n += 1
    return n
