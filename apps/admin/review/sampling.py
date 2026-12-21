"""Reproducible stratified sample of served cells, and the reviewer split.

Same population + same seed + same settings -> the same cells, the same double-review cells and the same assignment.
The population is sorted by cell key before drawing, so database row order never matters. Allocation is proportional
(largest remainder), which keeps the sample self-weighting: the plain error rate over the sample estimates the
population's rate without re-weighting.
"""
import random
from decimal import ROUND_HALF_UP, Decimal

from .warehouse import cell_key

STRATA_DIMENSIONS = {
    "company": lambda r: str(r["company_id"]),
    "statement": lambda r: r["statement"],
    "grain": lambda r: r["grain"],
    "verdict": lambda r: r["pipeline_verdict"] or "NO_PROOF",
}
DEFAULT_STRATA = ["company", "statement", "grain", "verdict"]


def stratum_of(row, dims):
    return "|".join(f"{d}={STRATA_DIMENSIONS[d](row)}" for d in dims)


def allocate(sizes, n):
    """Largest-remainder proportional allocation of n over strata sizes (deterministic: ties by stratum name)."""
    total = sum(sizes.values())
    if total == 0 or n <= 0:
        return {k: 0 for k in sizes}
    n = min(n, total)
    quotas = {k: Decimal(size) * n / total for k, size in sizes.items()}
    alloc = {k: int(q) for k, q in quotas.items()}
    remaining = n - sum(alloc.values())
    order = sorted(sizes, key=lambda k: (-(quotas[k] - alloc[k]), k))
    for k in order:
        if remaining == 0:
            break
        if alloc[k] < sizes[k]:
            alloc[k] += 1
            remaining -= 1
    return alloc


def draw(population, n, seed, dims=None, double_share=Decimal("0.10")):
    dims = list(dims or DEFAULT_STRATA)
    unknown = set(dims) - set(STRATA_DIMENSIONS)
    if unknown:
        raise ValueError(f"unknown strata: {sorted(unknown)}")
    rng = random.Random(f"scrooner-review|{seed}")
    strata = {}
    for row in sorted(population, key=cell_key):
        strata.setdefault(stratum_of(row, dims), []).append(row)
    alloc = allocate({k: len(v) for k, v in strata.items()}, n)
    chosen = []
    for name in sorted(strata):
        k = alloc[name]
        if k:
            for row in rng.sample(strata[name], k):
                chosen.append({**row, "stratum": name})
    rng.shuffle(chosen)
    n_double = int((Decimal(len(chosen)) * Decimal(double_share)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    double_idx = set(rng.sample(range(len(chosen)), min(n_double, len(chosen))))
    for i, row in enumerate(chosen):
        row["double_review"] = i in double_idx
    return chosen


def split_reviewers(cells, reviewer_ids, seed):
    """Assign each cell to one reviewer (two distinct ones for double-review cells), balancing load.

    Returns [(position, [reviewer_id, ...])]. Deterministic for the same seed and reviewer list."""
    reviewer_ids = sorted(set(reviewer_ids))
    if not reviewer_ids:
        raise ValueError("pick at least one reviewer")
    if any(c["double_review"] for c in cells) and len(reviewer_ids) < 2:
        raise ValueError("double review needs at least two reviewers")
    rng = random.Random(f"scrooner-review-split|{seed}")
    load = {r: 0 for r in reviewer_ids}
    out = []
    for position, cell in enumerate(cells):
        need = 2 if cell["double_review"] else 1
        ranked = sorted(reviewer_ids, key=lambda r: (load[r], rng.random()))
        picked = ranked[:need]
        for r in picked:
            load[r] += 1
        out.append((position, picked))
    return out
