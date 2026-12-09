#!/usr/bin/env python3
"""Original global annual distinct-user headcount, streamed by year from Step 1B cache."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse
import datetime
from pathlib import Path
import sys
import duckdb

# Keep the existing auxiliary producer entry point while sharing the central cache.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline_paths import load_config, prepare_output, assert_unique_keys
from company_pipeline import (Stage, configure, attach_cache, publish, LEGACY_BLOCK_IDS)


def add_year(con, table, level, year):
    company = 'COALESCE(uprcid,rcid)' if level == 'parent' else 'rcid'
    overrides = ','.join(str(x) for x in LEGACY_BLOCK_IDS)
    con.execute(f"""INSERT INTO {table}
      WITH counts AS (
        SELECT {company} AS company_id,COUNT(DISTINCT user_id) AS n
        FROM positions WHERE user_id IS NOT NULL AND {company} IS NOT NULL
          AND start_year<={int(year)} AND COALESCE(end_year,as_of_year)>={int(year)}
        GROUP BY 1
      ), overridden AS (
        SELECT company_id,{int(year)}::BIGINT AS year,
          CASE WHEN company_id IN ({overrides}) THEN 1 ELSE n END::BIGINT AS headcount
        FROM counts
      ) SELECT company_id,year,headcount,CASE
        WHEN headcount<11 THEN '1-10' WHEN headcount<51 THEN '11-50'
        WHEN headcount<201 THEN '51-200' WHEN headcount<501 THEN '201-500'
        WHEN headcount<1001 THEN '501-1,000' WHEN headcount<5001 THEN '1,001-5,000'
        WHEN headcount<10001 THEN '5,001-10,000' ELSE '10,001+' END AS size_bucket
      FROM overridden""")


def build_sizes(con, today_year, stage):
    # Shadow only the attached read-only view, adding the fixed run's today_year.
    con.execute(f'CREATE OR REPLACE TEMP VIEW positions AS '
                f'SELECT *,{int(today_year)}::INTEGER AS as_of_year FROM company_input.positions')
    bounds = con.execute('SELECT MIN(start_year),MAX(COALESCE(end_year,as_of_year)) FROM positions '
        'WHERE user_id IS NOT NULL AND COALESCE(uprcid,rcid) IS NOT NULL '
        'AND start_year<=COALESCE(end_year,as_of_year)').fetchone()
    for level in ['parent', 'entity']:
        con.execute(f'CREATE TABLE size_{level}(company_id BIGINT,year BIGINT,headcount BIGINT,size_bucket VARCHAR)')
    if bounds[0] is not None:
        years = range(bounds[0], bounds[1]+1)
        for i, year in enumerate(years):
            stage('annual distinct-user company size', current_year=year,
                  completed_years=i, total_years=len(years), today_year=today_year)
            for level in ['parent', 'entity']:
                add_year(con, 'size_'+level, level, year)
    summary = {'today_year': today_year, 'year_min': bounds[0], 'year_max': bounds[1],
               'scope': 'global all available history; inclusive start/end calendar years',
               'override_ids': LEGACY_BLOCK_IDS}
    for level in ['parent', 'entity']:
        table = 'size_'+level
        assert_unique_keys(con, table, ['company_id', 'year'])
        n, invalid = con.execute(f'SELECT COUNT(*),COUNT(*) FILTER(WHERE headcount<1 OR size_bucket IS NULL) FROM {table}').fetchone()
        if invalid:
            raise ValueError('Company size invariant failed')
        summary[level+'_company_year_rows'] = n
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--stage-file')
    parser.add_argument('--today-year', type=int, default=2026,
                        help='Record/freeze the original current-year rule for open spells')
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    for key in ['size_parent', 'size_entity']:
        prepare_output(cfg[key])
    work = prepare_output(cfg['size_work_db'])
    con = duckdb.connect(str(work))
    stage = Stage(args.stage_file)
    try:
        configure(con, cfg)
        meta = attach_cache(con, cfg)
        summary = build_sizes(con, args.today_year, stage)
        summary.update(input_cache=cfg['company_cache_db'], source_rows=meta['source_rows'], config=cfg)
        products = {Path(cfg['size_'+level]): ('SELECT * FROM size_'+level+' ORDER BY year,company_id',
                    "FORMAT PARQUET,COMPRESSION 'snappy'") for level in ['parent', 'entity']}
        stage('publishing validated parent/entity size; no pandas expansion')
        publish(con, products, Path(cfg['company_review_dir'])/'company_size_build_manifest.json', summary)
        con.execute('CHECKPOINT')
        stage('Step 1B size products complete', **summary)
        return summary
    finally:
        con.close()


if __name__ == '__main__':
    main()
