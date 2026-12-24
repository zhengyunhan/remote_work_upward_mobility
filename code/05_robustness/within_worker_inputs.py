#!/usr/bin/env python3
"""Prepare within-individual inputs and nearest-control pairs without Cartesian joins."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse,hashlib,json
from datetime import datetime,timezone
from pathlib import Path
import duckdb
PAIR_COLS=['row_id','entry_year','entry_month','eligible_sharp','f_prob','prev_wage','prev_seniority','job_category','log_wage_growth','promotion_at_entry','cross_metro_move','curr_parent_headcount','curr_pagerank_z']
IPW_COLS=list(dict.fromkeys(PAIR_COLS+['role_k50','seniority','entry_wage','metro_area','curr_size_bucket','prev_size_bucket','ethnicity_predicted','prev_role_k50','prev_naics2','prev_metro_area','prev_pagerank_z','prev_parent_headcount','country']))
def q(x):return "'"+str(x).replace("'","''")+"'"
def dump(p,x):
    p=Path(p);t=p.with_name(p.name+'.tmp');t.write_text(json.dumps(x,indent=2,default=str)+'\n');t.replace(p)
def guard(cfg):
    for p,st in cfg.get('input_stats',{}).items():
        s=Path(p).stat();assert dict(bytes=s.st_size,mtime_ns=s.st_mtime_ns,inode=s.st_ino)==st,p
    for p,h in cfg.get('guard_sha256',{}).items():assert hashlib.sha256(Path(p).read_bytes()).hexdigest()==h,p
def records(c,sql):
    x=c.execute(sql);return [dict(zip([z[0] for z in x.description],r)) for r in x.fetchall()]
def connect(cfg):
    guard(cfg);Path(cfg['temp_dir']).mkdir(parents=True,exist_ok=True)
    c=duckdb.connect(cfg['pair_cache'])
    c.execute('SET threads='+str(cfg.get('threads',6)))
    for k,v in [('memory_limit',cfg.get('memory_limit','96GB')),('temp_directory',cfg['temp_dir']),('max_temp_directory_size',cfg.get('max_temp','1TB'))]:c.execute('SET '+k+'='+q(v))
    c.execute('SET preserve_insertion_order=false')
    c.read_parquet(cfg['main']).create_view('main')
    c.read_parquet(cfg['weights']).create_view('weights')
    return c
def export(c,sql,p):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
    if p.exists() or Path(str(p)+'.partial').exists():raise FileExistsError(p)
    partial=Path(str(p)+'.partial');c.execute('COPY ('+sql+') TO '+q(partial)+" (FORMAT PARQUET,COMPRESSION 'snappy')");partial.replace(p)
def ensure_entries(c,cfg):
    if c.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='entries' AND table_type='BASE TABLE'").fetchone()[0]:return
    # physical input order is the stable final tie-breaker in original data.table sorts.
    c.execute("CREATE TABLE entries AS SELECT file_row_number input_seq,row_id,user_id,entry_year,entry_month,role_k50,eligible_sharp,"
      "entry_year*12+month(entry_month) time_index FROM read_parquet("+q(cfg['main'])+",file_row_number=true) "
      "WHERE user_id IS NOT NULL AND entry_year IS NOT NULL AND entry_month IS NOT NULL AND eligible_sharp IS NOT NULL")
    n=c.execute('SELECT count(*),count(DISTINCT row_id) FROM entries').fetchone();assert n[0]==n[1]
def pairs(c,cfg,same):
    slug='same' if same else 'all';target=cfg['pairs_'+slug];diag=Path(cfg['run_dir'])/('pairs_'+slug+'_validation.json')
    if Path(target).exists() or diag.exists():raise FileExistsError(target)
    ensure_entries(c,cfg);role=',role_k50' if same else ''
    valid=' AND role_k50 IS NOT NULL' if same else ''
    c.execute(f"""CREATE TABLE controls_{slug} AS SELECT * FROM (
      SELECT row_id,user_id,time_index,input_seq,role_k50,
      row_number() OVER(PARTITION BY user_id{role},time_index ORDER BY input_seq) rn
      FROM entries WHERE eligible_sharp=0 {valid}) WHERE rn=1""")
    eq=' AND e.role_k50=p.role_k50' if same else ''
    eq2=' AND e.role_k50=n.role_k50' if same else ''
    # Only the nearest predecessor and successor in time can minimize absolute distance.
    # Equal distances choose earlier time; identical time chooses first physical input row.
    c.execute(f"""CREATE TABLE nearest_{slug} AS SELECT e.row_id row_id_remote,e.user_id pid,e.time_index remote_time,
      p.row_id prev_id,p.time_index prev_time,n.row_id next_id,n.time_index next_time
      FROM (SELECT * FROM entries WHERE eligible_sharp=1 {valid}) e
      ASOF LEFT JOIN controls_{slug} p ON e.user_id=p.user_id {eq} AND e.time_index>=p.time_index
      ASOF LEFT JOIN controls_{slug} n ON e.user_id=n.user_id {eq2} AND e.time_index<=n.time_index""")
    c.execute(f"""CREATE TABLE pairs_{slug} AS SELECT pid,row_id_remote,
      CASE WHEN prev_id IS NULL THEN next_id WHEN next_id IS NULL THEN prev_id
        WHEN remote_time-prev_time<=next_time-remote_time THEN prev_id ELSE next_id END row_id_onsite,
      CASE WHEN prev_id IS NULL THEN next_time-remote_time WHEN next_id IS NULL THEN remote_time-prev_time
        ELSE least(remote_time-prev_time,next_time-remote_time) END time_diff
      FROM nearest_{slug}""")
    counts=records(c,f"""SELECT count(*) remote_episodes,count(row_id_onsite) complete_pairs,
      count(DISTINCT pid) FILTER(WHERE row_id_onsite IS NOT NULL) unique_users,
      count(DISTINCT row_id_onsite) distinct_controls,
      count(row_id_onsite)-count(DISTINCT row_id_onsite) control_reuses,
      count(DISTINCT row_id_remote) distinct_remote FROM pairs_{slug}""")[0]
    assert counts['remote_episodes']==counts['distinct_remote']
    bad=c.execute(f"""SELECT count(*) FROM pairs_{slug} p JOIN entries r ON p.row_id_remote=r.row_id
      LEFT JOIN entries o ON p.row_id_onsite=o.row_id
      WHERE r.eligible_sharp<>1 OR (p.row_id_onsite IS NOT NULL AND
      (o.row_id IS NULL OR o.eligible_sharp<>0 OR o.user_id<>r.user_id OR
      p.time_diff<>abs(r.time_index-o.time_index) {"OR o.role_k50 IS DISTINCT FROM r.role_k50" if same else ""}))""").fetchone()[0]
    assert bad==0
    export(c,f'SELECT * FROM pairs_{slug} ORDER BY pid,row_id_remote',target)
    dump(diag,dict(status='PASS',variant=slug,**counts,key_treatment_user_role_mismatch=bad,
      calendar_month_index='entry_year*12 + calendar month(entry_month)',
      original_tie_rule='stable earliest onsite in sorted time_index order, then original physical input order',
      controls_reusable=True,require_same_seniority=False,unmatched_remote_placeholders_retained=True,
      algorithm='two ASOF joins on unique control month; no per-user Cartesian expansion'))
    return counts
def inputs(c,cfg,action):
    if action=='pair_inputs':
        for slug in ['all','same']:
            assert json.loads((Path(cfg['run_dir'])/('pairs_'+slug+'_validation.json')).read_text())['status']=='PASS'
        c.execute('CREATE TABLE used_pair_ids AS SELECT row_id_remote row_id FROM pairs_all UNION SELECT row_id_onsite FROM pairs_all WHERE row_id_onsite IS NOT NULL UNION SELECT row_id_remote FROM pairs_same UNION SELECT row_id_onsite FROM pairs_same WHERE row_id_onsite IS NOT NULL')
        export(c,'SELECT '+','.join('m.'+x for x in PAIR_COLS)+' FROM main m SEMI JOIN used_pair_ids u USING(row_id) ORDER BY row_id',cfg['pair_input'])
        n=c.execute('SELECT count(*) FROM used_pair_ids').fetchone()[0]
        dump(Path(cfg['run_dir'])/'pair_inputs_validation.json',dict(status='PASS',unique_episode_rows=n,all_outcomes_retained_with_original_missingness=True,no_IPW_filter=True))
    elif action=='ipw_input':
        counts=records(c,'SELECT count(*) n,count(DISTINCT m.row_id) unique_rows,sum(eligible_sharp=1) treated,sum(eligible_sharp=0) control FROM main m JOIN weights w USING(row_id)')[0]
        assert counts['n']==counts['unique_rows']==c.execute('SELECT count(*) FROM weights').fetchone()[0]
        if cfg.get('expected_ipw_n'):assert counts['n']==cfg['expected_ipw_n']
        export(c,'SELECT '+','.join('m.'+x for x in IPW_COLS)+' FROM main m JOIN weights w USING(row_id) ORDER BY row_id',cfg['ipw_input'])
        dump(Path(cfg['run_dir'])/'ipw_inputs_validation.json',dict(status='PASS',**counts,global_outcome_complete_case_filter=False,weights_source=cfg['weights']))
def main():
    p=argparse.ArgumentParser();p.add_argument('--config',required=True);p.add_argument('--action',choices=['pairs_all','pairs_same','pair_inputs','ipw_input'],required=True);a=p.parse_args()
    cfg=json.loads(Path(a.config).read_text());run=Path(cfg['run_dir']);sf=run/'prepare_stage.json'
    run.mkdir(parents=True, exist_ok=True)
    Path(cfg['pair_cache']).parent.mkdir(parents=True, exist_ok=True)
    dump(sf,dict(stage=a.action,stage_updated_at=datetime.now(timezone.utc).isoformat()))
    c=connect(cfg)
    if a.action.startswith('pairs_'):pairs(c,cfg,a.action=='pairs_same')
    else:inputs(c,cfg,a.action)
    c.close();guard(cfg);dump(sf,dict(stage=a.action+':complete',stage_updated_at=datetime.now(timezone.utc).isoformat()))
    print('PASS '+a.action,flush=True)
if __name__=='__main__':main()
