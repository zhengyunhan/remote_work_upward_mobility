#!/usr/bin/env python3
"""Portable consumer of the paper scientific functions; no private workflow operations."""

import sys as _sys
from pathlib import Path as _Path
_pkg=next(p for p in _Path(__file__).resolve().parents if (p/"run.py").is_file())
for _d in (_pkg/"code").glob("*"):
    if _d.is_dir():_sys.path.insert(0,str(_d))

import argparse,csv,json,hashlib,os,subprocess,math

from pathlib import Path

from datetime import datetime,timezone

import duckdb

from step10_common import q,load,save,sha,stat,guards

COLS=['row_id','rcid','eligible_sharp','f_prob','ethnicity_predicted','prev_role_k50',
 'prev_seniority','prev_wage','prev_pagerank_z','prev_parent_headcount','curr_parent_headcount',
 'curr_pagerank_z','prev_naics2','naics2','prev_metro_area','entry_year','log_wage_growth',
 'promotion_at_entry','cross_metro_move','size_pair_observed']

def now():return datetime.now(timezone.utc).isoformat()

def read(p):
 with open(p,newline='') as f:return list(csv.DictReader(f))

def write(p,rows):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
 keys=list(dict.fromkeys(k for r in rows for k in r))
 with p.open('w',newline='') as f:
  w=csv.DictWriter(f,fieldnames=keys,lineterminator='\n');w.writeheader();w.writerows(rows)

def connect(cfg):
 guards(cfg);c=duckdb.connect();c.execute('SET threads=6')
 for k,v in [('memory_limit','64GB'),('temp_directory',cfg['temp']),('max_temp_directory_size','300GB')]:c.execute('SET '+k+'='+q(v))
 return c

def rec(c,s):
 z=c.execute(s);return [dict(zip([x[0] for x in z.description],r)) for r in z.fetchall()]

def prepare(cfg):
 c=connect(cfg);target=Path(cfg['input']);assert not target.exists()
 assert set(COLS)<=set(x[0] for x in c.execute('DESCRIBE SELECT * FROM read_parquet('+q(cfg['main'])+')').fetchall())
 select=','.join('m.'+x for x in COLS)
 partial=str(target)+'.partial'
 c.execute('COPY (SELECT '+select+',w.w FROM read_parquet('+q(cfg['main'])+
  ') m JOIN read_parquet('+q(cfg['weights'])+') w USING(row_id) ORDER BY m.row_id) TO '+q(partial)+" (FORMAT PARQUET,COMPRESSION 'snappy')")
 Path(partial).replace(target);c.read_parquet(str(target)).create_view('d')
 count=rec(c,'SELECT count(*) n,count(DISTINCT row_id) unique_rows,sum(eligible_sharp=1) treated,sum(eligible_sharp=0) control FROM d')[0]
 assert count==dict(n=32248653,unique_rows=32248653,treated=1043785,control=31204868)
 mismatch=c.execute('SELECT count(*) FROM d JOIN read_parquet('+q(cfg['weights'])+') w USING(row_id) WHERE d.w IS DISTINCT FROM w.w').fetchone()[0];assert mismatch==0
 cover=rec(c,'''SELECT eligible_sharp,count(*) n,sum(rcid IS NULL) missing_rcid,sum(naics2 IS NULL) missing_destination_naics2,
  sum(size_pair_observed IS TRUE) size_pair_true,sum(size_pair_observed IS FALSE) size_pair_false,
  sum(size_pair_observed IS NULL) size_pair_null,
  sum(curr_pagerank_z IS NOT NULL AND prev_pagerank_z IS NOT NULL) centrality_pair,
  sum(log_wage_growth IS NOT NULL) wage_complete,sum(promotion_at_entry IS NOT NULL) promotion_complete
  FROM d GROUP BY eligible_sharp ORDER BY eligible_sharp''')
 write(Path(cfg['out'])/'input_coverage.csv',cover)
 for x in cover:assert x['missing_rcid']==x['missing_destination_naics2']==0
 assert not c.execute('SELECT count(*) FROM d WHERE size_pair_observed IS TRUE AND (curr_parent_headcount IS NULL OR prev_parent_headcount IS NULL OR NOT isfinite(curr_parent_headcount) OR NOT isfinite(prev_parent_headcount) OR curr_parent_headcount<0 OR prev_parent_headcount<0)').fetchone()[0]
 write(Path(cfg['out'])/'input_schema.csv',[dict(name=x[0],type=x[1]) for x in c.execute('DESCRIBE d').fetchall()])
 c.close();guards(cfg)
 save(Path(cfg['out'])/'input_validation.json',dict(status='PASS',**count,weight_mismatches=0,coverage=cover,
  no_global_outcome_complete_case=True,no_RAW_or_upstream_rebuild=True,input=cfg['input'],input_stat=stat(cfg['input'])))

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--config',required=True);a=p.parse_args();prepare(load(a.config))
