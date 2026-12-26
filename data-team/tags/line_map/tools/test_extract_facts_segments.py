"""extract.sql `facts`: a consolidated value with no dimension is 'tag|ddate|value'; every other instant fact of a balance-sheet line
tag carries its co-registrant and segments: 'tag|ddate||coregistrant|segments|value'. The subquery itself runs here on temp tables."""
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


def _facts_subquery():
    sql = open(os.path.join(HERE, 'extract.sql')).read()
    start = sql.index(' (select string_agg', sql.index('-- every instant fact of a balance-sheet line tag'))
    end = sql.index(' facts\nfrom fl;', start)
    return sql[start:end].replace('fsn.', 't_')


@pytest.mark.skipif(not os.environ.get('SCROONER_TEST_DATABASE_URL'), reason='SCROONER_TEST_DATABASE_URL is not configured')
def test_facts_records_carry_coregistrant_and_segments():
    psycopg = pytest.importorskip('psycopg')
    with psycopg.connect(os.environ['SCROONER_TEST_DATABASE_URL']) as conn:
        conn.execute("""
          create temp table ln (filing_id int, stmt text, tag_id int) on commit drop;
          create temp table t_tag (id int, tag text) on commit drop;
          create temp table t_dim (id int, segments text) on commit drop;
          create temp table t_value (filing_id int, tag_id int, ddate date, qtrs int, dim_id int, coreg text, iprx int, value numeric) on commit drop;
          insert into ln values (1,'BS',10), (1,'BS',11);
          insert into t_tag values (10,'LongTermDebt'), (11,'NotesPayable');
          insert into t_dim values (0,''), (1,'BusinessSegments=FordCredit;'), (2,'LegalEntity=Sub;');
          insert into t_value values
            (1,10,'2021-12-31',0,0,null,0,5), (1,10,'2021-12-31',0,1,null,0,7), (1,10,'2021-12-31',0,1,null,1,8),
            (1,11,'2021-12-31',0,2,'Sub',0,9), (1,11,'2019-01-01',0,0,null,0,1)
        """)
        got = conn.execute("with fl as (select 1 as id, date '2021-12-31' as period) select " + _facts_subquery() + " from fl").fetchone()[0]
        conn.rollback()
    assert sorted(got.split('~')) == [
        'LongTermDebt|2021-12-31|5', 'LongTermDebt|2021-12-31||' + '|BusinessSegments=FordCredit;|7',
        'NotesPayable|2021-12-31||Sub|LegalEntity=Sub;|9']
