#!/usr/bin/env python3
"""Read-only baseline consumers: observed salary sidecar and narrow model input."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse, hashlib, json, os
from datetime import date, datetime, timezone
from pathlib import Path
import duckdb

FE = ['prev_seniority','ethnicity_predicted','prev_role_k50','prev_naics2','prev_metro_area','entry_year']
KEYS = ['rcid','role_k50','country','metro_area','ym']
MODEL_COLS = ['row_id','eligible_sharp','f_prob','prev_wage','prev_pagerank_z','prev_parent_headcount'] + FE

def q(x): return "'"+str(x).replace("'","''")+"'"
def write_json(p,x):
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True)
    t=p.with_name(p.name+'.tmp'); t.write_text(json.dumps(x,indent=2,default=str)+'\n'); t.replace(p)
def stat(p):
    s=Path(p).stat(); return dict(bytes=s.st_size,mtime_ns=s.st_mtime_ns,inode=s.st_ino)
def records(c,sql):
    a=c.execute(sql); names=[x[0] for x in a.description]; return [dict(zip(names,r)) for r in a.fetchall()]
def assert_inputs(cfg):
    for p,v in cfg.get('input_stats',{}).items(): assert stat(p)==v, 'Input changed: '+p
    for p,h in cfg.get('guard_sha256',{}).items(): assert hashlib.sha256(Path(p).read_bytes()).hexdigest()==h, p

def prepare(cfg,stage_file=None):
    assert cfg['scope']=='overall', 'Salary matching requires the overall scope; engineering selection is a separate consumer'
    assert_inputs(cfg)
    def stage(name,**kw):
        x=dict(stage=name,stage_updated_at=datetime.now(timezone.utc).isoformat(),**kw)
        print(json.dumps(x,default=str),flush=True)
        if stage_file:write_json(stage_file,x)
    outputs=[Path(cfg[k]) for k in ['sidecar','model_input','prepare_validation']]
    for p in outputs:
        if p.exists() or Path(str(p)+'.partial').exists():raise FileExistsError(p)
        p.parent.mkdir(parents=True,exist_ok=True)
    db=Path(cfg['cache_db'])
    if db.exists():raise FileExistsError(db)
    Path(cfg['temp_dir']).mkdir(parents=True,exist_ok=True)
    c=duckdb.connect(str(db))
    c.execute(f"SET threads={int(cfg.get('threads',6))}")
    c.execute('SET memory_limit='+q(cfg.get('memory_limit','96GB')))
    c.execute('SET temp_directory='+q(cfg['temp_dir']))
    c.execute('SET max_temp_directory_size='+q(cfg.get('max_temp','1TB')))
    c.execute('SET preserve_insertion_order=false')
    c.read_parquet(cfg['main']).create_view('m')
    c.read_parquet(cfg['weights']).create_view('w')
    stage('baseline projection and unique-key checks')
    c.execute('CREATE TABLE entries AS SELECT row_id,rcid,role_k50,country,metro_area,entry_month,treat_month,eligible_sharp FROM m')
    n=c.execute('SELECT count(*),count(DISTINCT row_id),count(row_id),min(entry_month),max(entry_month) FROM entries').fetchone()
    assert n[0]==n[1]==n[2]
    assert c.execute("SELECT count(*) FROM entries WHERE country<>'United States' OR year(entry_month) NOT BETWEEN 2020 AND 2024 OR eligible_sharp NOT IN (0,1)").fetchone()[0]==0
    wn=c.execute('SELECT count(*),count(DISTINCT row_id),count(row_id) FROM w').fetchone(); assert wn[0]==wn[1]==wn[2]
    ipw=records(c,'SELECT count(*) n,sum(eligible_sharp=1) treated,sum(eligible_sharp=0) control FROM entries JOIN w USING(row_id)')[0]
    assert ipw['n']==wn[0]
    if cfg.get('expected_main_n') is not None:assert n[0]==cfg['expected_main_n']
    if cfg.get('expected_ipw') is not None:assert ipw==cfg['expected_ipw'],(ipw,cfg['expected_ipw'])
    stage('salary monthly projection; preserve observed-subset geography and original cell means')
    c.read_parquet(cfg['salary_monthly']).create_view('salary_input')
    # No per-advertisement positivity filter or re-aggregation: Step1A AVG is immutable.
    c.execute("""CREATE TABLE salary_scope AS SELECT rcid,role_k50,country,metro_area,
      make_date(year,month,1) ym,posting_salary,n_salary_obs
      FROM salary_input WHERE country='United States'
      AND make_date(year,month,1) BETWEEN (SELECT min(entry_month)-INTERVAL '3 months' FROM entries)
      AND (SELECT max(entry_month) FROM entries)""")
    duplicates=c.execute('SELECT count(*) FROM (SELECT '+','.join(KEYS)+' FROM salary_scope GROUP BY ALL HAVING count(*)>1)').fetchone()[0]
    assert duplicates==0,'Salary monthly key duplicates'
    bad=c.execute('SELECT count(*) FROM salary_scope WHERE posting_salary IS NULL OR NOT isfinite(posting_salary) OR n_salary_obs IS NULL OR n_salary_obs<=0').fetchone()[0]
    assert bad==0,'Unexpected salary schema/values; do not silently change validity rules'
    salary_stats=records(c,'SELECT count(*) scoped_monthly_cells,sum(n_salary_obs) observed_ads,sum(posting_salary<=0) nonpositive_cells_not_log_valid FROM salary_scope')[0]
    stage('candidate matching: employer/K50/country/metro; entry month and prior three inclusive')
    c.execute("""CREATE TABLE salary_nearest AS SELECT e.row_id,
      max(s.ym) salary_match_month,arg_max(s.posting_salary,s.ym) posting_salary,
      arg_max(s.n_salary_obs,s.ym) n_salary_obs
      FROM entries e JOIN salary_scope s ON e.rcid=s.rcid AND e.role_k50=s.role_k50
      AND e.country=s.country AND e.metro_area=s.metro_area
      AND s.ym BETWEEN e.entry_month-INTERVAL '3 months' AND e.entry_month
      WHERE s.posting_salary>0 GROUP BY e.row_id""")
    stage('one-to-one sidecar and independent latest-valid-month check')
    c.execute("""CREATE TABLE sidecar AS SELECT e.row_id,n.salary_match_month,n.posting_salary,n.n_salary_obs,
      date_diff('month',n.salary_match_month,e.entry_month)::INTEGER salary_month_lag,
      ln(n.posting_salary) log_posted_salary,e.treat_month baseline_treat_month
      FROM entries e LEFT JOIN salary_nearest n USING(row_id)""")
    sn=c.execute('SELECT count(*),count(DISTINCT row_id),count(row_id) FROM sidecar').fetchone()
    assert sn==(n[0],)*3
    assert c.execute("SELECT count(*) FROM sidecar WHERE salary_match_month IS NOT NULL AND (salary_month_lag NOT BETWEEN 0 AND 3 OR posting_salary<=0 OR n_salary_obs<=0 OR NOT isfinite(log_posted_salary))").fetchone()[0]==0
    # A separate anti-join verifies that no newer eligible positive-mean cell was skipped.
    skipped=c.execute("""SELECT count(*) FROM entries e JOIN sidecar n USING(row_id)
      WHERE EXISTS (SELECT 1 FROM salary_scope s WHERE s.rcid=e.rcid AND s.role_k50=e.role_k50
      AND s.country=e.country AND s.metro_area=e.metro_area AND s.posting_salary>0
      AND s.ym BETWEEN e.entry_month-INTERVAL '3 months' AND e.entry_month
      AND (n.salary_match_month IS NULL OR s.ym>n.salary_match_month))""").fetchone()[0]
    assert skipped==0
    bad_values=c.execute("""SELECT count(*) FROM entries e JOIN sidecar n USING(row_id)
      LEFT JOIN salary_scope s ON s.rcid=e.rcid AND s.role_k50=e.role_k50 AND s.country=e.country
      AND s.metro_area=e.metro_area AND s.ym=n.salary_match_month
      WHERE n.salary_match_month IS NOT NULL AND (s.ym IS NULL OR n.posting_salary IS DISTINCT FROM s.posting_salary
      OR n.n_salary_obs IS DISTINCT FROM s.n_salary_obs)""").fetchone()[0]
    assert bad_values==0
    coverage=records(c,"""SELECT CASE WHEN w.row_id IS NULL THEN 'outside_baseline_IPW' ELSE 'baseline_IPW' END population,
      e.eligible_sharp,count(*) n,count(s.salary_match_month) salary_valid_n,
      sum(CASE WHEN s.salary_match_month IS NOT NULL AND s.salary_match_month<>e.treat_month THEN 1 ELSE 0 END) different_remote_salary_month_n
      FROM entries e JOIN sidecar s USING(row_id) LEFT JOIN w USING(row_id) GROUP BY 1,2 ORDER BY 1,2""")
    distances=records(c,"""SELECT CASE WHEN w.row_id IS NULL THEN 'outside_baseline_IPW' ELSE 'baseline_IPW' END population,
      e.eligible_sharp,s.salary_month_lag,count(*) n FROM entries e JOIN sidecar s USING(row_id)
      LEFT JOIN w USING(row_id) GROUP BY 1,2,3 ORDER BY 1,2,3""")
    stage('narrow regression input: baseline ATT only, no salary PS or new complete-case restrictions')
    c.execute('CREATE TABLE model_input AS SELECT '+','.join('m.'+v for v in MODEL_COLS)+',s.log_posted_salary,w.w FROM m JOIN w USING(row_id) JOIN sidecar s USING(row_id) WHERE s.log_posted_salary IS NOT NULL')
    mn=records(c,'SELECT count(*) n,count(DISTINCT row_id) unique_ids,sum(eligible_sharp=1) treated,sum(eligible_sharp=0) control FROM model_input')[0]
    assert mn['n']==mn['unique_ids']==sum(x['salary_valid_n'] for x in coverage if x['population']=='baseline_IPW')
    assert c.execute('SELECT count(*) FROM model_input a JOIN w USING(row_id) WHERE a.w IS DISTINCT FROM w.w OR NOT isfinite(a.w) OR a.w<=0').fetchone()[0]==0
    for name,key in [('sidecar','sidecar'),('model_input','model_input')]:
        p=Path(cfg[key]);partial=Path(str(p)+'.partial')
        c.execute('COPY (SELECT * FROM '+name+' ORDER BY row_id) TO '+q(partial)+" (FORMAT PARQUET,COMPRESSION 'snappy')")
        partial.replace(p)
    assert_inputs(cfg)
    validation=dict(status='PASS',main_n=n[0],sidecar_n=sn[0],baseline_ipw=ipw,salary_scope=salary_stats,
      coverage=coverage,month_distances=distances,model_input=mn,monthly_duplicate_keys=duplicates,
      skipped_newer_valid_months=skipped,salary_value_mismatches=bad_values,
      treatment_and_weights='Immutable baseline main/weight inputs; row_id joins; no re-estimation',
      salary_definition='Step1A nonpredicted nonmissing advertisement arithmetic mean; nearest positive finite cell mean, inclusive 0..3 months; ln(mean salary)',
      geography='Unchanged Step1A salary-subset global per-employer country/metro modes; entity rcid and exact K50/country/metro equality; company display ignored',
      raw_positions_postings_read=False,scope='overall',input_stats={p:stat(p) for p in cfg.get('input_stats',{})})
    write_json(cfg['prepare_validation'],validation);stage('completed',main_rows=n[0],salary_ipw_rows=mn['n'])
    c.close();return validation

def main():
    p=argparse.ArgumentParser();p.add_argument('--config',required=True);p.add_argument('--stage-file');a=p.parse_args()
    prepare(json.loads(Path(a.config).read_text()),a.stage_file)
if __name__=='__main__':main()
