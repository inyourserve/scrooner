"""Writes rules/sector_group_ciks.csv (cik,group,sic) for the sector-template groups the resolver applies structurally (equity_reit).
Read-only: core.company.sic_code -> mapper.sector_templates.sic_group (the registry's sectors.csv is the one source of the SIC spans).
Run: DATABASE_URL=... PYTHONPATH=pipeline/src python3 data-team/tags/line_map/tools/sector_group_refresh.py"""
import csv, os, sys
import psycopg
from scrooner_pipeline.mapper.sector_templates import sic_group
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rules', 'sector_group_ciks.csv')
with psycopg.connect(os.environ['DATABASE_URL'], options='-c statement_timeout=100000 -c default_transaction_read_only=on') as c:
    rows = c.execute("select lpad(cik::text,10,'0'), sic_code from core.company").fetchall()
res = sorted((cik, sic_group(cik, int(sic) if sic not in (None, '') else None), sic) for cik, sic in rows)
w = csv.writer(open(OUT, 'w', newline='')); w.writerow(['cik', 'group', 'sic'])
w.writerows(r for r in res if r[1] == 'equity_reit')
print(sum(1 for r in res if r[1] == 'equity_reit'), 'equity_reit companies')
