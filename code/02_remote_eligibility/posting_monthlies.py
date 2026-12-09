#!/usr/bin/env python3
"""Build monthly postings, salary sidecar and Figure 1B counts from one narrow cache."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse
from datetime import datetime, timezone
import glob
import hashlib
import json
import os
from pathlib import Path
import time
import duckdb
import pyarrow.parquet as pq
from pipeline_paths import load_config, prepare_output, require_inputs, assert_unique_keys

ARRANGEMENTS = ['fully_office', 'partial_office', 'fully_remote',
                'territory_remote', 'temporary_remote']
COUNTS = ['WFH_' + name for name in ARRANGEMENTS]
TOTAL = '(' + ' + '.join(COUNTS) + ')'
REMOTE = '(' + ' + '.join('WFH_' + name for name in ARRANGEMENTS[1:]) + ')'
KEYS = ['rcid','role_k50','country','metro_area','year','month']


def q(value):
    return "'" + str(value).replace("'", "''") + "'"


def geo_modes(con, relation, prefix):
    # Preserve separate global modes and lexical tie-breaking in each input scope.
    for column in ['country', 'metro_area']:
        con.execute(f"""
        CREATE TABLE {prefix}_{column} AS
        SELECT rcid, {column} AS mode_value FROM (
          SELECT rcid, {column}, COUNT(*) AS n,
            ROW_NUMBER() OVER (PARTITION BY rcid ORDER BY COUNT(*) DESC, {column}) AS rn
          FROM {relation}
          WHERE rcid IS NOT NULL AND {column} IS NOT NULL AND {column}<>'empty'
          GROUP BY rcid,{column}
        ) WHERE rn=1
        """)
    con.execute(f"""
    CREATE VIEW {prefix}_base AS
    SELECT EXTRACT(YEAR FROM post_ts) AS year, EXTRACT(MONTH FROM post_ts) AS month,
      p.company,p.rcid,p.role_k50,
      COALESCE(NULLIF(p.country,'empty'),mc.mode_value,p.country) AS country,
      COALESCE(NULLIF(p.metro_area,'empty'),mm.mode_value,p.metro_area) AS metro_area,
      p.remote_clean,p.remote_type_normalized,p.posting_salary
    FROM {relation} p
    LEFT JOIN {prefix}_country mc USING(rcid)
    LEFT JOIN {prefix}_metro_area mm USING(rcid)
    """)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--stage-file',type=Path)
    parser.add_argument('--resume-after-modes',type=Path,help='Approved provenance JSON for an unchanged completed raw/mode cache')
    parser.add_argument('--rebuild-monthlies',action='store_true',help='Approved replacement of unvalidated company-split monthly cache tables; requires resume provenance')
    args=parser.parse_args(argv)
    if args.rebuild_monthlies and not args.resume_after_modes:
        parser.error('--rebuild-monthlies requires --resume-after-modes')
    cfg=load_config(args.config)
    require_inputs(cfg,['postings_raw_glob','role_lookup'])
    diagnostics=Path(cfg['postings_diagnostics_dir'])
    outputs={
      'monthly':Path(cfg['postings_monthly']),
      'salary':Path(cfg['postings_salary_monthly']),
      'trend':Path(cfg['postings_trend']),
      'r28':diagnostics/'r28_monthly_counts_US_2020_2024.csv',
      'labels':diagnostics/'remote_labels_by_month_US_2020_2024.csv',
      'manifest':diagnostics/'postings_build_manifest.json'}
    for path in outputs.values():
        prepare_output(path)
        if Path(str(path)+'.partial').exists():
            raise FileExistsError('Unfinished output requires inspection: '+str(path)+'.partial')
    cache=Path(cfg['postings_cache_db']) if args.resume_after_modes else prepare_output(cfg['postings_cache_db'])
    Path(cfg['temp_dir']).mkdir(parents=True,exist_ok=True)
    files=sorted(glob.glob(cfg['postings_raw_glob'],recursive=True))
    begin=time.monotonic()
    def stage(name,completed,**known):
        state={'stage':name,'stage_updated_at':datetime.now(timezone.utc).isoformat(),
               'completed_tasks':completed,'total_tasks':9,**known}
        print(json.dumps(state),flush=True)
        if args.stage_file:
            args.stage_file.parent.mkdir(parents=True,exist_ok=True)
            temp=args.stage_file.with_name(args.stage_file.name+'.tmp')
            temp.write_text(json.dumps(state,indent=2));temp.replace(args.stage_file)
    stage('lookup validation and input manifest',0,input_files=len(files))
    manifest={'started_at':datetime.now(timezone.utc).isoformat(),'config':cfg,
        'source_files':[{'path':f,'bytes':Path(f).stat().st_size,'mtime_ns':Path(f).stat().st_mtime_ns} for f in files],
        'role_lookup_sha256':hashlib.sha256(Path(cfg['role_lookup']).read_bytes()).hexdigest(),
        'main_geography_modes':'all postings, global per rcid; separate country/metro modes',
        'salary_geography_modes':'nonpredicted and nonmissing salary subset, global per rcid',
        'salary_rule':"LOWER(CAST(salary_predicted AS VARCHAR)) IN ('false','0','f') AND TRY_CAST(salary AS DOUBLE) IS NOT NULL; retain AVG and zero/negative values; log validity is downstream",
        'scope':'All available countries/years retained in monthly outputs; only Figure 1B/diagnostics US 2020-2024',
        'aggregation_key':KEYS,'company_display':'MIN(company); never a grouping or matching key',
        'cache':str(cache),'outputs':{k:str(v) for k,v in outputs.items()}}
    if args.resume_after_modes:
        provenance=json.loads(args.resume_after_modes.read_text())
        expected_phase='monthlies_unvalidated' if args.rebuild_monthlies else 'geography_modes'
        if (provenance['completed_phase']!=expected_phase
            or Path(provenance['cache']).resolve()!=cache.resolve()
            or cache.stat().st_size!=provenance['cache_bytes']
            or cache.stat().st_mtime_ns!=provenance['cache_mtime_ns']
            or manifest['source_files']!=provenance['source_files']
            or manifest['role_lookup_sha256']!=provenance['role_lookup_sha256']):
            raise ValueError('Resume cache/source fingerprint mismatch; do not reuse')
    con=duckdb.connect(str(cache))
    try:
        con.execute(f"SET threads={cfg['threads']}")
        con.execute(f"SET memory_limit={q(cfg['postings_memory_limit'])}")
        con.execute(f"SET temp_directory={q(cfg['temp_dir'])}")
        con.execute(f"SET max_temp_directory_size={q(cfg['max_temp_size'])}")
        con.execute("SET preserve_insertion_order=false")
        if args.resume_after_modes:
            tables={name:count for name,count in con.execute("SELECT table_name,estimated_size FROM duckdb_tables() WHERE internal=false").fetchall()}
            required={'roles','categories','raw','main_country','main_metro_area','observed_country','observed_metro_area'}
            if not required.issubset(tables):
                raise ValueError('Cache lacks the completed raw/mode prefix')
            monthly_names={'monthly','salary_monthly'}
            archives={name+'_company_split_unvalidated' for name in monthly_names}
            if args.rebuild_monthlies:
                if not monthly_names.issubset(tables) or archives.intersection(tables):
                    raise ValueError('Expected two unvalidated monthly tables and no prior archived rebuild')
                if {'trend','r28','label_counts'}.intersection(tables):
                    raise ValueError('Refuse to replace monthly tables with existing dependent products')
            elif monthly_names.intersection(tables):
                raise ValueError('Monthly tables exist; explicit approved rebuild is required')
            if tables['raw']!=provenance['raw_rows']:
                raise ValueError('Cached raw row metadata does not match the original run')
            if con.execute("SELECT * FROM roles EXCEPT SELECT * FROM read_parquet("+q(cfg['role_lookup'])+")").fetchone() or con.execute("SELECT * FROM read_parquet("+q(cfg['role_lookup'])+") EXCEPT SELECT * FROM roles").fetchone():
                raise ValueError('Cached lookup differs from current lookup')
            assert_unique_keys(con,'roles',['role_k1500_v2'])
            assert_unique_keys(con,'categories',['role_k50'])
            views={row[0] for row in con.execute("SELECT view_name FROM duckdb_views() WHERE internal=false").fetchall()}
            if not {'main_base','salary_raw','observed_base'}.issubset(views):
                raise ValueError('Required cached geography views are missing')
            n_raw=provenance['raw_rows']
            manifest['reused_prefix']={'provenance':str(args.resume_after_modes),'initial_run_dir':provenance.get('initial_run_dir'),'raw_rows':n_raw}
            if args.rebuild_monthlies:
                # Preserve only this run's rejected intermediates, never overwrite published data.
                con.execute("BEGIN")
                try:
                    for name in ['monthly','salary_monthly']:
                        con.execute(f"ALTER TABLE {name} RENAME TO {name}_company_split_unvalidated")
                    con.execute("COMMIT")
                except Exception:
                    con.execute("ROLLBACK")
                    raise
                manifest['replaced_unvalidated_monthlies']={name:tables[name] for name in monthly_names}
            stage('validated completed raw/mode cache; no RAW rescan',2,processed_rows=n_raw)
        else:
            con.execute("CREATE TABLE roles AS SELECT * FROM read_parquet("+q(cfg['role_lookup'])+")")
            assert_unique_keys(con,'roles',['role_k1500_v2'])
            con.execute("CREATE TABLE categories AS SELECT DISTINCT role_k50_v2 AS role_k50,job_category_v2 AS job_category FROM roles")
            assert_unique_keys(con,'categories',['role_k50'])
            stage('validating raw shard schemas (metadata only)',0,input_files=len(files))
            required={'rcid','company','role_k1500_v2','country','metro_area',
                      'post_date','salary','salary_predicted','remote_type'}
            expected_raw_rows=0
            for f in files:
                pf=pq.ParquetFile(f)
                missing=required-set(pf.schema_arrow.names)
                if missing:raise ValueError(f'Missing required columns in {f}: {sorted(missing)}')
                expected_raw_rows+=pf.metadata.num_rows
            manifest['raw_rows_from_footers']=expected_raw_rows
            manifest['all_shard_required_columns_checked']=True
            # A duplicate lookup can never multiply postings; the raw shards are read once.
            stage('materializing narrow normalized postings cache',1,input_files=len(files))
            file_list='['+','.join(q(f) for f in files)+']'
            con.execute(f"""
            CREATE TABLE raw AS
            SELECT p.rcid,p.company,r.role_k50_v2 AS role_k50,p.country,p.metro_area,
              TRY_CAST(p.post_date AS TIMESTAMP) AS post_ts,
              TRY_CAST(p.salary AS DOUBLE) AS posting_salary,
              LOWER(CAST(p.salary_predicted AS VARCHAR)) IN ('false','0','f') AS salary_observed,
              LOWER(TRIM(p.remote_type)) AS remote_type_normalized,
              CASE
                WHEN LOWER(TRIM(p.remote_type)) IN ('fully in office','fully office') THEN 'fully_office'
                WHEN LOWER(TRIM(p.remote_type)) IN ('partially in office','partial in office','partial office') THEN 'partial_office'
                WHEN LOWER(TRIM(p.remote_type))='fully remote' THEN 'fully_remote'
                WHEN LOWER(TRIM(p.remote_type))='remote in territory' THEN 'territory_remote'
                WHEN LOWER(TRIM(p.remote_type))='temporarily remote' THEN 'temporary_remote'
                ELSE NULL END AS remote_clean
            FROM read_parquet({file_list},union_by_name=true) p
            LEFT JOIN roles r ON p.role_k1500_v2=r.role_k1500_v2
            """)
            n_raw=con.execute("SELECT COUNT(*) FROM raw").fetchone()[0]
            if n_raw!=expected_raw_rows:raise ValueError('Raw lookup join changed posting row count')
            stage('all-postings and salary-subset geography modes',2,processed_rows=n_raw)
            geo_modes(con,'raw','main')
            con.execute("CREATE VIEW salary_raw AS SELECT * FROM raw WHERE salary_observed AND posting_salary IS NOT NULL")
            geo_modes(con,'salary_raw','observed')
        stage('aggregating main monthly counts',3,processed_rows=n_raw)
        count_expr=','.join(f"SUM((remote_clean={q(name)})::INT) AS WFH_{name}" for name in ARRANGEMENTS)
        con.execute(f"""
        CREATE TABLE monthly AS
        WITH agg AS (
          SELECT year,month,MIN(company) AS company,rcid,role_k50,country,metro_area,
            {count_expr},AVG(posting_salary) AS posting_salary,
            COUNT(*) AS diagnostic_n_postings,
            COUNT(*) FILTER(WHERE remote_clean IS NULL) AS diagnostic_n_unknown,
            COUNT(*) FILTER(WHERE remote_type_normalized IS NULL) AS diagnostic_n_missing_label
          FROM main_base GROUP BY rcid,role_k50,country,metro_area,year,month
        )
        SELECT *,{TOTAL} AS total_posts FROM agg
        """)
        stage('aggregating observed-salary monthly sidecar',4,processed_rows=n_raw)
        con.execute("""
        CREATE TABLE salary_monthly AS
        SELECT year,month,MIN(company) AS company,rcid,role_k50,country,metro_area,
          AVG(posting_salary) AS posting_salary,COUNT(posting_salary) AS n_salary_obs
        FROM observed_base GROUP BY rcid,role_k50,country,metro_area,year,month
        """)
        stage('monthly key, count and salary validation',5,processed_rows=n_raw)
        assert_unique_keys(con,'monthly',KEYS,allow_null=True)
        assert_unique_keys(con,'salary_monthly',KEYS,allow_null=True)
        stats=con.execute(f"""
        SELECT COUNT(*) AS monthly_cells,SUM(diagnostic_n_postings) AS input_rows,
          SUM(total_posts) AS classified_posts,SUM(diagnostic_n_unknown) AS unknown_posts,
          COUNT(*) FILTER(WHERE total_posts IS DISTINCT FROM {TOTAL}
            OR total_posts<0 OR {REMOTE}<0 OR {REMOTE}>total_posts) AS invalid_cells
        FROM monthly
        """).fetchone()
        if stats[1]!=n_raw or stats[2]+stats[3]!=n_raw or stats[4]!=0:
            raise ValueError('Monthly counts failed conservation/range validation: '+str(stats))
        sal=con.execute("""
        SELECT COUNT(*),SUM(n_salary_obs),
          COUNT(*) FILTER(WHERE NOT isfinite(posting_salary)),
          COUNT(*) FILTER(WHERE posting_salary<=0)
        FROM salary_monthly
        """).fetchone()
        expected_salary_rows=con.execute('SELECT COUNT(*) FROM salary_raw').fetchone()[0]
        if sal[1]!=expected_salary_rows:
            raise ValueError('Observed salary aggregation changed valid advertisement count')
        if sal[2]:
            raise ValueError('Nonfinite observed salary cell means; inspect before using, do not silently filter')
        stage('Figure 1B posting-weighted counts with unique category join',6,processed_rows=n_raw)
        con.execute(f"""
        CREATE VIEW trend_base AS
        SELECT m.*,c.job_category,{REMOTE} AS remote_posts
        FROM monthly m LEFT JOIN categories c USING(role_k50)
        WHERE country='United States' AND year BETWEEN 2020 AND 2024
          AND total_posts>0
        """)
        before=con.execute("SELECT COUNT(*),SUM(total_posts) FROM monthly WHERE country='United States' AND year BETWEEN 2020 AND 2024 AND total_posts>0").fetchone()
        after=con.execute("SELECT COUNT(*),SUM(total_posts) FROM trend_base").fetchone()
        if before!=after:raise ValueError('Category join multiplied or dropped monthly cells')
        con.execute("""
        CREATE TABLE trend AS
        WITH summary AS (
          SELECT year,month,'Overall Average' AS job_category,
            SUM(remote_posts) AS remote_posts,SUM(total_posts) AS total_posts,COUNT(*) AS n_matching_cells
          FROM trend_base GROUP BY year,month
          UNION ALL
          SELECT year,month,job_category,SUM(remote_posts),SUM(total_posts),COUNT(*)
          FROM trend_base WHERE job_category IS NOT NULL GROUP BY year,month,job_category
        )
        SELECT *,remote_posts::DOUBLE/total_posts AS avg_remote_share,
          total_posts AS count_postings,n_matching_cells>=10 AS meets_plot_min_cells,
          MAKE_DATE(year::INTEGER,month::INTEGER,1) AS time_period
        FROM summary ORDER BY year,month,job_category
        """)
        stage('R2.8 numerator, denominator and label diagnostics',7,processed_rows=n_raw)
        con.execute(f"""
        CREATE TABLE r28 AS
        WITH multiplicity AS (
          SELECT role_k50_v2 AS role_k50,COUNT(*) AS old_lookup_rows FROM roles GROUP BY 1
        ), agg AS (
          SELECT m.year,m.month,SUM(m.diagnostic_n_postings) AS all_posts,
            SUM(m.total_posts) AS total_posts,SUM({REMOTE}) AS remote_posts,
            {','.join('SUM(m.'+c+') AS '+c for c in COUNTS)},
            SUM(m.diagnostic_n_unknown) AS unknown_posts,
            SUM(m.diagnostic_n_missing_label) AS missing_label_posts,
            COUNT(*) AS monthly_cells,
            AVG({REMOTE}::DOUBLE/NULLIF(m.total_posts,0)) AS cell_mean_share,
            SUM(({REMOTE}::DOUBLE/NULLIF(m.total_posts,0))*COALESCE(l.old_lookup_rows,1))
              /NULLIF(SUM(CASE WHEN m.total_posts>0 THEN COALESCE(l.old_lookup_rows,1) END),0) AS old_lookup_weighted_cell_mean_share
          FROM monthly m LEFT JOIN multiplicity l USING(role_k50)
          WHERE m.country='United States' AND m.year BETWEEN 2020 AND 2024
          GROUP BY m.year,m.month
        )
        SELECT *,remote_posts::DOUBLE/NULLIF(total_posts,0) AS posting_weighted_share
        FROM agg ORDER BY year,month
        """)
        con.execute("""
        CREATE TABLE label_counts AS
        SELECT year,month,remote_type_normalized AS source_label,
          remote_clean AS recognized_class,COUNT(*) AS postings
        FROM main_base
        WHERE country='United States' AND year BETWEEN 2020 AND 2024
        GROUP BY ALL ORDER BY year,month,source_label
        """)
        # The known vs unknown split is diagnostic only, never a sample threshold.
        if con.execute("SELECT SUM(postings) FROM label_counts").fetchone()[0] != con.execute("SELECT SUM(all_posts) FROM r28").fetchone()[0]:
            raise ValueError('Label diagnostic counts do not reconcile')
        summary={'raw_rows':n_raw,'monthly_cells':stats[0],'classified_posts':stats[2],
                 'unknown_posts':stats[3],'salary_cells':sal[0],'observed_salary_rows':sal[1],
                 'nonpositive_salary_cells_retained':sal[3],
                 'figure_rows':con.execute('SELECT COUNT(*) FROM trend').fetchone()[0],
                 'US_2020_2024_counts':dict(zip(['all_posts','total_posts','remote_posts','unknown_posts'],
                    con.execute('SELECT SUM(all_posts),SUM(total_posts),SUM(remote_posts),SUM(unknown_posts) FROM r28').fetchone())),
                 'key_validation':'passed','category_join_conservation':'passed'}
        manifest['summary']=summary
        manifest['finished_at']=datetime.now(timezone.utc).isoformat()
        manifest['elapsed_seconds']=time.monotonic()-begin
        stage('writing validated outputs (no overwrite)',8,processed_rows=n_raw)
        tables={'monthly':'monthly','salary':'salary_monthly','trend':'trend','r28':'r28','labels':'label_counts'}
        for key,table in tables.items():
            partial=Path(str(outputs[key])+'.partial')
            fmt="FORMAT PARQUET, COMPRESSION 'snappy'" if key in ['monthly','salary'] else "FORMAT CSV, HEADER"
            con.execute(f"COPY {table} TO {q(partial)} ({fmt})")
        Path(str(outputs['manifest'])+'.partial').write_text(json.dumps(manifest,indent=2))
        for path in outputs.values():
            partial=Path(str(path)+'.partial')
            os.link(partial,path)  # Atomic, fails if a target appeared meanwhile.
            partial.unlink()      # Only our newly created temporary output.
        con.execute("CHECKPOINT")
        stage('Step 1A monthly products complete',9,processed_rows=n_raw)
        print(json.dumps(summary,indent=2),flush=True)
    finally:
        con.close()


if __name__=='__main__':
    main()
