#!/usr/bin/env python3
"""Promote only the researcher-approved Step11A exposures; no RAW or job data."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse,csv,json
from pathlib import Path
import duckdb
import pyarrow.parquet as pq
from step10_common import load,save,guards,sha,stat,stage,q


def rec(c,sql):
    cur=c.execute(sql);names=[x[0] for x in cur.description]
    return [dict(zip(names,x)) for x in cur.fetchall()]


def write_csv(p,a):
    with Path(p).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(a[0]),lineterminator='\n');w.writeheader();w.writerows(a)


def prepare(cfg):
    guards(cfg)
    out,data=Path(cfg['out']),Path(cfg['data'])
    assert cfg['geography_count']==107 and cfg['main_occupations']==150
    assert len(cfg['metros'])==len(set(cfg['metros']))==107
    assert len(cfg['low_coverage_k150'])==8 and cfg['parent_fallback'] is False
    c=duckdb.connect();c.execute('SET threads=6');c.execute("SET memory_limit='16GB'")
    stage(cfg,'promoting approved fixed Step11A exposures; preserving native keys')
    for t,p in [('s',cfg['source_panel']),('b',cfg['source_thickness']),('r',cfg['source_remoteability'])]:
        c.execute(f'CREATE VIEW {t} AS SELECT * FROM read_parquet({q(p)})')
    c.execute('CREATE TABLE metro_scope(origin_metro VARCHAR PRIMARY KEY)')
    c.executemany('INSERT INTO metro_scope VALUES (?)',[(m,) for m in cfg['metros']])
    c.execute('CREATE TABLE low_coverage(previous_k150 VARCHAR PRIMARY KEY)')
    c.executemany('INSERT INTO low_coverage VALUES (?)',[(x['previous_k150'],) for x in cfg['low_coverage_k150']])
    assert c.execute('SELECT count(*)=count(DISTINCT previous_k150) FROM r').fetchall()[0][0]
    assert c.execute('SELECT count(*) FROM r').fetchall()[0][0]==150
    assert c.execute('SELECT count(*) FROM r WHERE mapping_coverage<.5').fetchall()[0][0]==8
    assert c.execute('SELECT count(*) FROM low_coverage l FULL JOIN r ON l.previous_k150=r.previous_k150 WHERE (l.previous_k150 IS NOT NULL) IS DISTINCT FROM (r.mapping_coverage<.5)').fetchall()[0][0]==0
    assert c.execute('SELECT count(*) FROM r WHERE NOT isfinite(remoteability_mapped_only_candidate) OR remoteability_mapped_only_candidate IS NULL').fetchall()[0][0]==0
    c.execute('''CREATE TABLE exposure_r AS SELECT previous_k150,
      remoteability_mapped_only_candidate AS R,mapping_coverage,
      n_baseline_starts,n_mapped_starts,n_teleworkable_starts,
      previous_k150 IN (SELECT previous_k150 FROM low_coverage) AS low_coverage_frozen
      FROM r''')
    c.execute('''CREATE TABLE exposure_thin AS SELECT b.* EXCLUDE(thin_parent_observed_candidate),
      CASE WHEN n_parent_employers>0 THEN -ln(1+n_parent_employers) ELSE NULL END AS Thin,
      n_positive_parent_starts::DOUBLE/n_baseline_starts AS observed_parent_start_coverage
      FROM b INNER JOIN metro_scope USING(origin_metro)''')
    assert c.execute('SELECT count(*) FROM exposure_thin WHERE n_parent_employers=0 AND Thin IS NOT NULL').fetchall()[0][0]==0
    c.execute('''CREATE TABLE metro_all AS SELECT s.*,
      e.R AS approved_R,e.mapping_coverage AS approved_mapping_coverage,e.low_coverage_frozen,
      t.Thin AS approved_Thin,t.observed_parent_start_coverage,
      t.n_baseline_starts AS approved_n_baseline_starts,t.n_positive_parent_starts,
      t.n_parent_employers AS approved_n_parent_employers
      FROM s INNER JOIN metro_scope USING(origin_metro)
      LEFT JOIN exposure_r e USING(previous_k150)
      LEFT JOIN exposure_thin t USING(origin_metro,previous_k150)''')
    # Prove the promotion of candidates to approved R/Thin has no new definition.
    assert c.execute('''SELECT count(*) FROM metro_all WHERE
      approved_R IS DISTINCT FROM remoteability_mapped_only_candidate OR
      approved_mapping_coverage IS DISTINCT FROM mapping_coverage OR
      approved_Thin IS DISTINCT FROM thin_parent_observed_candidate''').fetchall()[0][0]==0
    assert c.execute('SELECT count(*) FROM metro_all').fetchall()[0][0]==c.execute('SELECT count(*) FROM s INNER JOIN metro_scope USING(origin_metro)').fetchall()[0][0]
    flow=[]
    for label,src,pred in [('Step11A_all_including_missing_origin','s','TRUE'),
                           ('frozen_native_107_metros','metro_all','TRUE'),
                           ('observed_parent_Thin','metro_all','approved_Thin IS NOT NULL'),
                           ('finite_R_and_Thin','metro_all','isfinite(approved_Thin) AND isfinite(approved_R)')]:
        x=rec(c,f'''SELECT count(*) AS cell_years,sum(n_transitions)::BIGINT AS transitions,
          sum(n_wage)::BIGINT AS wage_valid_transitions,sum(n_promotion)::BIGINT AS promotion_valid_transitions,
          count(DISTINCT origin_metro) AS native_metros,count(DISTINCT previous_k150) AS k150
          FROM {src} WHERE {pred}''')[0];flow.append(dict(stage=label,**x))
    write_csv(out/'input_sample_flow.csv',flow)
    c.execute('''CREATE TABLE approved_panel AS SELECT
      row_number() OVER(ORDER BY origin_metro,previous_k150,entry_year)::BIGINT AS cell_year_id,
      origin_metro,previous_k150,entry_year,n_transitions,n_wage,sum_log_wage_growth,mean_log_wage_growth,
      n_promotion,sum_promotion,promotion_rate,approved_R AS R,approved_Thin AS Thin,
      approved_mapping_coverage AS mapping_coverage,low_coverage_frozen,
      observed_parent_start_coverage
      FROM metro_all WHERE isfinite(approved_Thin) AND isfinite(approved_R)''')
    assert c.execute('SELECT count(DISTINCT origin_metro),count(DISTINCT previous_k150) FROM approved_panel').fetchall()[0]==(107,150)
    assert c.execute('SELECT count(*) FROM (SELECT origin_metro,previous_k150,entry_year,count(*) n FROM approved_panel GROUP BY 1,2,3 HAVING n>1)').fetchall()[0][0]==0
    outputs={}
    def export(sql,name):
        p=data/name;assert not p.exists(),('Do not overwrite',p)
        c.execute(f'COPY ({sql}) TO {q(p)} (FORMAT PARQUET,COMPRESSION ZSTD)')
        outputs[name]=dict(path=str(p),rows=pq.ParquetFile(p).metadata.num_rows,**stat(p))
    export('SELECT * FROM exposure_r ORDER BY previous_k150','remoteability_k150_approved.parquet')
    export('SELECT * FROM exposure_thin ORDER BY origin_metro,previous_k150','market_thickness_metro_k150_approved.parquet')
    export('SELECT * FROM approved_panel ORDER BY cell_year_id','transition_panel_approved.parquet')
    samples=[];yearly=[]
    for outcome,n,total,mean in [('log_wage_growth','n_wage','sum_log_wage_growth','mean_log_wage_growth'),
                                ('promotion_at_entry','n_promotion','sum_promotion','promotion_rate')]:
        name=outcome+'_input.parquet'
        sql=f'''SELECT cell_year_id,origin_metro,previous_k150,entry_year,
          {n} AS n_valid,{total} AS outcome_sum,{mean} AS y,R,Thin,
          mapping_coverage,low_coverage_frozen,observed_parent_start_coverage FROM approved_panel
          WHERE {n}>0 AND {mean} IS NOT NULL ORDER BY cell_year_id'''
        export(sql,name)
        c.execute(f'CREATE OR REPLACE VIEW outcome_input AS {sql}')
        for spec,pred in [('main_DDD','entry_year<>2020'),('event_study','TRUE'),
                          ('drop8_DDD','entry_year<>2020 AND NOT low_coverage_frozen')]:
            z=rec(c,f'''SELECT count(*) AS cell_years,sum(n_valid)::BIGINT AS valid_transitions,
              count(DISTINCT origin_metro) AS native_metros,count(DISTINCT previous_k150) AS k150,
              count(*) FILTER(WHERE entry_year<=2019) AS pre_cell_years,
              count(*) FILTER(WHERE entry_year>=2021) AS post_cell_years,
              sum(n_valid) FILTER(WHERE entry_year<=2019)::BIGINT AS pre_valid_transitions,
              sum(n_valid) FILTER(WHERE entry_year>=2021)::BIGINT AS post_valid_transitions,
              sum(n_valid*mapping_coverage)/sum(n_valid) AS mean_baseline_mapping_coverage_transition_weighted,
              min(mapping_coverage) AS minimum_baseline_mapping_coverage,
              sum(n_valid*observed_parent_start_coverage)/sum(n_valid) AS mean_baseline_parent_coverage_transition_weighted
              FROM outcome_input WHERE {pred}''')[0]
            samples.append(dict(outcome=outcome,spec=spec,**z))
        for z in rec(c,'''SELECT entry_year,count(*) AS cell_years,sum(n_valid)::BIGINT AS valid_transitions,
             count(DISTINCT origin_metro) AS native_metros,count(DISTINCT previous_k150) AS k150,
             min(n_valid) AS minimum_valid_n,median(n_valid) AS median_valid_n,
             sum(outcome_sum)/sum(n_valid) AS transition_weighted_outcome_mean FROM outcome_input GROUP BY 1 ORDER BY 1'''):
            yearly.append(dict(outcome=outcome,**z))
    write_csv(out/'candidate_model_samples.csv',samples);write_csv(out/'outcome_year_support.csv',yearly)
    parent=rec(c,'''SELECT count(*) AS metro_occupation_cells,sum(n_baseline_starts)::BIGINT AS baseline_starts,
       sum(n_positive_parent_starts)::BIGINT AS positive_parent_starts,
       sum(n_null_parent_starts)::BIGINT AS null_parent_starts,
       sum(n_positive_parent_starts)::DOUBLE/sum(n_baseline_starts) AS parent_start_coverage,
       count(*) FILTER(WHERE n_parent_employers=0) AS zero_valid_parent_cells,
       min(n_parent_employers) AS min_parent,median(n_parent_employers) AS median_parent,max(n_parent_employers) AS max_parent
       FROM exposure_thin''')
    write_csv(out/'observed_parent_coverage.csv',parent)
    save(out/'prepared_input_manifest.json',dict(run_id=cfg['run_id'],source_data_version=cfg['source_data_version'],
        outputs=outputs,source_panel=cfg['source_panel'],authorization=cfg['authorization'],
        R_scope=cfg['remoteability_scope'],geography=cfg['geography_definition'],regression_executed=False))
    guards(cfg);c.close();stage(cfg,'approved Step11B narrow cell panels ready')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',required=True)
    prepare(load(p.parse_args().config))
