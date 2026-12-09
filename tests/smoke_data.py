#!/usr/bin/env python3
"""Synthetic date ties, NULL posting keys, thread determinism and PageRank checks."""
from pathlib import Path
import importlib.util,json,math,random,sys
from datetime import date
import duckdb,numpy as np
ROOT=Path(__file__).resolve().parents[1]
for d in (ROOT/'code').glob('*'):
 if d.is_dir():sys.path.insert(0,str(d))
from pipeline_paths import load_config

def equivalent(actual,expected):
 assert len(actual)==len(expected)
 for a,b in zip(actual,expected):
  for x,y in zip(a,b):
   if isinstance(x,float) and isinstance(y,float):assert math.isclose(x,y,rel_tol=1e-12,abs_tol=1e-12),(x,y)
   else:assert x==y,(x,y)

def deterministic_history_checks():
    spec=importlib.util.spec_from_file_location('merge_step2',ROOT/'code/01_data_preparation/job_entries.py')
    merge=importlib.util.module_from_spec(spec);spec.loader.exec_module(merge)
    sql=merge.queries(load_config(),3)
    # Complete date ties, distinct end dates, NULL end/position, repeated position,
    # unmatched/zero-count prior postings, cross-border ties and missing outcomes.
    spells=[(90,'2019-12-01','2019-12-31','United States',10,100.,1),
            (20,'2020-01-01','2020-06-01','United States',20,200.,3),
            (10,'2020-01-01','2020-06-01','Canada',10,50.,2),
            (None,'2020-01-01','2020-06-01','United States',30,400.,4),
            (5,'2020-01-01',None,'United States',40,0.,None),
            (None,'2020-01-01',None,'Canada',20,None,1),
            (20,'2021-01-01','2021-02-01','United States',10,200.,2),
            (30,'2022-01-01',None,'United States',20,300.,3)]
    rows=[];expected=[]
    order=lambda x:(date.fromisoformat(x[1]),date.fromisoformat(x[2]) if x[2] else date.max,
                    x[0] if x[0] is not None else float('inf'))
    for uid in range(1000,1512):
        previous=None
        for pid,start,end,country,rcid,wage,sen in sorted(spells,key=order):
            start=date.fromisoformat(start);end=date.fromisoformat(end) if end else None
            rows.append((uid,pid,rcid,rcid*10,'k150','k50','category','code',country,'state',
                         country,start,end,sen,.5,wage))
            prev=previous
            growth=math.log(wage)-math.log(prev[5]) if prev and wage and wage>0 and prev[5] and prev[5]>0 else None
            promo=int(sen>prev[6]) if prev and sen is not None and prev[6] is not None else None
            share=({10:1.,20:0.}.get(prev[4]) if prev else None)
            flag=(int(prev[4]==10) if prev else None)
            expected.append((uid,start,end,pid,prev[1] if prev else None,prev[2] if prev else None,
                prev[0] if prev else None,prev[4] if prev else None,prev[3] if prev else None,
                prev[5] if prev else None,prev[6] if prev else None,growth,promo,share,flag,
                country=='United States' and bool(prev and prev[3]=='United States')))
            previous=(pid,start,end,country,rcid,wage,sen)
    permutations=[list(rows),list(reversed(rows))]
    for seed in [17,83,2026]:
        shuffled=list(rows);random.Random(seed).shuffle(shuffled);permutations.append(shuffled)
    baseline=None
    for threads in [1,4]:
        for values in permutations:
            con=duckdb.connect();con.execute(f'SET threads={threads}')
            con.execute('''CREATE TABLE entries(user_id BIGINT,position_id BIGINT,rcid BIGINT,
              ultimate_parent_rcid BIGINT,role_k150 VARCHAR,role_k50 VARCHAR,job_category VARCHAR,
              onet_code VARCHAR,country VARCHAR,state VARCHAR,metro_area VARCHAR,startdate DATE,
              enddate DATE,seniority INTEGER,remote_suitability DOUBLE,entry_wage DOUBLE)''')
            con.executemany('INSERT INTO entries VALUES ('+','.join(['?']*16)+')',values)
            con.execute('''CREATE TABLE postings_monthly AS SELECT rcid,'k50' AS role_k50,
              country,country AS metro_area,ym,CASE WHEN rcid=20 THEN 1. ELSE 0. END AS WFH_fully_office,
              0.::DOUBLE AS WFH_partial_office,CASE WHEN rcid=10 THEN 1. ELSE 0. END AS WFH_fully_remote,
              0.::DOUBLE AS WFH_territory_remote,0.::DOUBLE AS WFH_temporary_remote,
              CASE WHEN rcid=40 THEN 0. ELSE 1. END AS total_posts,
              CASE WHEN rcid=40 THEN NULL WHEN rcid=10 THEN 1. ELSE 0. END AS remote_share
              FROM (VALUES(10),(20),(40)) a(rcid),
                   (VALUES('United States'),('Canada')) b(country),
                   (VALUES(DATE '2019-12-01'),(DATE '2020-01-01'),(DATE '2021-01-01'),(DATE '2022-01-01')) c(ym)''')
            for name in ['entries_with_prev','entries_outcomes','entries_with_window','posting_candidates',
                         'posting_nearest','entries_treatment','entries_treatment_with_prevflags']:
                con.execute(sql[name])
            actual=con.execute('''SELECT user_id,startdate,enddate,position_id,prev_startdate,prev_enddate,
              prev_position_id,prev_rcid,prev_country,prev_wage,prev_seniority,log_wage_growth,promotion_at_entry,
              prev_remote_share_single,prev_eligible_sharp,
              country='United States' AND COALESCE(prev_country='United States',false) AS in_DDD
              FROM entries_treatment_with_prevflags ORDER BY user_id,startdate,enddate,position_id NULLS LAST''').fetchall()
            equivalent(actual,expected)
            if baseline is None:baseline=actual
            else:assert actual==baseline,'Input order/thread count changed predecessor/outcome/treatment/DDD'
            con.close()
    return {'positions':len(rows),'input_orders':len(permutations),'threads':[1,4],
            'cases':len(permutations)*2,'python_predecessor_oracle':True,
            'predecessor_outcomes_previous_treatment_DDD_stable':True}

def graph_check():
 spec=importlib.util.spec_from_file_location('centrality',ROOT/'code/01_data_preparation/employer_centrality.py')
 m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
 c=duckdb.connect();c.execute('CREATE TABLE positions(user_id BIGINT,position_id BIGINT,start_dt DATE,end_dt DATE,uprcid BIGINT,rcid BIGINT,country VARCHAR)')
 c.execute("INSERT INTO positions VALUES (1,1,'2020-01-01','2020-02-01',10,10,'United States'),(1,2,'2021-01-01','2021-02-01',92793476,92793476,'United States'),(1,3,'2022-01-01',NULL,20,20,'United States'),(2,4,'2020-01-01',NULL,10,10,'Canada'),(2,5,'2021-01-01',NULL,20,20,'Canada')")
 c.execute('CREATE TABLE legacy_blocks AS SELECT 999::BIGINT company_id')
 info=m.build_edges(c,m.EXCLUDE_IDS)
 assert info['removed_flow_count']==2
 assert c.execute('SELECT flow_count FROM clean_edges WHERE company_from=10 AND company_to=20').fetchone()[0]==1
 nodes,a,dangling=m.sparse_graph(c,'clean_edges');v,diag=m.solve_pagerank(a,dangling)
 import networkx as nx
 G=nx.DiGraph();G.add_weighted_edges_from([(10,20,1)])
 oracle=nx.pagerank(G,alpha=.85,tol=1e-14,max_iter=10000)
 np.testing.assert_allclose(v,[oracle[int(n)] for n in nodes],atol=1e-11,rtol=0)
 m.prestige_table(c,'clean_edges','reference',nodes,v)
 assert c.execute('SELECT pagerank FROM reference WHERE company_id=999').fetchone()[0]==0
 assert c.execute('SELECT COUNT(*) FROM reference WHERE company_id=92793476').fetchone()[0]==0
 return dict(remaining_edges=1,excluded_incident_transitions=2,networkx_agreement=True)

if __name__=='__main__':print(json.dumps(dict(synthetic=True,history=deterministic_history_checks(),centrality=graph_check()),indent=2))
