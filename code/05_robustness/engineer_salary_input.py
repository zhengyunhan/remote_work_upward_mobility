#!/usr/bin/env python3
"""Select destination Engineer records from the posted-salary model input."""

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
from company_pipeline import Stage,q,write_json

def rows(c,sql):
    cur=c.execute(sql);names=[x[0] for x in cur.description]
    return [dict(zip(names,r)) for r in cur.fetchall()]

def prepare(cfg,stage):
    assert cfg['scope']=='engineer' and cfg['specification']=='engineer_posted_salary' and cfg['enable_engineer'] is True
    if cfg.get('fixture',False):
        assert all(pq.ParquetFile(cfg[k]).metadata.num_rows<20000 for k in ['main','sidecar','weights','source_b3_input'])
    else:
        source=json.loads(Path(cfg['source_B3_config']).read_text());assert source['scope']=='overall'
        for key in ['main','weights','sidecar']:
            assert Path(cfg[key]).samefile(source[key]),('Engineer model requires the overall posted-salary input',key)
        assert Path(cfg['source_b3_input']).samefile(source['model_input'])
        assert Path(cfg['weights']).samefile(Path(cfg['root'])/'work/derived/weights_US.parquet')
    out=Path(cfg['model_input']);assert not out.exists();out.parent.mkdir(parents=True,exist_ok=True)
    c=duckdb.connect();c.execute("SET threads=6; SET memory_limit='40GB'")
    for key,view in [('main','baseline'),('weights','baseline_weights'),('sidecar','salary'),('source_b3_input','accepted_b3')]:
        c.read_parquet(cfg[key]).create_view(view)
    stage('project current Engineer membership only; no RAW or salary rematching')
    c.execute('''CREATE TABLE engineer AS SELECT row_id,eligible_sharp,job_category,treat_month,
        date_trunc('month',startdate) entry_month FROM baseline WHERE job_category='Engineer' ''')
    n,unique=c.execute('SELECT count(*),count(DISTINCT row_id) FROM engineer').fetchone();assert n==unique and n>0
    c.execute('''CREATE TABLE engineer_salary AS SELECT e.*,s.salary_match_month,s.posting_salary,s.n_salary_obs,
      s.salary_month_lag,s.log_posted_salary,s.baseline_treat_month,w.w,w.row_id IS NOT NULL in_baseline_IPW
      FROM engineer e LEFT JOIN salary s USING(row_id) LEFT JOIN baseline_weights w USING(row_id)''')
    check=rows(c,'''SELECT count(*) n,count(DISTINCT row_id) unique_ids,
      count(*) FILTER(WHERE baseline_treat_month IS DISTINCT FROM treat_month) remote_month_changed,
      count(*) FILTER(WHERE log_posted_salary IS NOT NULL AND
        (NOT isfinite(log_posted_salary) OR posting_salary<=0 OR NOT isfinite(posting_salary)
        OR abs(log_posted_salary-ln(posting_salary))>1e-10 OR n_salary_obs<1
        OR salary_month_lag IS NULL OR salary_month_lag NOT BETWEEN 0 AND 3
        OR date_diff('month',salary_match_month,entry_month) IS DISTINCT FROM salary_month_lag)) invalid_salary
      FROM engineer_salary''')[0]
    assert check['n']==check['unique_ids']==n and check['remote_month_changed']==check['invalid_salary']==0
    c.execute('''CREATE VIEW selected AS SELECT b.*,e.job_category FROM accepted_b3 b
      JOIN engineer e USING(row_id)''')
    expected='SELECT row_id FROM engineer_salary WHERE in_baseline_IPW AND log_posted_salary IS NOT NULL'
    bad=c.execute('SELECT count(*) FROM ('+expected+''') expected FULL JOIN selected USING(row_id)
      WHERE expected.row_id IS NULL OR selected.row_id IS NULL''').fetchone()[0];assert bad==0
    mismatch=c.execute('''SELECT count(*) FROM selected b JOIN engineer_salary e USING(row_id)
      WHERE b.eligible_sharp IS DISTINCT FROM e.eligible_sharp OR b.w IS DISTINCT FROM e.w
         OR b.log_posted_salary IS DISTINCT FROM e.log_posted_salary''').fetchone()[0];assert mismatch==0
    columns=[x[0] for x in c.execute('DESCRIBE accepted_b3').fetchall()]
    model_counts=rows(c,'''SELECT count(*) n,count(DISTINCT row_id) unique_ids,sum(eligible_sharp=1) treated,
      sum(eligible_sharp=0) control FROM selected''')[0]
    assert model_counts['n']==model_counts['unique_ids'] and model_counts['treated']>0 and model_counts['control']>0
    coverage=rows(c,'''WITH p AS (
      SELECT *,CASE WHEN in_baseline_IPW THEN 'Engineer_baseline_IPW' ELSE 'Engineer_outside_baseline_IPW' END population
      FROM engineer_salary)
      SELECT population,eligible_sharp,count(*) denominator_n,count(log_posted_salary) salary_valid_n,
        count(*) FILTER(WHERE log_posted_salary IS NOT NULL AND salary_match_month<>baseline_treat_month) different_remote_salary_month_n
      FROM p GROUP BY 1,2
      UNION ALL SELECT 'Engineer_full_main',eligible_sharp,count(*),count(log_posted_salary),
        count(*) FILTER(WHERE log_posted_salary IS NOT NULL AND salary_match_month<>baseline_treat_month)
      FROM p GROUP BY 2 ORDER BY 1,2''')
    for x in coverage:x['coverage']=x['salary_valid_n']/x['denominator_n']
    distances=rows(c,'''SELECT CASE WHEN in_baseline_IPW THEN 'Engineer_baseline_IPW' ELSE 'Engineer_outside_baseline_IPW' END population,
      eligible_sharp,salary_month_lag,count(*) n FROM engineer_salary GROUP BY 1,2,3 ORDER BY 1,2,3''')
    stage('select destination Engineer rows from the overall posted-salary input',rows=model_counts['n'])
    c.execute('COPY selected TO '+q(out)+" (FORMAT PARQUET,COMPRESSION 'snappy')")
    assert pq.ParquetFile(out).metadata.num_rows==model_counts['n']
    c.read_parquet(str(out)).create_view('published')
    identical=c.execute('SELECT count(*) FROM selected b FULL JOIN published p USING(row_id) WHERE '
      'b.row_id IS NULL OR p.row_id IS NULL OR '+' OR '.join(
      'b."'+x+'" IS DISTINCT FROM p."'+x+'"' for x in columns+['job_category'] if x!='row_id')).fetchone()[0]
    assert identical==0
    write_json(cfg['prepare_validation'],dict(status='PASS',scope='engineer',current_definition='job_category == "Engineer"',
      engineer_main_n=n,model_input=model_counts,coverage=coverage,month_distances=distances,
      main_sidecar_weight_join=check,expected_membership_mismatches=bad,
      baseline_treatment_weight_salary_mismatches=mismatch,export_mismatches=identical,
      all_B3_columns_unchanged=True,original_treat_month_and_salary_month_separate=True,
      RAW_read=False,salary_rematched=False,PS_reestimated=False,
      source_B3_input=cfg['source_b3_input'],source_sidecar=cfg['sidecar'],weights=cfg['weights']))
    c.close();stage('Engineer preparation validated',rows=model_counts['n'])

def main():
    p=argparse.ArgumentParser();p.add_argument('--config',required=True);p.add_argument('--stage-file');a=p.parse_args()
    prepare(json.loads(Path(a.config).read_text()),Stage(a.stage_file))
if __name__=='__main__':main()
