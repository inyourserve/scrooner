"""FaceIndex.statement_filing answers from a column index instead of walking every print (232 of a 500 s proof,
2026-12-25). Same answer as the walk, and the period test runs once per distinct column."""

import random
from datetime import date

from scrooner_pipeline.common import authority as au

ENDS = [date(2023, 12, 31), date(2024, 3, 31), date(2024, 12, 31), date(2025, 1, 31)]


def index(seed: int, filings: int = 40) -> au.FaceIndex:
    rnd = random.Random(seed)
    face = au.FaceIndex()
    for i in range(filings):
        acc = f"0000000001-25-{i:06d}"
        if i % 7:  # some prints belong to a filing without a face line
            face.filings[acc] = (
                rnd.choice(["10-K", "10-Q", "10-K/A"]),
                rnd.choice(ENDS),
                (date(2025, 1, 1 + rnd.randrange(3)), 0.0),
            )
        for tag in ("Assets", "Revenues"):
            face.prints[(acc, tag)] = [
                (rnd.choice(au.FACE_STMTS), rnd.choice(ENDS), rnd.choice([0, 1, 4]))
                for _ in range(3)
            ]
    return face


def walk(face, stmt, start, end, ptype):
    best = None
    places = face.places()  # the shared order: an amendment stands in its original's place
    for (acc, _tag), cols in face.prints.items():
        meta = face.filings.get(acc)
        if meta is None or not any(
            au._STMT_FOLD.get(s, s) == stmt
            and au.column_matches(d, q, start, end, ptype)
            for s, d, q in cols
        ):
            continue
        if not au.face_column_eligible(meta[0], meta[1], end, ptype):
            continue
        if best is None or (places[acc], au._neg(acc)) > (best[0], au._neg(best[1])):
            best = (places[acc], acc)
    return best[1] if best else None


def test_same_filing_as_walking_every_print():
    answered = 0
    for seed in range(30):
        face = index(seed, filings=6)
        for stmt in ("BS", "IS", "CF", "EQ"):
            for end in ENDS:
                for start, ptype in (
                    (None, "instant"),
                    (date(end.year - 1, end.month, 28), "duration"),
                ):
                    want = walk(face, stmt, start, end, ptype)
                    assert face.statement_filing(stmt, start, end, ptype) == want
                    answered += want is not None
    assert answered > 100


def test_the_period_test_runs_once_per_distinct_column(monkeypatch):
    face = index(1, filings=500)
    calls = []
    real = au.column_matches
    monkeypatch.setattr(au, "column_matches", lambda *a: (calls.append(a), real(*a))[1])
    face.statement_filing("BS", None, ENDS[0], "instant")
    assert len(calls) <= len(ENDS) * 3
