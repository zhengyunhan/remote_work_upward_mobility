"""Shared immutable narrow inputs for Step 1B; no model/sample redefinition."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

from datetime import datetime, timezone
import glob
import hashlib
import json
import os
from pathlib import Path
import duckdb
import pyarrow.parquet as pq
from pipeline_paths import prepare_output, require_inputs

LEGACY_BLOCK_IDS = [8227999, 17008686, 12464093, 93710423, 9187574, 15768159, 97615943]
LEGACY_BLOCK_NAMES = ['independent', 'self employed', 'self-employed', 'selfemployed',
    'freelance (self employed)', '__', 'profesional independiente',
    'indépendant | freelance', 'autónomo']


def q(value):
    return "'" + str(value).replace("'", "''") + "'"


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False))
    temp.replace(path)


class Stage:
    def __init__(self, path=None):
        self.path = Path(path) if path else None

    def __call__(self, name, **known):
        value = {'stage': name, 'stage_updated_at': datetime.now(timezone.utc).isoformat(), **known}
        print(json.dumps(value, ensure_ascii=False), flush=True)
        if self.path:
            write_json(self.path, value)


def configure(con, cfg):
    Path(cfg['temp_dir']).mkdir(parents=True, exist_ok=True)
    con.execute(f"SET threads={int(cfg['threads'])}")
    con.execute(f"SET memory_limit={q(cfg['company_memory_limit'])}")
    con.execute(f"SET temp_directory={q(cfg['temp_dir'])}")
    con.execute(f"SET max_temp_directory_size={q(cfg['max_temp_size'])}")
    con.execute('SET preserve_insertion_order=false')


def source_snapshot(cfg):
    require_inputs(cfg, ['positions_glob', 'company_mapping_glob'])
    return {key: [{'path': f, 'bytes': Path(f).stat().st_size,
                   'mtime_ns': Path(f).stat().st_mtime_ns}
                  for f in sorted(glob.glob(cfg[key]))]
            for key in ['positions_glob', 'company_mapping_glob']}


def prepare_cache(cfg, stage):
    cache = prepare_output(cfg['company_cache_db'])
    meta_path = prepare_output(cfg['company_cache_manifest'])
    sources = source_snapshot(cfg)
    required = {'positions_glob': {'user_id', 'position_id', 'country', 'startdate',
                                  'enddate', 'rcid', 'ultimate_parent_rcid'},
                'company_mapping_glob': {'rcid', 'company', 'ultimate_parent_rcid',
                                         'ultimate_parent_company_name'}}
    source_rows = {}
    for key, files in sources.items():
        n = 0
        for i, item in enumerate(files):
            pf = pq.ParquetFile(item['path'])
            missing = required[key] - set(pf.schema_arrow.names)
            if missing:
                raise ValueError(f"Required columns missing in {item['path']}: {sorted(missing)}")
            n += pf.metadata.num_rows
            if i % 100 == 0 or i == len(files) - 1:
                stage('validating company input schemas (footers only)', input=key,
                      completed_files=i + 1, total_files=len(files))
        source_rows[key] = n
    con = duckdb.connect(str(cache))
    try:
        configure(con, cfg)
        stage('materializing shared narrow positions cache; no network construction')
        con.execute(f"""
        CREATE TABLE positions AS
        WITH base AS (
          SELECT TRY_CAST(user_id AS BIGINT) AS user_id,
            TRY_CAST(position_id AS BIGINT) AS position_id,
            NULLIF(TRIM(CAST(country AS VARCHAR)), '') AS country,
            TRY_CAST(startdate AS DATE) AS start_dt,
            TRY_CAST(enddate AS DATE) AS end_dt,
            TRY_CAST(rcid AS BIGINT) AS rcid,
            TRY_CAST(ultimate_parent_rcid AS BIGINT) AS uprcid
          FROM read_parquet({q(cfg['positions_glob'])}, union_by_name=true)
          WHERE startdate IS NOT NULL
        ) SELECT *,CAST(EXTRACT(YEAR FROM start_dt) AS INTEGER) AS start_year,
          CAST(EXTRACT(YEAR FROM end_dt) AS INTEGER) AS end_year FROM base
        """)
        # Keep NULL user IDs/invalid parsed dates here: the SI employer rule does not
        # filter them. Network/size consumers retain their own original filters.
        stage('materializing shared narrow company-name mapping')
        con.execute(f"""
        CREATE TABLE mapping AS SELECT TRY_CAST(rcid AS BIGINT) AS rcid,
          CAST(company AS VARCHAR) AS company,
          TRY_CAST(ultimate_parent_rcid AS BIGINT) AS uprcid,
          CAST(ultimate_parent_company_name AS VARCHAR) AS upname
        FROM read_parquet({q(cfg['company_mapping_glob'])}, union_by_name=true)
        """)
        names = ','.join(q(x) for x in LEGACY_BLOCK_NAMES)
        ids = ','.join(str(x) for x in LEGACY_BLOCK_IDS)
        con.execute(f"""CREATE TABLE legacy_blocks AS
          SELECT DISTINCT uprcid AS company_id FROM mapping
          WHERE uprcid IS NOT NULL AND LOWER(TRIM(upname)) IN ({names})
          UNION SELECT unnest([{ids}])::BIGINT AS company_id""")
        retained, invalid_dates, null_users = con.execute(
            'SELECT COUNT(*),COUNT(*) FILTER(WHERE start_dt IS NULL),'
            'COUNT(*) FILTER(WHERE user_id IS NULL) FROM positions').fetchone()
        mapping_rows = con.execute('SELECT COUNT(*) FROM mapping').fetchone()[0]
        if mapping_rows != source_rows['company_mapping_glob']:
            raise ValueError('Mapping cache changed input row count')
        con.execute('CHECKPOINT')
    finally:
        con.close()
    st = cache.stat()
    meta = {'completed': True, 'cache': str(cache), 'cache_bytes': st.st_size,
            'cache_mtime_ns': st.st_mtime_ns, 'sources': sources,
            'source_rows': source_rows, 'positions_with_raw_start_present': retained,
            'raw_null_start_rows': source_rows['positions_glob'] - retained,
            'invalid_parsed_start_rows_retained': invalid_dates,
            'null_user_rows_retained_for_SI': null_users,
            'legacy_block_ids': LEGACY_BLOCK_IDS, 'legacy_block_names': LEGACY_BLOCK_NAMES,
            'finished_at': datetime.now(timezone.utc).isoformat()}
    write_json(meta_path, meta)
    stage('shared company inputs ready; PageRank not run', processed_rows=retained)
    return meta


def attach_cache(con, cfg):
    meta = json.loads(Path(cfg['company_cache_manifest']).read_text())
    cache = Path(cfg['company_cache_db'])
    st = cache.stat()
    if (not meta.get('completed') or meta['cache'] != str(cache)
        or meta['cache_bytes'] != st.st_size or meta['cache_mtime_ns'] != st.st_mtime_ns
        or meta['sources'] != source_snapshot(cfg)):
        raise ValueError('Company cache/source fingerprint mismatch')
    con.execute(f"ATTACH {q(cache)} AS company_input (READ_ONLY)")
    for name in ['positions', 'mapping', 'legacy_blocks']:
        con.execute(f'CREATE TEMP VIEW {name} AS SELECT * FROM company_input.{name}')
    return meta


def publish(con, products, manifest_path, manifest):
    for path in [*products, manifest_path]:
        prepare_output(path)
        if Path(str(path) + '.partial').exists():
            raise FileExistsError('Inspect unfinished output: ' + str(path) + '.partial')
    for path, (relation, fmt) in products.items():
        con.execute(f'COPY ({relation}) TO {q(str(path) + ".partial")} ({fmt})')
    write_json(str(manifest_path) + '.partial', manifest)
    for path in [*products, manifest_path]:
        partial = Path(str(path) + '.partial')
        os.link(partial, path)
        partial.unlink()  # Only this run's newly created partial, never prior results.
