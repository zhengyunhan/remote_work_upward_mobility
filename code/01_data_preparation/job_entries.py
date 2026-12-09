#!/usr/bin/env python3
"""Build approved Step 2 inputs with one cached career history and isolated DDD exports."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse
import glob
import hashlib
import json
import os
from pathlib import Path
import re
import time
import duckdb
import pyarrow.parquet as pq
from pipeline_paths import load_config, prepare_output, require_inputs, assert_unique_keys
from company_pipeline import Stage, q, write_json, publish

ENTRY_KEY = ['user_id','startdate','enddate','position_id']
CORE_WHERE = """has_sufficient_posts=1 AND remote_share_single IS NOT NULL
 AND country='United States' AND startdate>=DATE '2020-01-01' AND startdate<DATE '2025-01-01'"""
COHORT = "country='United States' AND startdate>=DATE '2020-01-01' AND startdate<DATE '2025-01-01'"
HISTORY_NAMES = ['positions','role_lookup','positions_enriched','entries','entries_with_prev','entries_outcomes']
CAREER_ORDER = 'startdate, enddate, position_id NULLS LAST'
# Only these relations are invariant to the approved predecessor-order repair.
# In particular, never reuse outcomes, prior treatment, company subsets, or sizes.
REUSE_HISTORY = {'positions','role_lookup','raw_region_counts','normalized_region_counts',
                 'entries','ddd_baseline_jobs'}
REUSE_MODEL = {'postings_monthly','posting_nearest','core_users','user_profile_latest',
               'core_entry_count','prestige_parent_raw','prestige_parent',
               'matched_region_counts','entry_coverage'}


def select_sql(sql):
    return re.sub(r'^\s*CREATE OR REPLACE (?:TEMP )?(?:VIEW|TABLE)\s+\w+\s+AS\s*',
                  '',sql, count=1, flags=re.I).strip().rstrip(';')


def small_rows(con, sql):
    """Drain bounded diagnostic queries using the DuckDB DB-API consistently."""
    result = con.execute(sql)
    names = [column[0] for column in result.description]
    return [dict(zip(names, row)) for row in result.fetchall()]


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def sources(cfg, keys, stage):
    """Only footer/schema and file-stat provenance; row processing happens in DuckDB."""
    contracts = {
      'positions_glob': {'user_id','position_id','country','state','metro_area','startdate','enddate',
        'role_k1500_v2','onet_code','remote_suitability','weight','start_salary','end_salary',
        'seniority','salary','position_number','rcid','ultimate_parent_rcid','total_compensation',
        'additional_compensation'},
      'role_lookup': {'role_k1500_v2','role_k1000_v2','role_k500_v2','role_k300_v2',
        'role_k150_v2','role_k50_v2','job_category_v2'},
      'user_glob': {'user_id','fullname','f_prob','m_prob','white_prob','black_prob','api_prob',
        'hispanic_prob','native_prob','multiple_prob','prestige','highest_degree','sex_predicted',
        'ethnicity_predicted','profile_linkedin_url','user_location','user_country','updated_dt','numconnections'},
      'company_mapping_glob': {'rcid','company','ultimate_parent_rcid','ultimate_parent_company_name',
        'year_founded','naics_code'},
      'postings_monthly': {'rcid','role_k50','country','metro_area','year','month','WFH_fully_office',
        'WFH_partial_office','WFH_fully_remote','WFH_territory_remote','WFH_temporary_remote','posting_salary'},
      'prestige_parent': {'company_id','pagerank'},
      'size_parent': {'company_id','year','headcount','size_bucket'},
      'size_entity': {'company_id','year','headcount','size_bucket'}}
    require_inputs(cfg, keys)
    result = {}
    for key in keys:
        files = sorted(glob.glob(cfg[key]));metadata = []
        for i,name in enumerate(files):
            path = Path(name);pf = pq.ParquetFile(path)
            missing = contracts[key]-set(pf.schema_arrow.names)
            if missing:raise ValueError(f'{name}: missing required fields {sorted(missing)}')
            stat = path.stat()
            metadata.append({'path':name,'bytes':stat.st_size,'mtime_ns':stat.st_mtime_ns,
                             'rows':pf.metadata.num_rows})
            if i%100==0 or i==len(files)-1:
                stage('input footer and schema validation',input=key,completed_files=i+1,total_files=len(files))
        result[key] = metadata
    return result


class Cache:
    def __init__(self, con, state, path, stage, reuse=None):
        self.con,self.state,self.path,self.stage = con,state,path,stage
        self.reuse = reuse
        self.reuse_model_validated = False
        state.setdefault('tables',{})

    def save(self):
        write_json(self.path,self.state)

    def exists(self,name,sql):
        stored = self.state['tables'].get(name)
        exists = bool(self.con.execute('''SELECT COUNT(*) FROM (
          SELECT database_name,schema_name,table_name AS name FROM duckdb_tables()
          UNION ALL SELECT database_name,schema_name,view_name FROM duckdb_views())
          WHERE database_name=current_database() AND schema_name='main' AND name=?''',[name]).fetchone()[0])
        if stored:
            if not exists or stored['sql_sha256'] != digest(sql):
                raise ValueError(f'Cached table {name} changed or missing; inspect before reusing')
            return True
        if exists:raise ValueError(f'Unrecorded table {name}; inspect interrupted stage before recovery')
        allowed = REUSE_HISTORY | (REUSE_MODEL if self.reuse_model_validated else set())
        if self.reuse and name in allowed:
            source = self.reuse['state']['tables'].get(name)
            if not source or source['sql_sha256'] != digest(sql):
                raise ValueError(f'Reuse SQL contract mismatch: {name}')
            self.view(name,'SELECT * FROM reuse_source.main."'+name+'"')
            self.state['tables'][name] = {'sql_sha256':digest(sql),'rows':source['rows'],
              'borrowed_from':self.reuse['path'],'elapsed_seconds':0}
            self.save();return True
        return False

    def table(self,name,sql):
        if self.exists(name,sql):
            self.stage('reusing verified cached table',relation=name,rows=self.state['tables'][name]['rows'])
            return self.state['tables'][name]['rows']
        self.stage('materializing '+name)
        start = time.monotonic()
        self.con.execute('CREATE TABLE "'+name+'" AS '+sql)
        n = self.con.execute('SELECT COUNT(*) FROM "'+name+'"').fetchone()[0]
        self.state['tables'][name] = {'sql_sha256':digest(sql),'rows':n,
                                    'elapsed_seconds':time.monotonic()-start}
        self.save()
        self.stage('materialized '+name,relation=name,rows=n,completed_relations=len(self.state['tables']))
        return n

    def view(self,name,sql):
        self.con.execute('CREATE OR REPLACE VIEW "'+name+'" AS '+sql)

    def check_count(self,name,expected):
        actual = self.con.execute('SELECT COUNT(*) FROM "'+name+'"').fetchone()[0]
        if actual != expected:raise ValueError(f'JOIN/window changed row count: {name}: {expected} -> {actual}')


def duplicate_key(con, relation):
    return bool(con.execute('SELECT 1 FROM '+relation+' GROUP BY '+','.join(ENTRY_KEY)+
                           ' HAVING COUNT(*)>1 LIMIT 1').fetchone())


def history(cache, sql, cfg, inputs, reuse_baseline=None):
    con,stage,state = cache.con,cache.stage,cache.state
    cache.table('role_lookup',sql['role_lookup'])
    assert_unique_keys(con,'role_lookup',['role_k1500'])
    positions_sql = sql['positions']
    raw_region_sql = f'''SELECT state,metro_area,EXTRACT(YEAR FROM startdate)::BIGINT AS entry_year,
          COUNT(*) AS raw_job_entries FROM positions_raw_stage WHERE {COHORT} GROUP BY 1,2,3'''
    if not cache.exists('positions',positions_sql):
        # If the four-field key is unique, the established full-row DISTINCT is
        # algebraically redundant. Otherwise execute that exact DISTINCT first.
        raw_sql = positions_sql.replace('SELECT DISTINCT','SELECT',1)
        n = cache.table('positions_raw_stage',raw_sql)
        expected = sum(x['rows'] for x in inputs['positions_glob'])
        if n != expected:raise ValueError('Raw projection unexpectedly changed source rows')
        cache.table('raw_region_counts',raw_region_sql)
        stage('checking normalized four-field job-entry key before DISTINCT shortcut')
        if duplicate_key(con,'positions_raw_stage'):
            cache.table('positions','SELECT DISTINCT * FROM positions_raw_stage')
            if duplicate_key(con,'positions'):
                raise ValueError('Conflicting four-field job-entry keys remain after original full-row DISTINCT')
            # Record the original normalization contract rather than the intermediate source name.
            state['tables']['positions']['sql_sha256'] = digest(positions_sql)
            con.execute('DROP TABLE positions_raw_stage')
            state['normalization'] = 'original full-row DISTINCT executed'
        else:
            con.execute('ALTER TABLE positions_raw_stage RENAME TO positions')
            state['tables']['positions'] = dict(state['tables']['positions_raw_stage'],sql_sha256=digest(positions_sql))
            state['normalization'] = 'full-row DISTINCT proven redundant by unique four-field keys'
        state['tables'].pop('positions_raw_stage');state['raw_position_rows'] = n;cache.save()
    if cache.reuse and 'raw_position_rows' not in state:
        for key in ['raw_position_rows','normalization']:
            state[key] = cache.reuse['state'][key]
    cache.table('raw_region_counts',raw_region_sql)
    cache.view('positions_enriched',sql['positions_enriched'])
    cache.table('normalized_region_counts',f'''SELECT state,metro_area,EXTRACT(YEAR FROM startdate)::BIGINT AS entry_year,
      COUNT(*) AS normalized_job_entries FROM positions WHERE {COHORT} GROUP BY 1,2,3''')
    entries_n = cache.table('entries',sql['entries'])
    nulls = con.execute('SELECT COUNT(*) FILTER(WHERE user_id IS NULL),'
                        'COUNT(*) FILTER(WHERE position_id IS NULL),COUNT(*) FILTER(WHERE enddate IS NULL) FROM entries').fetchone()
    if nulls[0]:raise ValueError('Eligible career rows contain NULL user_id; cannot identify their histories')
    cache.view('entries_with_prev',sql['entries_with_prev'])
    cache.table('entries_outcomes',sql['entries_outcomes']);cache.check_count('entries_outcomes',entries_n)
    cache.table('ddd_baseline_jobs',"""SELECT user_id,position_id,startdate,enddate,country,state,metro_area,
      EXTRACT(YEAR FROM startdate)::BIGINT AS entry_year,role_k1500,role_k150,role_k50,onet_code,rcid,ultimate_parent_rcid
      FROM positions_enriched WHERE country='United States' AND startdate>=DATE '2015-01-01'
        AND startdate<DATE '2020-01-01'""")
    cache.table('ddd_transitions',"""SELECT user_id,position_id,startdate,enddate,
      EXTRACT(YEAR FROM startdate)::BIGINT AS entry_year,country,state,metro_area,role_k150,role_k50,onet_code,
      rcid,ultimate_parent_rcid,entry_wage,seniority,prev_position_id,prev_startdate,prev_enddate,prev_country,prev_metro_area,
      prev_role_k150,prev_role_k50,prev_onet_code,prev_rcid,prev_ultimate_parent_rcid,prev_wage,prev_seniority,
      log_wage_growth,promotion_at_entry FROM entries_outcomes
      WHERE country='United States' AND prev_country='United States'
        AND startdate>=DATE '2015-01-01' AND startdate<DATE '2025-01-01'""")
    state['history_counts'] = {
      'raw_positions':state['raw_position_rows'],'normalized_positions':state['tables']['positions']['rows'],
      'start_and_role_valid_history':entries_n,'eligible_history_null_user_id':nulls[0],
      'eligible_history_null_position_id':nulls[1],'eligible_history_null_enddate':nulls[2],
      'DDD_transitions':state['tables']['ddd_transitions']['rows'],
      'DDD_baseline_job_entries':state['tables']['ddd_baseline_jobs']['rows']}
    state['ddd_by_year'] = small_rows(con, '''SELECT entry_year,COUNT(*) AS transitions,
      COUNT(log_wage_growth) AS wage_valid,COUNT(promotion_at_entry) AS promotion_valid,
      COUNT(*) FILTER(WHERE prev_role_k150 IS NULL) AS prev_k150_missing,
      COUNT(*) FILTER(WHERE role_k150 IS NULL) AS curr_k150_missing
      FROM ddd_transitions GROUP BY 1 ORDER BY 1''')
    stage('publishing independent DDD history and pre-pandemic job-entry input; no postings/profile loaded')
    products = {Path(cfg['ddd_transitions']):('SELECT * FROM ddd_transitions',"FORMAT PARQUET,COMPRESSION 'snappy'")}
    if reuse_baseline:
        if not cache.reuse:raise ValueError('--reuse-baseline requires verified --reuse-cache')
        source = Path(reuse_baseline)
        if pq.ParquetFile(source).metadata.num_rows != state['history_counts']['DDD_baseline_job_entries']:
            raise ValueError('Reused baseline footer mismatch')
        state['baseline_output_reused'] = {'path':str(source),'bytes':source.stat().st_size,
                                         'mtime_ns':source.stat().st_mtime_ns}
    else:
        products[Path(cfg['ddd_baseline_jobs'])] = ('SELECT * FROM ddd_baseline_jobs',"FORMAT PARQUET,COMPRESSION 'snappy'")
    publish(con,products,
            str(cfg['merge_work_db'])+'.history_outputs.json',{'counts':state['history_counts'],'DDD_by_year':state['ddd_by_year']})
    if reuse_baseline:os.link(reuse_baseline,cfg['ddd_baseline_jobs'])
    state['history_complete'] = True;cache.save();con.execute('CHECKPOINT')


def model(cache, sql, cfg):
    con,stage,state = cache.con,cache.stage,cache.state
    cache.view('postings_raw',sql['postings_raw'])
    cache.table('postings_monthly',sql['postings_monthly'])
    stage('checking monthly matching keys')
    assert_unique_keys(con,'postings_monthly',['rcid','role_k50','country','metro_area','ym'],allow_null=True)
    cache.view('entries_with_window',sql['entries_with_window'])
    cache.view('posting_candidates',sql['posting_candidates'])
    cache.table('posting_nearest',sql['posting_nearest'])
    assert_unique_keys(con,'posting_nearest',ENTRY_KEY,allow_null=True)
    cache.view('entries_treatment',sql['entries_treatment'])
    # Both LEFT JOINs use the already-unique nearest-posting key. The predecessor
    # key was assigned on full career history, so the logical view preserves N
    # without sorting/materializing a second billion-row wide window result.
    cache.view('entries_treatment_with_prevflags',sql['entries_treatment_with_prevflags'])
    state['treatment_join_cardinality'] = {'rows':state['history_counts']['start_and_role_valid_history'],
      'proof':'two LEFT JOINs to four-field-unique posting_nearest; same stored career predecessor key'}
    # Only a semijoin of profile source users: all versions for each required user
    # remain eligible for the established latest-updated row selection.
    cache.table('core_users','SELECT DISTINCT user_id FROM entries_treatment_with_prevflags WHERE '+CORE_WHERE)
    cache.view('user_profile_raw',sql['user_profile_raw']);cache.view('user_profile',sql['user_profile'])
    cache.table('user_profile_latest',sql['user_profile_latest'])
    assert_unique_keys(con,'user_profile_latest',['user_id'])
    cache.view('modeling_table_full',sql['modeling_table_full'])
    core_n = cache.table('modeling_table_core',sql['modeling_table_core'])
    cache.table('core_entry_count','SELECT COUNT(*) AS n FROM entries_treatment_with_prevflags WHERE '+CORE_WHERE)
    if core_n != con.execute('SELECT n FROM core_entry_count').fetchone()[0]:
        raise ValueError('Profile JOIN changed core rows')
    cache.table('needed_entity_ids',"""SELECT CAST(rcid AS BIGINT) AS rcid FROM modeling_table_core WHERE rcid IS NOT NULL
      UNION SELECT CAST(prev_rcid AS BIGINT) FROM modeling_table_core WHERE prev_rcid IS NOT NULL""")
    cache.table('company_mapping',sql['company_mapping'])
    assert_unique_keys(con,'company_mapping',['rcid'])
    cache.table('modeling_table_core_with_company',sql['modeling_table_core_with_company'])
    cache.check_count('modeling_table_core_with_company',core_n)
    cache.table('prestige_parent_raw',sql['prestige_parent_raw'])
    assert_unique_keys(con,'prestige_parent_raw',['company_id'])
    # The global population of the prestige file must remain intact before SAMP z-scoring.
    cache.table('prestige_parent',sql['prestige_parent'])
    cache.table('needed_parent_sizes',"""SELECT resolved_ultimate_parent_rcid AS company_id,CAST(entry_year AS BIGINT) AS year
      FROM modeling_table_core_with_company WHERE resolved_ultimate_parent_rcid IS NOT NULL
      UNION SELECT prev_resolved_ultimate_parent_rcid,CAST(prev_year AS BIGINT)
      FROM modeling_table_core_with_company WHERE prev_resolved_ultimate_parent_rcid IS NOT NULL AND prev_year IS NOT NULL""")
    cache.table('needed_entity_sizes',"""SELECT CAST(rcid AS BIGINT) AS company_id,CAST(entry_year AS BIGINT) AS year
      FROM modeling_table_core_with_company WHERE rcid IS NOT NULL
      UNION SELECT CAST(prev_rcid AS BIGINT),CAST(prev_year AS BIGINT)
      FROM modeling_table_core_with_company WHERE prev_rcid IS NOT NULL AND prev_year IS NOT NULL""")
    for level in ['parent','entity']:
        cache.table('size_'+level,sql['size_'+level]);assert_unique_keys(con,'size_'+level,['company_id','year'])
    final_sql = 'SELECT ROW_NUMBER() OVER(ORDER BY user_id,startdate,enddate,position_id) AS row_id, m.* FROM ('+sql['modeling_table_final']+') m'
    cache.table('modeling_table_final',final_sql);cache.check_count('modeling_table_final',core_n)
    assert_unique_keys(con,'modeling_table_final',ENTRY_KEY,allow_null=True)
    invalid = con.execute('''SELECT COUNT(*) FROM modeling_table_final WHERE
      remote_share_single IS NULL OR remote_share_single<0 OR remote_share_single>1
      OR has_sufficient_posts<>1 OR eligible_sharp<>CASE WHEN remote_share_single>=0.5 THEN 1 ELSE 0 END
      OR size_pair_observed<>(curr_parent_size_observed AND prev_parent_size_observed)
      OR curr_parent_headcount<1 OR prev_parent_headcount<1 OR curr_headcount<1 OR prev_headcount<1''').fetchone()[0]
    if invalid:raise ValueError('Main treatment/size flag invariants failed')
    cache.table('matched_region_counts',f'''SELECT state,metro_area,EXTRACT(YEAR FROM startdate)::BIGINT AS entry_year,
      COUNT(*) AS role_valid_job_entries,COUNT(treat_month) AS matched_job_entries,
      COUNT(remote_share_single) AS remote_share_valid_job_entries,
      COUNT(*) FILTER(WHERE has_sufficient_posts=1 AND remote_share_single IS NOT NULL) AS core_job_entries
      FROM entries_treatment_with_prevflags WHERE {COHORT} GROUP BY 1,2,3''')
    cache.table('entry_coverage',"""SELECT r.state,r.metro_area,r.entry_year,r.raw_job_entries,
      n.normalized_job_entries,COALESCE(m.role_valid_job_entries,0) AS role_valid_job_entries,
      COALESCE(m.matched_job_entries,0) AS matched_job_entries,
      COALESCE(m.remote_share_valid_job_entries,0) AS remote_share_valid_job_entries,
      COALESCE(m.core_job_entries,0) AS core_job_entries FROM raw_region_counts r
      JOIN normalized_region_counts n ON r.state IS NOT DISTINCT FROM n.state
        AND r.metro_area IS NOT DISTINCT FROM n.metro_area AND r.entry_year=n.entry_year
      LEFT JOIN matched_region_counts m ON r.state IS NOT DISTINCT FROM m.state
        AND r.metro_area IS NOT DISTINCT FROM m.metro_area AND r.entry_year=m.entry_year""")
    coverage = small_rows(con, 'SELECT CAST(SUM(raw_job_entries) AS BIGINT) AS raw_job_entries,CAST(SUM(normalized_job_entries) AS BIGINT) AS normalized_job_entries,'
      'CAST(SUM(role_valid_job_entries) AS BIGINT) AS role_valid_job_entries,CAST(SUM(matched_job_entries) AS BIGINT) AS matched_job_entries,'
      'CAST(SUM(remote_share_valid_job_entries) AS BIGINT) AS remote_share_valid_job_entries,CAST(SUM(core_job_entries) AS BIGINT) AS core_job_entries FROM entry_coverage')[0]
    if (coverage['core_job_entries'] or 0) != core_n:raise ValueError('Region coverage does not conserve main rows')
    # Outcome values in the DDD branch come directly from this same history table.
    state['main_counts'] = {'model_rows':core_n,'coverage':coverage}
    state['main_by_year'] = small_rows(con, '''SELECT entry_year,COUNT(*) AS N,
      COUNT(*) FILTER(WHERE eligible_sharp=1) AS treated,COUNT(*) FILTER(WHERE eligible_sharp=0) AS control,
      COUNT(log_wage_growth) AS wage_valid,COUNT(promotion_at_entry) AS promotion_valid,
      COUNT(cross_metro_move) AS metro_move_valid,COUNT(curr_pagerank_z) AS curr_pagerank_valid,
      COUNT(prev_pagerank_z) AS prev_pagerank_valid FROM modeling_table_final GROUP BY 1 ORDER BY 1''')
    flags = ['user_profile_observed','curr_pagerank_observed','prev_pagerank_observed',
             'curr_parent_size_observed','prev_parent_size_observed','curr_entity_size_observed',
             'prev_entity_size_observed','size_pair_observed']
    state['company_profile_coverage'] = small_rows(con, 'SELECT COUNT(*) AS N,'+','.join(
        f'COUNT(*) FILTER(WHERE {x}) AS {x}' for x in flags)+',COUNT(*) FILTER(WHERE f_prob IS NOT NULL) AS f_prob_valid,'
        'COUNT(*) FILTER(WHERE prev_year IS NULL) AS prev_size_year_missing,'
        'COUNT(prev_startdate) AS previous_job_present,COUNT(company) AS current_company_name_available,'
        'COUNT(prev_company) AS previous_company_name_available,COUNT(naics2) AS current_naics2_available,'
        'COUNT(prev_naics2) AS previous_naics2_available,COUNT(year_founded) AS current_founding_year_available,'
        'COUNT(prev_year_founded) AS previous_founding_year_available,'
        'COUNT(*) FILTER(WHERE ultimate_parent_rcid IS NULL AND ultimate_parent_rcid_mapped IS NOT NULL) AS current_parent_mapping_fills,'
        'COUNT(*) FILTER(WHERE ultimate_parent_rcid IS NOT NULL AND ultimate_parent_rcid_mapped IS NOT NULL AND ultimate_parent_rcid<>ultimate_parent_rcid_mapped) AS current_parent_raw_mapping_conflicts,'
        'COUNT(*) FILTER(WHERE prev_ultimate_parent_rcid IS NULL AND prev_ultimate_parent_rcid_mapped IS NOT NULL) AS previous_parent_mapping_fills,'
        'COUNT(*) FILTER(WHERE prev_ultimate_parent_rcid IS NOT NULL AND prev_ultimate_parent_rcid_mapped IS NOT NULL AND prev_ultimate_parent_rcid<>prev_ultimate_parent_rcid_mapped) AS previous_parent_raw_mapping_conflicts '
        'FROM modeling_table_final')[0]
    cache.save()
    stage('publishing validated main model and regional denominators',rows=core_n)
    summary = {k:v for k,v in state.items() if k!='tables'}
    summary['tables'] = {k:row['rows'] for k,row in state['tables'].items()}
    summary['config'] = cfg
    summary['statistical_contract'] = {'window_months':state['window_months'],
      'min_posts':1,'treatment_threshold':0.5,'main_scope':'current US 2020-2024 after both LAG stages',
      'career_order':CAREER_ORDER,
      'previous_treatment_order':'reuse prev_startdate/prev_enddate/prev_position_id from career LAG',
      'PageRank_z':'global STDDEV_SAMP on all source prestige rows',
      'previous_size_year':'EXTRACT(YEAR FROM prev_enddate); NULL year stays unmatched then headcount=1'}
    publish(con,{Path(cfg['model_output']):('SELECT * FROM modeling_table_final',"FORMAT PARQUET,COMPRESSION 'snappy'"),
                 Path(cfg['entry_coverage']):('SELECT * FROM entry_coverage ORDER BY entry_year,state,metro_area','FORMAT CSV,HEADER')},
            cfg['merge_report'],summary)
    state['model_complete'] = True;cache.save();con.execute('CHECKPOINT')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--stage',choices=['all','history','model'],default='all')
    parser.add_argument('--stage-file')
    parser.add_argument('--reuse-cache',help='Read-only completed cache; reuse invariant tables only')
    parser.add_argument('--reuse-baseline',help='Hard-link unchanged validated baseline export')
    parser.add_argument('--window-months',type=int,choices=[1,3,6],default=3)
    args = parser.parse_args(argv)
    cfg = load_config(args.config);stage = Stage(args.stage_file)
    for key in (['model_output','entry_coverage','merge_report'] if args.stage!='history' else []):prepare_output(cfg[key])
    for key in (['ddd_transitions','ddd_baseline_jobs'] if args.stage!='model' else []):prepare_output(cfg[key])
    work = Path(cfg['merge_work_db']);work.parent.mkdir(parents=True,exist_ok=True)
    state_path = Path(str(work)+'.state.json')
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    sql = {name:select_sql(value) for name,value in queries(cfg,args.window_months).items()}
    hist_inputs = sources(cfg,['positions_glob','role_lookup'],stage)
    contract = digest({'inputs':hist_inputs,'sql':{k:sql[k] for k in HISTORY_NAMES}})
    if state and state.get('history_contract') != contract:raise ValueError('History input/SQL changed; cache cannot be reused')
    state.update(history_contract=contract,history_sources=hist_inputs)
    if args.stage=='model' and not state.get('history_complete'):
        raise ValueError('Model stage requires completed independent history stage')
    Path(cfg['temp_dir']).mkdir(parents=True,exist_ok=True)
    con = duckdb.connect(str(work))
    try:
        con.execute(f"SET threads={int(cfg['threads'])}")
        con.execute('SET memory_limit='+q(cfg['memory_limit']))
        con.execute('SET temp_directory='+q(cfg['temp_dir']))
        con.execute('SET max_temp_directory_size='+q(cfg['max_temp_size']))
        reuse = None
        if args.reuse_cache:
            source = Path(args.reuse_cache).resolve()
            if source == work.resolve():raise ValueError('Reuse source must be a different immutable database')
            source_state_path = Path(str(source)+'.state.json')
            source_state = json.loads(source_state_path.read_text())
            stat = source.stat()
            fingerprint = {'path':str(source),'bytes':stat.st_size,'mtime_ns':stat.st_mtime_ns,
                           'state_sha256':hashlib.sha256(source_state_path.read_bytes()).hexdigest()}
            if state.get('reuse_cache',fingerprint) != fingerprint:raise ValueError('Reuse cache changed')
            if not source_state.get('history_complete') or source_state['history_sources'] != hist_inputs:
                raise ValueError('Reuse history inputs/completion mismatch')
            state['reuse_cache'] = fingerprint
            con.execute('ATTACH '+q(source)+' AS reuse_source (READ_ONLY)')
            reuse = {'path':str(source),'state':source_state}
        cache = Cache(con,state,state_path,stage,reuse)
        if args.stage!='model':history(cache,sql,cfg,hist_inputs,args.reuse_baseline)
        if args.stage!='history':
            model_inputs = sources(cfg,['postings_monthly','user_glob','company_mapping_glob',
                                        'prestige_parent','size_parent','size_entity'],stage)
            model_contract = digest({'inputs':model_inputs,'window_months':args.window_months})
            if state.get('model_contract') not in [None,model_contract]:raise ValueError('Model input/window changed; use a separate model cache')
            state.update(model_contract=model_contract,model_sources=model_inputs,window_months=args.window_months)
            if reuse:
                old = reuse['state']
                if not old.get('model_complete') or old['model_sources'] != model_inputs or old['window_months'] != args.window_months:
                    raise ValueError('Reuse model sources/window/completion mismatch')
                cache.reuse_model_validated = True
            cache.save();model(cache,sql,cfg)
        stage('Step2 '+args.stage+' complete',history_complete=state.get('history_complete'),model_complete=state.get('model_complete'))
    finally:
        con.close()


def queries(cfg, window_months):
    # Established SQL definitions; only additive Step 2 fields and semijoins.
    pos_glob, role_parquet = cfg['positions_glob'], cfg['role_lookup']
    postings_parquet, user_glob = cfg['postings_monthly'], cfg['user_glob']
    map_glob = cfg['company_mapping_glob']
    prestige_parent_path, size_parent_path = cfg['prestige_parent'], cfg['size_parent']
    size_entity_path = cfg['size_entity']
    HIRE_WINDOW_MONTHS, MIN_POSTS_IN_WINDOW, ELIGIBILITY_THRESH = window_months, 1, 0.50
    SAN = "[[:cntrl:]]"
    return {
        'positions': f"""
    CREATE OR REPLACE VIEW positions AS
    SELECT DISTINCT
      CAST(user_id AS BIGINT) AS user_id,
      position_id,
      country,
      state,
      metro_area,
      CAST(startdate AS DATE) AS startdate,
      CAST(enddate   AS DATE) AS enddate,
      role_k1500_v2 AS role_k1500,
      onet_code,
      remote_suitability,
      weight,
      start_salary,
      end_salary,
      seniority,
      salary,
      position_number,
      rcid,
      ultimate_parent_rcid,
      total_compensation,
      additional_compensation
    FROM read_parquet('{pos_glob}', filename=true, union_by_name=true);
     """,
        'role_lookup': f"""
    CREATE OR REPLACE VIEW role_lookup AS
    SELECT
      role_k1500_v2 AS role_k1500,
      role_k1000_v2 AS role_k1000,
      role_k500_v2 AS role_k500,
      role_k300_v2 AS role_k300,
      role_k150_v2 AS role_k150,
      role_k50_v2 AS role_k50,
      job_category_v2 AS job_category
    FROM read_parquet('{role_parquet}');
    """,
        'postings_raw': f"""
    CREATE OR REPLACE VIEW postings_raw AS
    SELECT
      CAST(year AS INTEGER)  AS year,
      CAST(month AS INTEGER) AS month,
      company,
      rcid,
      role_k50,
      country,
      metro_area,
      CAST(WFH_fully_office       AS DOUBLE) AS WFH_fully_office,
      CAST(WFH_partial_office     AS DOUBLE) AS WFH_partial_office,
      CAST(WFH_fully_remote       AS DOUBLE) AS WFH_fully_remote,
      CAST(WFH_territory_remote   AS DOUBLE) AS WFH_territory_remote,
      CAST(WFH_temporary_remote   AS DOUBLE) AS WFH_temporary_remote,
      CAST(posting_salary         AS DOUBLE) AS posting_salary
    FROM read_parquet('{postings_parquet}');
    """,
        'user_profile_raw': f"""
    CREATE OR REPLACE VIEW user_profile_raw AS
    SELECT
      user_id,
      fullname,
      f_prob, m_prob, white_prob, black_prob, api_prob, hispanic_prob, native_prob, multiple_prob,
      prestige,
      highest_degree,
      sex_predicted,
      ethnicity_predicted,
      profile_linkedin_url,
      user_location,
      user_country,
      updated_dt,
      numconnections
    FROM read_parquet('{user_glob}', filename=true, union_by_name=true)
    WHERE TRY_CAST(user_id AS BIGINT) IN (SELECT user_id FROM core_users);
    """,
        'user_profile': f"""
    CREATE OR REPLACE VIEW user_profile AS
    SELECT
      TRY_CAST(user_id AS BIGINT)                                    AS user_id,

      TRY_CAST(f_prob         AS DOUBLE)                              AS f_prob,
      TRY_CAST(m_prob         AS DOUBLE)                              AS m_prob,
      TRY_CAST(white_prob     AS DOUBLE)                              AS white_prob,
      TRY_CAST(black_prob     AS DOUBLE)                              AS black_prob,
      TRY_CAST(api_prob       AS DOUBLE)                              AS api_prob,
      TRY_CAST(hispanic_prob  AS DOUBLE)                              AS hispanic_prob,
      TRY_CAST(native_prob    AS DOUBLE)                              AS native_prob,
      TRY_CAST(multiple_prob  AS DOUBLE)                              AS multiple_prob,

      TRY_CAST(prestige       AS DOUBLE)                              AS prestige,
      TRY_CAST(numconnections AS BIGINT)                              AS numconnections,

      NULLIF(LEFT(regexp_replace(TRY_CAST(fullname             AS VARCHAR), '{SAN}', ''), 32767), '') AS fullname,
      NULLIF(LEFT(regexp_replace(TRY_CAST(highest_degree       AS VARCHAR), '{SAN}', ''), 32767), '') AS highest_degree,
      NULLIF(LEFT(regexp_replace(TRY_CAST(sex_predicted        AS VARCHAR), '{SAN}', ''), 32767), '') AS sex_predicted,
      NULLIF(LEFT(regexp_replace(TRY_CAST(ethnicity_predicted  AS VARCHAR), '{SAN}', ''), 32767), '') AS ethnicity_predicted,
      NULLIF(LEFT(regexp_replace(TRY_CAST(profile_linkedin_url AS VARCHAR), '{SAN}', ''), 32767), '') AS profile_linkedin_url,
      NULLIF(LEFT(regexp_replace(TRY_CAST(user_location        AS VARCHAR), '{SAN}', ''), 32767), '') AS user_location,
      NULLIF(LEFT(regexp_replace(TRY_CAST(user_country         AS VARCHAR), '{SAN}', ''), 32767), '') AS user_country,

      COALESCE(
        TRY_CAST(updated_dt AS TIMESTAMP),
        TRY_CAST(strptime(CAST(updated_dt AS VARCHAR), '%Y-%m-%d %H:%M:%S') AS TIMESTAMP),
        TRY_CAST(strptime(CAST(updated_dt AS VARCHAR), '%Y-%m-%d')          AS TIMESTAMP)
      ) AS updated_dt
    FROM user_profile_raw;
    """,
        'postings_monthly': """
    CREATE OR REPLACE VIEW postings_monthly AS
    WITH base AS (
      SELECT
        WFH_fully_office, WFH_partial_office, WFH_fully_remote, WFH_territory_remote, WFH_temporary_remote,
        rcid,
        role_k50,
        country,
        metro_area,
        MAKE_DATE(year, month, 1)                      AS ym,
        (WFH_fully_remote + WFH_territory_remote + WFH_temporary_remote + WFH_partial_office) AS remote_numer,
        (WFH_fully_office + WFH_partial_office + WFH_fully_remote + WFH_territory_remote + WFH_temporary_remote) AS total_posts
      FROM postings_raw
    )
    SELECT
      WFH_fully_office, WFH_partial_office, WFH_fully_remote, WFH_territory_remote, WFH_temporary_remote,
      rcid, role_k50, country, metro_area, ym,
      remote_numer,
      total_posts,
      CASE WHEN total_posts > 0 THEN remote_numer * 1.0 / total_posts ELSE NULL END AS remote_share
    FROM base;
    """,
        'positions_enriched': """
    CREATE OR REPLACE VIEW positions_enriched AS
    SELECT
      p.*,
      rl.role_k150,
      rl.role_k50,
      rl.job_category
    FROM positions p
    LEFT JOIN role_lookup rl
      ON p.role_k1500 = rl.role_k1500;
    """,
        'entries': """
    CREATE OR REPLACE VIEW entries AS
    SELECT
      user_id,
      position_id,
      rcid,
      ultimate_parent_rcid,
      role_k150,
      role_k50,
      job_category,
      onet_code,
      country,
      state,
      metro_area,
      startdate,
      enddate,
      seniority,
      remote_suitability,
      COALESCE(salary, start_salary, total_compensation) AS entry_wage
    FROM positions_enriched
    WHERE startdate IS NOT NULL
      AND role_k50 IS NOT NULL;
    """,
        'entries_with_prev': f"""
    CREATE OR REPLACE VIEW entries_with_prev AS
    SELECT
      e.*,
      LAG(position_id) OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_position_id,
      LAG(startdate) OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_startdate,
      LAG(role_k150) OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_role_k150,
      LAG(onet_code) OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_onet_code,
      LAG(enddate)              OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_enddate,
      LAG(country)              OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_country,
      LAG(metro_area)           OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_metro_area,
      LAG(role_k50)             OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_role_k50,
      LAG(seniority)            OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_seniority,
      LAG(entry_wage)           OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_wage,
      LAG(rcid)                 OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_rcid,
      LAG(ultimate_parent_rcid) OVER (PARTITION BY user_id ORDER BY {CAREER_ORDER}) AS prev_ultimate_parent_rcid
    FROM entries e;
    """,
        'entries_outcomes': """
    CREATE OR REPLACE VIEW entries_outcomes AS
    SELECT
      *,
      CASE
        WHEN prev_enddate IS NULL AND prev_wage IS NOT NULL THEN 0
        WHEN prev_enddate IS NULL AND prev_wage IS NULL THEN NULL
        WHEN prev_enddate > startdate THEN 0
        ELSE DATE_DIFF('day', prev_enddate, startdate)
      END AS time_to_hire_days,
      CASE WHEN entry_wage > 0 AND prev_wage > 0
           THEN LN(entry_wage) - LN(prev_wage)
           ELSE NULL END AS log_wage_growth,
      CASE WHEN entry_wage > 0 AND prev_wage > 0
           THEN 100 * (entry_wage / prev_wage - 1)
           ELSE NULL END AS wage_growth_pct,
      CASE WHEN prev_seniority IS NOT NULL AND seniority IS NOT NULL
           THEN CASE WHEN seniority > prev_seniority THEN 1 ELSE 0 END
           ELSE NULL END AS promotion_at_entry,
      CASE WHEN prev_country IS NOT NULL AND country IS NOT NULL
           THEN CASE WHEN country <> prev_country THEN 1 ELSE 0 END
           ELSE NULL END AS cross_border_move,
      CASE WHEN prev_metro_area IS NOT NULL AND metro_area IS NOT NULL
           THEN CASE WHEN metro_area <> prev_metro_area THEN 1 ELSE 0 END
           ELSE NULL END AS cross_metro_move
    FROM entries_with_prev;
    """,
        'entries_with_window': f"""
    CREATE OR REPLACE VIEW entries_with_window AS
    SELECT
      eo.*,
      DATE_TRUNC('month', eo.startdate)                                                   AS entry_month,
      DATE_TRUNC('month', eo.startdate) - INTERVAL '{HIRE_WINDOW_MONTHS} months'          AS win_start,
      DATE_TRUNC('month', eo.startdate)                                                   AS win_end
    FROM entries_outcomes eo;
    """,
        'posting_candidates': f"""
    CREATE OR REPLACE VIEW posting_candidates AS
    SELECT
      em.user_id,
      em.startdate,
      em.enddate,
      em.position_id,
      em.rcid,
      em.role_k50,
      em.country,
      em.metro_area,
      em.entry_month,
      p.ym,
      p.remote_share,
      p.total_posts,
      p.WFH_fully_office, p.WFH_partial_office, p.WFH_fully_remote, p.WFH_territory_remote, p.WFH_temporary_remote
    FROM entries_with_window em
    LEFT JOIN postings_monthly p
      ON p.rcid       = em.rcid
     AND p.role_k50   = em.role_k50
     AND p.country    = em.country
     AND p.metro_area = em.metro_area
     AND p.ym BETWEEN em.win_start AND em.win_end
    """,
        'posting_nearest': """
    CREATE OR REPLACE VIEW posting_nearest AS
    SELECT *
    FROM (
      SELECT
        pc.*,
        ROW_NUMBER() OVER (
          PARTITION BY user_id, startdate, enddate, position_id ORDER BY ym DESC
        ) AS rn
      FROM posting_candidates pc
      WHERE ym IS NOT NULL
    ) t
    WHERE rn = 1;
    """,
        'entries_treatment': f"""
    CREATE OR REPLACE VIEW entries_treatment AS
    SELECT
      em.*,
      pn.WFH_fully_office, pn.WFH_partial_office, pn.WFH_fully_remote, pn.WFH_territory_remote, pn.WFH_temporary_remote,
      pn.ym                          AS treat_month,
      pn.remote_share                AS remote_share_single,
      pn.total_posts                 AS posts_in_treat_month,
      CASE WHEN pn.total_posts IS NOT NULL AND pn.total_posts >= {MIN_POSTS_IN_WINDOW}
           THEN 1 ELSE 0 END        AS has_sufficient_posts,
      CASE WHEN pn.total_posts IS NOT NULL AND pn.total_posts >= {MIN_POSTS_IN_WINDOW}
                AND pn.remote_share IS NOT NULL
                AND pn.remote_share >= {ELIGIBILITY_THRESH}
           THEN 1 ELSE 0 END        AS eligible_sharp
    FROM entries_with_window em
    LEFT JOIN posting_nearest pn
      ON em.user_id = pn.user_id
     AND em.startdate = pn.startdate
     AND em.enddate IS NOT DISTINCT FROM pn.enddate
     AND em.position_id IS NOT DISTINCT FROM pn.position_id;
    """,
        'entries_treatment_with_prevflags': f"""
    CREATE OR REPLACE VIEW entries_treatment_with_prevflags AS
    SELECT et.*, pp.remote_share AS prev_remote_share_single,
      CASE WHEN et.prev_startdate IS NULL THEN NULL
           WHEN pp.total_posts IS NOT NULL AND pp.total_posts >= {MIN_POSTS_IN_WINDOW}
             AND pp.remote_share IS NOT NULL AND pp.remote_share >= {ELIGIBILITY_THRESH}
           THEN 1 ELSE 0 END AS prev_eligible_sharp
    FROM entries_treatment et
    LEFT JOIN posting_nearest pp
      ON et.user_id = pp.user_id AND et.prev_startdate = pp.startdate
     AND et.prev_enddate IS NOT DISTINCT FROM pp.enddate
     AND et.prev_position_id IS NOT DISTINCT FROM pp.position_id;
    """,
        'user_profile_latest': """
    CREATE OR REPLACE VIEW user_profile_latest AS
    SELECT *
    FROM (
      SELECT
        up.*,
        ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY updated_dt DESC NULLS LAST) AS rn
      FROM user_profile up
    ) t
    WHERE rn = 1;
    """,
        'modeling_table_full': """
    CREATE OR REPLACE VIEW modeling_table_full AS
    SELECT
      et.user_id,
      et.position_id,
      et.rcid,
      et.ultimate_parent_rcid,
      et.role_k150,
      et.role_k50,
      et.job_category,
      et.onet_code,
      et.country,
      et.state,
      et.metro_area,
      et.startdate,
      et.enddate,
      et.entry_wage,
        et.seniority AS seniority,
      et.prev_position_id,
      et.prev_startdate,
      et.prev_role_k150,
      et.prev_onet_code,
      et.prev_enddate,
      et.prev_country,
      et.prev_metro_area,
      et.prev_role_k50,
      et.prev_seniority,
      et.prev_wage,
      et.time_to_hire_days,
      et.log_wage_growth,
      et.promotion_at_entry,
      et.cross_border_move,
      et.cross_metro_move,
      et.entry_month,
      et.win_start,
      et.win_end,
      et.treat_month,
      et.posts_in_treat_month,
      et.WFH_fully_office, et.WFH_partial_office, et.WFH_fully_remote, et.WFH_territory_remote, et.WFH_temporary_remote,
      et.remote_share_single,
      et.eligible_sharp,
      et.has_sufficient_posts,
      et.prev_remote_share_single,
      et.prev_eligible_sharp,
      -- carry prev ids for later joins
      et.prev_rcid,
      et.prev_ultimate_parent_rcid,
      -- user profile
      up.fullname,
      up.f_prob, up.m_prob, up.white_prob, up.black_prob, up.api_prob, up.hispanic_prob, up.native_prob, up.multiple_prob,
      up.prestige,
      up.highest_degree,
      up.sex_predicted,
      up.ethnicity_predicted,
      up.user_location,
      up.user_country,
      up.numconnections,
      (up.user_id IS NOT NULL) AS user_profile_observed
    FROM entries_treatment_with_prevflags et
    LEFT JOIN user_profile_latest up
      ON et.user_id = up.user_id;
    """,
        'modeling_table_core': """
    CREATE OR REPLACE VIEW modeling_table_core AS
    SELECT *
    FROM modeling_table_full
    WHERE has_sufficient_posts = 1
      AND remote_share_single IS NOT NULL
      -- Apply cohort restrictions after BOTH previous-job and previous-treatment LAGs.
      AND country = 'United States'
      AND startdate >= DATE '2020-01-01'
      AND startdate < DATE '2025-01-01';
    """,
        'company_mapping': f"""
    CREATE OR REPLACE TEMP TABLE company_mapping AS
    SELECT
      CAST(rcid AS BIGINT)          AS rcid,
      CAST(company AS VARCHAR)      AS company,
      CAST(ultimate_parent_rcid AS BIGINT)    AS ultimate_parent_rcid,
      CAST(ultimate_parent_company_name AS VARCHAR) AS ultimate_parent_company_name,
      TRY_CAST(year_founded AS INT) AS year_founded,
      CAST(naics_code AS VARCHAR)   AS naics_code
    FROM read_parquet('{map_glob}', union_by_name=true)
    WHERE rcid IS NOT NULL
      AND CAST(rcid AS BIGINT) IN (SELECT rcid FROM needed_entity_ids);
    """,
        'prestige_parent_raw': f"""
    CREATE OR REPLACE TEMP TABLE prestige_parent_raw AS
    SELECT
      CAST(company_id AS BIGINT)     AS company_id,
      TRY_CAST(pagerank AS DOUBLE)   AS pagerank
    FROM read_parquet('{prestige_parent_path}', union_by_name=true);
    """,
        'prestige_parent': """
    CREATE OR REPLACE TEMP TABLE prestige_parent AS
    WITH base AS (
      SELECT
        company_id,
        COALESCE(pagerank, 0.0) AS pagerank_imp
      FROM prestige_parent_raw
    ),
    stats AS (
      SELECT
        AVG(pagerank_imp) AS mu,
        STDDEV_SAMP(pagerank_imp) AS sigma
      FROM base
    )
    SELECT
      b.company_id,
      b.pagerank_imp AS pagerank,
      CASE
        WHEN s.sigma IS NULL OR s.sigma = 0 THEN NULL
        ELSE (b.pagerank_imp - s.mu) / s.sigma
      END AS pagerank_z
    FROM base b
    CROSS JOIN stats s;
    """,
        'size_parent': f"""
    CREATE OR REPLACE TEMP TABLE size_parent AS
    SELECT
      CAST(company_id AS BIGINT)   AS company_id,
      CAST(year       AS BIGINT)   AS year,
      CAST(headcount  AS BIGINT)   AS headcount,
      CAST(size_bucket AS VARCHAR) AS size_bucket
    FROM read_parquet('{size_parent_path}', union_by_name=true) s
    WHERE EXISTS(SELECT 1 FROM needed_parent_sizes n
      WHERE n.company_id=CAST(s.company_id AS BIGINT) AND n.year=CAST(s.year AS BIGINT));
    """,
        'size_entity': f"""
    CREATE OR REPLACE TEMP TABLE size_entity AS
    SELECT
      CAST(company_id AS BIGINT)   AS company_id,
      CAST(year       AS BIGINT)   AS year,
      CAST(headcount  AS BIGINT)   AS headcount,
      CAST(size_bucket AS VARCHAR) AS size_bucket
    FROM read_parquet('{size_entity_path}', union_by_name=true) s
    WHERE EXISTS(SELECT 1 FROM needed_entity_sizes n
      WHERE n.company_id=CAST(s.company_id AS BIGINT) AND n.year=CAST(s.year AS BIGINT));
    """,
        'modeling_table_core_with_company': """
    CREATE OR REPLACE VIEW modeling_table_core_with_company AS
    WITH base AS (
      SELECT
        mtc.*,
        EXTRACT(YEAR FROM mtc.startdate)    AS entry_year,
        EXTRACT(YEAR FROM mtc.prev_enddate) AS prev_year
      FROM modeling_table_core mtc
    )
    SELECT
      b.*,
      -- current entity mapping
      cm.company,
      cm.ultimate_parent_rcid AS ultimate_parent_rcid_mapped,
      COALESCE(
        CAST(b.ultimate_parent_rcid AS BIGINT),
        cm.ultimate_parent_rcid
      ) AS resolved_ultimate_parent_rcid,
      cm.ultimate_parent_company_name,
      cm.year_founded,
      cm.naics_code,
      SUBSTRING(cm.naics_code, 1, 2) AS naics2,
      -- previous entity mapping
      pcm.company AS prev_company,
      pcm.year_founded AS prev_year_founded,
      COALESCE(CAST(b.prev_ultimate_parent_rcid AS BIGINT), pcm.ultimate_parent_rcid) AS prev_resolved_ultimate_parent_rcid,
      pcm.ultimate_parent_rcid         AS prev_ultimate_parent_rcid_mapped,  -- via prev_rcid
      pcm.ultimate_parent_company_name AS prev_ultimate_parent_company_name,
      pcm.naics_code                   AS prev_naics_code,
      SUBSTRING(pcm.naics_code, 1, 2)  AS prev_naics2
    FROM base b
    LEFT JOIN company_mapping cm
      ON CAST(b.rcid AS BIGINT) = cm.rcid
    LEFT JOIN company_mapping pcm
      ON CAST(b.prev_rcid AS BIGINT) = pcm.rcid;
    """,
        'modeling_table_final': """
    CREATE OR REPLACE VIEW modeling_table_final AS
    SELECT
      mt.*,
      (pp_curr.company_id IS NOT NULL) AS curr_pagerank_observed,
      (pp_prev.company_id IS NOT NULL) AS prev_pagerank_observed,
      (sp_curr.headcount IS NOT NULL) AS curr_parent_size_observed,
      (sp_prev.headcount IS NOT NULL) AS prev_parent_size_observed,
      (se_curr.headcount IS NOT NULL) AS curr_entity_size_observed,
      (se_prev.headcount IS NOT NULL) AS prev_entity_size_observed,
      (sp_curr.headcount IS NOT NULL AND sp_prev.headcount IS NOT NULL) AS size_pair_observed,


      -- ===== Current (parent-level) =====
      pp_curr.pagerank                                     AS curr_pagerank,
      pp_curr.pagerank_z                                   AS curr_pagerank_z,
      COALESCE(sp_curr.headcount, 1)                       AS curr_parent_headcount,
      sp_curr.size_bucket                                  AS curr_parent_size_bucket,

      -- ===== Current (entity-level) =====
      COALESCE(se_curr.headcount, 1)                       AS curr_headcount,
      se_curr.size_bucket                                  AS curr_size_bucket,

      -- ===== Previous (parent-level) =====
      pp_prev.pagerank                                     AS prev_pagerank,
      pp_prev.pagerank_z                                   AS prev_pagerank_z,
      COALESCE(sp_prev.headcount, 1)                       AS prev_parent_headcount,
      sp_prev.size_bucket                                  AS prev_parent_size_bucket,

      -- ===== Previous (entity-level) =====
      COALESCE(se_prev.headcount, 1)                       AS prev_headcount,
      se_prev.size_bucket                                  AS prev_size_bucket

    FROM modeling_table_core_with_company mt

    -- parent prestige (current & previous; pagerank_z recomputed earlier)
    LEFT JOIN prestige_parent pp_curr
      ON pp_curr.company_id = mt.resolved_ultimate_parent_rcid
    LEFT JOIN prestige_parent pp_prev
      ON pp_prev.company_id = COALESCE(
           CAST(mt.prev_ultimate_parent_rcid AS BIGINT),
           CAST(mt.prev_ultimate_parent_rcid_mapped AS BIGINT)
         )

    -- parent size by year (current & previous)
    LEFT JOIN size_parent sp_curr
      ON sp_curr.company_id = mt.resolved_ultimate_parent_rcid
     AND sp_curr.year       = CAST(mt.entry_year AS BIGINT)

    LEFT JOIN size_parent sp_prev
      ON sp_prev.company_id = COALESCE(
           CAST(mt.prev_ultimate_parent_rcid AS BIGINT),
           CAST(mt.prev_ultimate_parent_rcid_mapped AS BIGINT)
         )
     AND sp_prev.year       = CAST(mt.prev_year AS BIGINT)

    -- entity size by year (current & previous)
    LEFT JOIN size_entity se_curr
      ON se_curr.company_id = CAST(mt.rcid AS BIGINT)
     AND se_curr.year       = CAST(mt.entry_year AS BIGINT)

    LEFT JOIN size_entity se_prev
      ON se_prev.company_id = CAST(mt.prev_rcid AS BIGINT)
     AND se_prev.year       = CAST(mt.prev_year AS BIGINT);
    """,
    }


if __name__ == '__main__':
    main()
