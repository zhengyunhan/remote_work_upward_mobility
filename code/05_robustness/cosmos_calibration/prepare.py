#!/usr/bin/env python3
"""One readonly narrow RAW pass; recoverable per-source sufficient statistics.

Only a job-ID/signature/salary ledger is retained at advertisement level, to
verify counting and the prespecified salary distribution, never full ad rows.
"""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse
from pathlib import Path
from common import load, save, q, stage, connect, check_guards, stat, now

KEYS='rcid,role_k50,country,metro_area,seniority,year,month'
SUMS='count(*)::BIGINT n_ads,sum(ln(salary)) sum_log_salary,sum(pow(ln(salary),2)) sum_log_salary_sq'


def extract_sql(source):
    # Explicit projected columns; cached global observed geography modes are
    # not recomputed within year, seniority, positive salaries, or this sample.
    return f"""WITH narrow AS (
      SELECT job_id,rcid,role_k1500_v2,country,metro_area,seniority,
        TRY_CAST(salary AS DOUBLE) salary, TRY_CAST(post_date AS TIMESTAMP) post_ts,
        LOWER(CAST(salary_predicted AS VARCHAR)) IN ('false','0','f') observed
      FROM read_parquet({q(source)})
    ), standardized AS (
      SELECT p.job_id,p.rcid,r.role_k50_v2 role_k50,
        COALESCE(NULLIF(p.country,'empty'),oc.mode_value,p.country) country,
        COALESCE(NULLIF(p.metro_area,'empty'),om.mode_value,p.metro_area) metro_area,
        p.seniority,p.salary,year(p.post_ts)::INTEGER AS year,month(p.post_ts)::INTEGER AS month,
        md5(CAST(struct_pack(rcid:=p.rcid,role:=p.role_k1500_v2,country:=p.country,
          metro:=p.metro_area,seniority:=p.seniority,salary:=p.salary,post_ts:=p.post_ts) AS VARCHAR)) signature
      FROM narrow p LEFT JOIN roles r ON p.role_k1500_v2=r.role_k1500_v2
      LEFT JOIN observed_country oc ON p.rcid=oc.rcid
      LEFT JOIN observed_metro_area om ON p.rcid=om.rcid
      WHERE p.observed AND p.salary>0 AND isfinite(p.salary)
        AND p.post_ts>=TIMESTAMP '2020-01-01' AND p.post_ts<TIMESTAMP '2025-01-01'
    ) SELECT * FROM standardized WHERE country='United States'"""


def unique(c, table, key):
    assert not c.execute(f'SELECT 1 FROM {table} GROUP BY {key} HAVING count(*)>1 LIMIT 1').fetchall(), (table,key)


def main(cfg):
    check_guards(cfg);out=Path(cfg['out']);partials=out/'partials';partials.mkdir(exist_ok=True)
    c=connect(cfg)
    c.execute('ATTACH '+q(cfg['cache_db'])+' AS old (READ_ONLY)')
    # Small lookup-only copies release the old DB after opening. No raw cache scan.
    for name,key in [('roles','role_k1500_v2'),('observed_country','rcid'),('observed_metro_area','rcid')]:
        c.execute(f'CREATE TEMP TABLE {name} AS SELECT * FROM old.{name}')
        unique(c,name,key)
    c.execute('DETACH old')
    m=load(cfg['manifest']);files=m['source_files'];source_rows=[]
    for i,src in enumerate(files):
        p=Path(src['path']);s=p.stat()
        assert (s.st_size,s.st_mtime_ns)==(src['bytes'],src['mtime_ns']), ('RAW manifest changed',str(p))
        stem=f'{i:05d}';done=partials/(stem+'.json');monthly=partials/(stem+'_monthly.parquet');ids=partials/(stem+'_ids.parquet')
        if done.exists():
            v=load(done);assert v['source']==src and monthly.exists() and ids.exists()
            source_rows.append(v);continue
        stage(cfg,'raw_narrow_scan',completed_files=i,total_files=len(files),source=p.name)
        c.execute('CREATE OR REPLACE TEMP TABLE selected AS '+extract_sql(p))
        n=c.execute('SELECT count(*) FROM selected').fetchall()[0][0]
        assert c.execute('SELECT count(*) FROM selected WHERE job_id IS NULL').fetchall()[0][0]==0,'NULL job_id in eligible ads'
        # Both outputs derive from the materialized selected table: no second RAW read.
        for target,sql in [(monthly,f'SELECT {KEYS},{SUMS} FROM selected GROUP BY {KEYS}'),
                           (ids,'SELECT job_id,signature,salary,year FROM selected')]:
            tmp=target.with_suffix('.parquet.tmp')
            c.execute(f'COPY ({sql}) TO {q(tmp)} (FORMAT PARQUET,COMPRESSION ZSTD)');tmp.replace(target)
        v=dict(source=src,n_valid_us=n,completed_at=now(),monthly=monthly.name,ids=ids.name)
        save(done,v);source_rows.append(v);c.execute('DROP TABLE selected')
    n_total=sum(v['n_valid_us'] for v in source_rows)
    stage(cfg,'job_id_integrity',completed_files=len(files),valid_us_ads=n_total)
    c.execute('CREATE VIEW ledger AS SELECT * FROM read_parquet('+q(partials/'*_ids.parquet')+')')
    dup=c.execute('SELECT job_id,count(*) n,count(DISTINCT signature) signatures FROM ledger GROUP BY job_id HAVING count(*)>1').to_arrow_table()
    import pyarrow.parquet as pq
    pq.write_table(dup,out/'duplicate_job_ids.parquet')
    info=dict(status='PASS' if len(dup)==0 else 'BLOCKED',eligible_us_ads=n_total,
      duplicate_job_ids=len(dup),conflicting_job_ids=sum(x>1 for x in dup.column('signatures').to_pylist()),
      scope='US2020-2024, strict observed positive finite salaries, before calibration missingness',
      source_files=len(files),source_manifest=cfg['manifest'])
    save(out/'job_id_validation.json',info)
    if len(dup):
        stage(cfg,'blocked_job_id_duplicates',**info)
        raise RuntimeError('Repeated eligible job_id; no deduplication or calibration performed. Review conflict report.')
    yearly=c.execute('SELECT year,count(*) n_ads,min(salary) min_salary,max(salary) max_salary,quantile_cont(salary,[0.001,0.01,0.5,0.99,0.999]) quantiles FROM ledger GROUP BY year ORDER BY year').df()
    yearly.to_csv(out/'valid_ads_by_year.csv',index=False)
    stage(cfg,'monthly_statistics_merge',valid_us_ads=n_total)
    c.execute('CREATE TEMP TABLE monthly AS SELECT '+KEYS+',sum(n_ads)::BIGINT n_ads,sum(sum_log_salary) sum_log_salary,sum(sum_log_salary_sq) sum_log_salary_sq FROM read_parquet('+q(partials/'*_monthly.parquet')+') GROUP BY '+KEYS)
    unique(c,'monthly',KEYS)
    assert c.execute('SELECT sum(n_ads) FROM monthly').fetchall()[0][0]==n_total
    c.execute('COPY monthly TO '+q(out/'salary_seniority_monthly_US.parquet')+' (FORMAT PARQUET,COMPRESSION ZSTD)')
    c.execute('CREATE TEMP TABLE sizes AS SELECT * FROM read_parquet('+q(cfg['sizes'])+') WHERE year BETWEEN 2020 AND 2024')
    unique(c,'sizes','company_id,year')
    c.execute('CREATE TEMP TABLE with_size AS SELECT m.*,s.size_bucket FROM monthly m LEFT JOIN sizes s ON m.rcid=s.company_id AND m.year=s.year')
    assert c.execute('SELECT sum(n_ads) FROM with_size').fetchall()[0][0]==n_total
    c.execute("""COPY (SELECT year,sum(n_ads)::BIGINT n_valid_us_ads,
      sum(CASE WHEN size_bucket IS NULL THEN n_ads ELSE 0 END)::BIGINT n_missing_entity_size,
      sum(CASE WHEN seniority IS NULL OR seniority NOT BETWEEN 1 AND 7 THEN n_ads ELSE 0 END)::BIGINT n_invalid_seniority,
      sum(CASE WHEN role_k50 IS NULL THEN n_ads ELSE 0 END)::BIGINT n_missing_occupation,
      sum(CASE WHEN metro_area IS NULL THEN n_ads ELSE 0 END)::BIGINT n_missing_metro,
      sum(CASE WHEN size_bucket IS NOT NULL AND seniority BETWEEN 1 AND 7 AND role_k50 IS NOT NULL AND metro_area IS NOT NULL THEN n_ads ELSE 0 END)::BIGINT n_calibration_ads
      FROM with_size GROUP BY year ORDER BY year) TO """+q(out/'calibration_ads_by_year.csv')+' (HEADER,DELIMITER \',\')')
    c.execute('CREATE TEMP TABLE cal AS SELECT seniority,size_bucket,role_k50,metro_area,year,sum(n_ads)::BIGINT n_ads,sum(sum_log_salary) sum_log_salary,sum(sum_log_salary_sq) sum_log_salary_sq,sum(sum_log_salary)/sum(n_ads) mean_log_salary FROM with_size WHERE size_bucket IS NOT NULL AND seniority BETWEEN 1 AND 7 AND role_k50 IS NOT NULL AND metro_area IS NOT NULL GROUP BY ALL')
    c.execute('COPY cal TO '+q(out/'calibration_input.parquet')+' (FORMAT PARQUET,COMPRESSION ZSTD)')
    v=c.execute('SELECT count(*),sum(n_ads),sum(sum_log_salary),sum(sum_log_salary_sq) FROM cal').fetchall()[0]
    save(out/'preparation_validation.json',dict(status='PASS',valid_us_ads=n_total,monthly_cells=c.execute('SELECT count(*) FROM monthly').fetchall()[0][0],calibration_cells=v[0],calibration_ads=v[1],sum_log_salary=v[2],sum_log_salary_sq=v[3],single_raw_pass=True,job_id_unique=True,source_files=len(files)))
    check_guards(cfg);stage(cfg,'preparation_complete',valid_us_ads=n_total,calibration_cells=v[0],calibration_ads=v[1])

if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('config');args=a.parse_args();main(load(args.config))
