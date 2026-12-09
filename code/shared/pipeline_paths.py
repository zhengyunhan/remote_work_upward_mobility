"""Paths for the 2610 rebuild; overrides are intended for isolated fixture checks."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))


import json
import glob
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
import os
RAW_ROOT = Path(os.environ.get('REVELIO_DATA_ROOT', PROJECT_ROOT / 'inputs/revelio'))
REBUILD_DIR = PROJECT_ROOT / 'work/derived'

DEFAULT_CONFIG = {
    'postings_raw_glob': str(RAW_ROOT / 'postings_cosmos/parquet/*.parquet'),
    'positions_glob': str(RAW_ROOT / 'individual_positions/parquet/*.parquet'),
    'user_glob': str(RAW_ROOT / 'individual_user/parquet/*.parquet'),
    'company_mapping_glob': str(RAW_ROOT / 'company_mapping/parquet/*.parquet'),
    'role_lookup': str(RAW_ROOT / 'lookups/individual_role_lookup_v2.parquet'),
    'postings_monthly': str(REBUILD_DIR / 'postings_monthly.parquet'),
    'postings_salary_monthly': str(REBUILD_DIR / 'postings_salary_monthly.parquet'),
    'postings_trend': str(PROJECT_ROOT / 'outputs/descriptives/postings_remote_trend_US_2020_2024.csv'),
    'postings_diagnostics_dir': str(PROJECT_ROOT / 'outputs/descriptives/postings_checks'),
    'postings_cache_db': str(PROJECT_ROOT / 'work/cache/postings_step1a.duckdb'),
    'model_output': str(REBUILD_DIR / 'model_remote_entry_window3_US.parquet'),
    'merge_work_db': str(PROJECT_ROOT / 'work/cache/merge_step2.duckdb'),
    'ddd_transitions': str(REBUILD_DIR / 'transitions_US_2015_2024.parquet'),
    'ddd_baseline_jobs': str(REBUILD_DIR / 'job_entries_US_2015_2019.parquet'),
    'entry_coverage': str(PROJECT_ROOT / 'outputs/descriptives/job_entry_coverage_US_2020_2024.csv'),
    'merge_report': str(PROJECT_ROOT / 'outputs/descriptives/merge_step2_manifest.json'),
    'prestige_parent': str(REBUILD_DIR / 'company_prestige.parquet'),
    'company_flows': str(REBUILD_DIR / 'company_flows.parquet'),
    'company_cache_db': str(PROJECT_ROOT / 'work/cache/company_inputs_step1b.duckdb'),
    'company_cache_manifest': str(PROJECT_ROOT / 'work/cache/company_inputs_step1b_manifest.json'),
    'company_review_dir': str(PROJECT_ROOT / 'outputs/pagerank_sensitivity'),
    'pagerank_work_db': str(PROJECT_ROOT / 'work/cache/company_pagerank_step1b.duckdb'),
    'size_work_db': str(PROJECT_ROOT / 'work/cache/company_size_step1b.duckdb'),
    'company_memory_limit': '128GB',
    'size_parent': str(REBUILD_DIR / 'company_size_parent_by_year.parquet'),
    'size_entity': str(REBUILD_DIR / 'company_size_entity_by_year.parquet'),
    'temp_dir': str(PROJECT_ROOT / 'work/cache'),
    'threads': 6,
    'postings_memory_limit': '8GB',
    'memory_limit': '64GB',
    'max_temp_size': '400GB',
}


def load_config(path=None):
    config = DEFAULT_CONFIG.copy()
    if path is not None:
        overrides = json.loads(Path(path).read_text())
        unknown = set(overrides) - set(config)
        if unknown:
            raise ValueError(f'Unknown configuration keys: {sorted(unknown)}')
        config.update(overrides)
    if not isinstance(config['threads'], int) or config['threads'] < 1:
        raise ValueError('threads must be a positive integer')
    return config


def prepare_output(path):
    """Fail before processing if a data product would be overwritten."""
    target = Path(path)
    if target.exists():
        raise FileExistsError(f'Refusing to overwrite existing data: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def require_inputs(config, keys):
    """Check names only; never scan data to discover missing prerequisites."""
    missing = [key + ': ' + config[key] for key in keys
               if next(glob.iglob(config[key]), None) is None]
    if missing:
        raise FileNotFoundError('Missing rebuild inputs:\n' + '\n'.join(missing))


def assert_unique_keys(con, relation, keys, allow_null=False):
    """Fail on ambiguous keys; Step 0 calls this only on small bounded relations."""
    ident = lambda value: '"' + value.replace('"', '""') + '"'
    table = ident(relation)
    columns = ', '.join(ident(key) for key in keys)
    if not allow_null:
        condition = ' OR '.join(ident(key) + ' IS NULL' for key in keys)
        if con.execute(f'SELECT 1 FROM {table} WHERE {condition} LIMIT 1').fetchone():
            raise ValueError(f'{relation}: NULL in required key {keys}')
    if con.execute(f'SELECT 1 FROM {table} GROUP BY {columns} HAVING COUNT(*) > 1 LIMIT 1').fetchone():
        raise ValueError(f'{relation}: duplicate key {keys}')
