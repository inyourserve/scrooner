"""Read-only dry run of mapper/cell_rules.authority_gate (no write: the gate spy stops resolve_for_company before its delete/insert,
on a default_transaction_read_only connection). Usage: PYTHONPATH=pipeline/src SCROONER_RULES_ENABLED=company_tag_map.select@1
python pipeline/scripts/authority_gate_dry_run.py <company_id,...> <out.jsonl>. Per company: held (with reasons), recited, fsn_served,
refined, newly_proven and lost_proven against analytics.cell_proof PROVEN rows."""
import os, sys, json, time, psycopg
from decimal import Decimal
from scrooner_pipeline.mapper import company_tag_map as ctm, cell_rules as cr, resolve as rv

class Stop(Exception): pass
cap = {}
orig = cr.authority_gate
def spy(conn, cells, stats):
    cap["before"] = [dict(c) for c in cells]
    cap["after"] = orig(conn, cells, stats)
    cap["stats"] = stats
    raise Stop
cr.authority_gate = spy
ids = [int(x) for x in sys.argv[1].split(",")]
out = open(sys.argv[2], "a")
OPTS = "-c statement_timeout=900000 -c idle_in_transaction_session_timeout=0 -c default_transaction_read_only=on"
conn = psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10, options=OPTS)
managed = rv._load_managed_concept_ids(conn); info = ctm.load_concept_info(conn); conn.commit()
for cid in ids:
    t = time.time(); cap.clear()
    try:
        ctm.resolve_for_company(conn, cid, managed, info, None, commit=False)
    except Stop:
        pass
    except Exception as e:
        print(json.dumps({"cid": cid, "error": f"{type(e).__name__}: {e}"[:300]}), file=out, flush=True)
        try:
            conn.rollback()
        except psycopg.Error:
            conn = psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=10, options=OPTS)
        continue
    conn.rollback()
    if "before" not in cap:
        print(json.dumps({"cid": cid, "error": "gate not reached"}), file=out, flush=True); continue
    b = {(c["canonical_concept_id"], c["period_id"]): c for c in cap["before"]}
    a = {(c["canonical_concept_id"], c["period_id"]): c for c in cap["after"]}
    with conn.cursor() as cur:
        cur.execute("select data_point_name, period_start, period_end, shown_value from analytics.cell_proof where company_id=%s and verdict='PROVEN'", (cid,))
        proven = {}
        for dp, s, e, v in cur.fetchall():
            proven.setdefault((dp, s, e), set()).add(Decimal(v))
        cur.execute("select id, start_date, end_date from core.period where id = any(%s)", ([k[1] for k in b],))
        per = {i: (s, e) for i, s, e in cur.fetchall()}
    conn.rollback()
    def pv(k, v):
        s, e = per[k[1]]; n = info[k[0]][0]
        return Decimal(v) in (proven.get((n, s, e), set()) | proven.get((n.removesuffix("_resolved"), s, e), set()))
    newly = [k for k in a if pv(k, a[k]["value"]) and not pv(k, b[k]["value"])]
    lost = [k for k in b if pv(k, b[k]["value"]) and (k not in a or not pv(k, a[k]["value"]))]
    st = cap["stats"]; hr = {}
    for h in st["authority_held"]:
        hr[h["reason"]] = hr.get(h["reason"], 0) + 1
    nm = lambda k: (info[k[0]][0], str(per[k[1]][1]))
    print(json.dumps({"cid": cid, "secs": round(time.time() - t), "cells": len(b), "cited_nonauth": sum(1 for c in cap["before"] if c.get("source_fact_ids") and c not in cap["after"]),
        "held": len(st["authority_held"]), "held_reasons": hr, "recited": st["authority_recited"], "fsn_served": st["authority_fsn_served"],
        "refined": len(st["precision_refined"]), "newly_proven": len(newly), "lost_proven": len(lost),
        "newly_ex": [nm(k) + (str(b[k]["value"]), str(a[k]["value"])) for k in newly[:4]],
        "lost_ex": [nm(k) + (str(b[k]["value"]), str(a[k]["value"]) if k in a else None) for k in lost],
        "held_ex": [nm((h["canonical_concept_id"], h["period_id"])) + (h["detail"][:120],) for h in st["authority_held"][:4]]}, default=str), file=out, flush=True)
conn.close()
