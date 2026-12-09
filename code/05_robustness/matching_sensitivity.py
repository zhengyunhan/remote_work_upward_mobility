#!/usr/bin/env python3
"""Construct matching-window, treatment-threshold, and minimum-cell-size samples."""
import sys as _sys
from pathlib import Path as _Path
_pkg=next(p for p in _Path(__file__).resolve().parents if (p/'run.py').is_file())
for _d in (_pkg/'code').glob('*'):
    if _d.is_dir():_sys.path.insert(0,str(_d))

import argparse
import importlib.util
import json
import hashlib
import glob
import shutil
from pathlib import Path
from datetime import datetime, timezone
import duckdb
import pyarrow.parquet as pq
from company_pipeline import Stage, q, write_json

KEY = ['user_id','startdate','enddate','position_id']
C3_SPECS = ('strict80_0','mincell5','mincell10')
# Only the existing IPW/model columns and fixed selected-cell identifiers.
C3_COLUMNS = ['row_id','eligible_sharp','f_prob','ethnicity_predicted','prev_role_k50','prev_seniority',
 'prev_wage','prev_pagerank_z','prev_parent_headcount','curr_parent_headcount','curr_pagerank_z',
 'prev_naics2','naics2','prev_metro_area','entry_year','country','job_category','log_wage_growth',
 'time_to_hire_days','promotion_at_entry','cross_metro_move','rcid','role_k50','metro_area','treat_month',
 'remote_share_single','posts_in_treat_month','WFH_fully_office','WFH_partial_office',
 'WFH_fully_remote','WFH_territory_remote','WFH_temporary_remote']


def c3_query(source,spec):
    if spec=='strict80_0':
        return f'''SELECT * REPLACE(CASE WHEN remote_share_single>=.8 THEN 1 ELSE 0 END AS eligible_sharp)
          FROM {source} WHERE remote_share_single>=.8 OR remote_share_single=0'''
    if spec not in C3_SPECS:raise ValueError('Unsupported matching-sensitivity specification')
    minimum={'mincell5':5,'mincell10':10}[spec]
    return f'SELECT * FROM {source} WHERE posts_in_treat_month>={minimum}'


def c3_group_counts(c,view):
    cur=c.execute(f'''SELECT eligible_sharp,count(*) n,count(DISTINCT rcid) hiring_entities,
      count(DISTINCT (rcid,role_k50,country,metro_area,treat_month)) matching_cells,
      min(remote_share_single) min_remote_share,max(remote_share_single) max_remote_share,
      min(posts_in_treat_month) min_selected_cell_posts,max(posts_in_treat_month) max_selected_cell_posts
      FROM {view} GROUP BY 1 ORDER BY 1''')
    return [dict(zip([x[0] for x in cur.description],r)) for r in cur.fetchall()]


def prepare_c3(cfg,stage):
    spec=cfg['spec'];assert spec in C3_SPECS
    src=Path(cfg['baseline_main']);out=Path(cfg['main'])
    if out.exists():raise FileExistsError(out)
    out.parent.mkdir(parents=True,exist_ok=True)
    c=duckdb.connect();c.execute("SET threads=6; SET memory_limit='40GB'")
    c.read_parquet(str(src)).create_view('baseline')
    columns=','.join('"'+x+'"' for x in C3_COLUMNS)
    c.execute('CREATE VIEW selected AS SELECT '+columns+' FROM ('+c3_query('baseline',spec)+')')
    stage('C3 fixed selected-cell restriction; no matching or history rebuild',spec=spec)
    n,unique,bad=c.execute('''SELECT count(*),count(DISTINCT row_id),count(*) FILTER(WHERE
      row_id IS NULL OR eligible_sharp NOT IN (0,1) OR remote_share_single IS NULL
      OR NOT isfinite(remote_share_single) OR remote_share_single<0 OR remote_share_single>1
      OR posts_in_treat_month IS NULL OR NOT isfinite(posts_in_treat_month)
      OR posts_in_treat_month<1 OR posts_in_treat_month<>floor(posts_in_treat_month)
      OR posts_in_treat_month IS DISTINCT FROM WFH_fully_office+WFH_partial_office+
        WFH_fully_remote+WFH_territory_remote+WFH_temporary_remote)
      FROM selected''').fetchone()
    assert n==unique and bad==0 and n>0
    expected_t='CASE WHEN remote_share_single>=.8 THEN 1 ELSE 0 END' if spec=='strict80_0' else 'CASE WHEN remote_share_single>=.5 THEN 1 ELSE 0 END'
    assert c.execute('SELECT count(*) FROM selected WHERE eligible_sharp IS DISTINCT FROM '+expected_t).fetchone()[0]==0
    group=c3_group_counts(c,'selected');assert {x['eligible_sharp'] for x in group}=={0,1}
    stage('export isolated narrow model/IPW input',rows=n)
    c.execute('COPY selected TO '+q(out)+" (FORMAT PARQUET,COMPRESSION 'snappy')")
    c.read_parquet(str(out)).create_view('published')
    assert pq.ParquetFile(out).metadata.num_rows==n
    mismatches=c.execute('SELECT count(*) FROM selected b FULL JOIN published t USING(row_id) WHERE '
      'b.row_id IS NULL OR t.row_id IS NULL OR '+ ' OR '.join(
      f'b."{x}" IS DISTINCT FROM t."{x}"' for x in C3_COLUMNS if x!='row_id')).fetchone()[0]
    assert mismatches==0
    # The query selects the fixed baseline treat_month; no monthly source is opened.
    invariant=c.execute('SELECT count(*) FROM published t JOIN baseline b USING(row_id) WHERE '+
      ' OR '.join(f'b."{x}" IS DISTINCT FROM t."{x}"' for x in C3_COLUMNS
                  if x not in ['row_id','eligible_sharp'])).fetchone()[0]
    assert invariant==0
    report=dict(status='PASS',spec=spec,rows=n,unique_row_id=unique,treatment=group,
      window_months=3,threshold=.8 if spec=='strict80_0' else .5,
      control='remote share exactly zero' if spec=='strict80_0' else 'remote share below .5',
      minimum_cell_size={'mincell5':5,'mincell10':10}.get(spec),
      baseline_rows=pq.ParquetFile(src).metadata.num_rows,
      retained_fraction=n/pq.ParquetFile(src).metadata.num_rows,
      unchanged_projected_columns_mismatches=invariant,export_mismatches=mismatches,
      count_equals_five_classified_counts=True,fixed_treat_month=True,RAW_read=False,
      no_rematching_or_backtracking=True,no_IPW_or_outcome_completeness_filter_in_preparation=True,
      columns=C3_COLUMNS,source=str(src.resolve()),output=str(out),created_utc=datetime.now(timezone.utc).isoformat())
    write_json(cfg['prepare_validation'],report);c.close();stage('C3 preparation validated',rows=n)


def threshold_query(source):
    # No strict 80/0 restriction. Every original matched entry remains.
    return f'''SELECT * REPLACE (
      CASE WHEN remote_share_single>=0.8 THEN 1 ELSE 0 END AS eligible_sharp,
      CASE WHEN prev_startdate IS NULL THEN NULL
           WHEN prev_remote_share_single>=0.8 THEN 1 ELSE 0 END AS prev_eligible_sharp)
      FROM {source}'''


def key_equal(a,b):
    return f'''{a}.user_id={b}.user_id AND {a}.startdate={b}.startdate
      AND {a}.enddate IS NOT DISTINCT FROM {b}.enddate
      AND {a}.position_id IS NOT DISTINCT FROM {b}.position_id'''


def incremental_nearest_sql():
    # Known window-3 matches are necessarily still nearest in window-6.
    # A zero-count / NULL-share recent cell is also retained, never backtracked.
    return '''SELECT user_id,startdate,enddate,position_id,rcid,role_k50,country,metro_area,
      entry_month,ym,remote_share,total_posts,WFH_fully_office,WFH_partial_office,
      WFH_fully_remote,WFH_territory_remote,WFH_temporary_remote,1::BIGINT rn
      FROM (
        SELECT j.*,date_trunc('month',j.startdate) entry_month,
          p.ym,p.remote_share,p.total_posts,p.WFH_fully_office,p.WFH_partial_office,
          p.WFH_fully_remote,p.WFH_territory_remote,p.WFH_temporary_remote,
          row_number() OVER(PARTITION BY j.user_id,j.startdate,j.enddate,j.position_id
                            ORDER BY p.ym DESC) AS selected
        FROM missing_jobs j JOIN postings_monthly p
          ON p.rcid=j.rcid AND p.role_k50=j.role_k50 AND p.country=j.country
          AND p.metro_area=j.metro_area
          AND p.ym BETWEEN date_trunc('month',j.startdate)-INTERVAL '6 months'
                       AND date_trunc('month',j.startdate)-INTERVAL '4 months'
      ) WHERE selected=1'''


def prepare_threshold(cfg,stage):
    src=Path(cfg['baseline_main']);out=Path(cfg['main'])
    if out.exists():raise FileExistsError(out)
    out.parent.mkdir(parents=True,exist_ok=True)
    c=duckdb.connect();c.execute("SET threads=6; SET memory_limit='40GB'")
    c.read_parquet(str(src)).create_view('baseline')
    c.execute('CREATE VIEW threshold08 AS '+threshold_query('baseline'))
    stage('threshold08 classify original matched entries without exclusions')
    n,cnt,bad=c.execute('''SELECT count(*),count(DISTINCT row_id),count(*) FILTER(WHERE
      remote_share_single IS NULL OR remote_share_single<0 OR remote_share_single>1
      OR eligible_sharp<>CASE WHEN remote_share_single>=.8 THEN 1 ELSE 0 END)
      FROM threshold08''').fetchone()
    if n!=cnt or bad:raise ValueError('Threshold or row_id check failed')
    flow=c.execute('''SELECT b.eligible_sharp baseline_treatment,t.eligible_sharp treatment08,
      count(*) n,min(t.remote_share_single) min_share,max(t.remote_share_single) max_share
      FROM baseline b JOIN threshold08 t USING(row_id) GROUP BY 1,2 ORDER BY 1,2''').fetchall()
    stage('threshold08 export isolated main',rows=n)
    c.execute('COPY threshold08 TO '+q(out)+" (FORMAT PARQUET,COMPRESSION 'snappy')")
    assert pq.ParquetFile(out).metadata.num_rows==n==pq.ParquetFile(src).metadata.num_rows
    # Data are identical except the explicitly redefined current/previous T.
    columns=[x[0] for x in c.execute('DESCRIBE baseline').fetchall()]
    c.read_parquet(str(out)).create_view('published')
    mismatch=c.execute('SELECT count(*) FROM baseline b JOIN published t USING(row_id) WHERE '+
      ' OR '.join(f'b."{x}" IS DISTINCT FROM t."{x}"' for x in columns
                  if x not in ['eligible_sharp','prev_eligible_sharp'])).fetchone()[0]
    assert mismatch==0
    write_json(cfg['prepare_validation'],dict(status='PASS',spec='threshold08',window_months=3,
      threshold=.8,control='share<.8; no exclusions',rows=n,unique_row_id=cnt,
      unchanged_columns_mismatches=mismatch,
      treatment_transition=[dict(zip(['baseline_treatment','treatment08','n','min_share','max_share'],r)) for r in flow],
      source=str(src.resolve()),output=str(out),created_utc=datetime.now(timezone.utc).isoformat()))
    stage('threshold08 preparation complete',rows=n)


def merge_module():
    p=Path(__file__).with_name('2_1_merge_datasets.py')
    spec=importlib.util.spec_from_file_location('step7_shared_merge',p)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    return m


def window6_preflight(cfg):
    """Metadata only. No positions/postings data read and no upstream rebuild."""
    m=merge_module();sources={}
    for key in ['cache_base','cache_history']:
        p=Path(cfg[key]);st=json.loads(Path(str(p)+'.state.json').read_text())
        assert st['history_complete'] and st['model_complete'] and st['window_months']==3
        sources[key]=dict(path=str(p),bytes=p.stat().st_size,mtime_ns=p.stat().st_mtime_ns,
                          state_sha256=hashlib.sha256(Path(str(p)+'.state.json').read_bytes()).hexdigest())
    history=json.loads(Path(cfg['cache_history']+'.state.json').read_text())
    mc=m.load_config();mc.update(cfg.get('merge_source_overrides',{}))
    qs={k:m.select_sql(v) for k,v in m.queries(mc,6).items()}
    assert history['tables']['entries_outcomes']['sql_sha256']==m.digest(qs['entries_outcomes'])
    assert history['tables']['prestige_parent']['sql_sha256']==m.digest(qs['prestige_parent'])
    # Already-computed company metrics are reused; raw lookup complements use the
    # same input snapshot only when additional IDs require lookup records.
    for key in ['postings_monthly','prestige_parent','size_parent','size_entity','user_glob','company_mapping_glob']:
        expected=history['model_sources'][key]
        current=sorted(glob.glob(mc[key]))
        assert current==[x['path'] for x in expected],('source file set changed',key)
        for e in expected:
            p=Path(e['path']);assert p.stat().st_size==e['bytes'] and p.stat().st_mtime_ns==e['mtime_ns'],p
    free=shutil.disk_usage(Path(cfg['work_db']).parent).free
    if free<800_000_000_000:raise RuntimeError('Insufficient disk margin for window6 preflight')
    if not cfg.get('allow_new_id_lookups',False):
        raise RuntimeError('window6 preflight requires explicit permission for conditional new-ID lookup complements')
    result=dict(status='PASS',sources=sources,free_disk_bytes=free,memory_limit=cfg.get('memory_limit','180GB'),
      max_temp_size=cfg.get('max_temp_size','2TB'),threads=6,complete_history_rebuilt=False,
      RAW_positions_postings_read=False,PageRank_or_size_rebuilt=False,
      matching='reuse all 0..3-month matches; only unmatched necessary current/predecessor keys search months 4..6',
      lookup_scope='existing cached keys reused; approved new IDs only may read individual_user/company_mapping',
      previous_flags='same stored predecessor key, including foreign/older previous jobs',
      shared_SQL=[k for k in ['entries_with_window','entries_treatment','entries_treatment_with_prevflags',
                             'modeling_table_full','modeling_table_core','modeling_table_core_with_company','modeling_table_final']])
    write_json(cfg['preflight_output'],result)
    return m,mc,qs,history,result


def prepare_window6(cfg,stage):
    m,mc,qs,old,preflight=window6_preflight(cfg)
    out=Path(cfg['main']);work=Path(cfg['work_db']);spill=Path(cfg['temp_dir'])
    if out.exists():raise FileExistsError(out)
    out.parent.mkdir(parents=True,exist_ok=True);spill.mkdir(parents=True,exist_ok=True)
    sp=Path(str(work)+'.state.json');st=json.loads(sp.read_text()) if sp.exists() else {}
    contract=m.digest(dict(sources=preflight['sources'],sql=qs,scope=m.COHORT,months=6))
    if st.get('contract',contract)!=contract:raise ValueError('Window6 cache contract changed')
    st['contract']=contract
    c=duckdb.connect(str(work))
    try:
        c.execute("SET threads=6; SET memory_limit="+q(cfg.get('memory_limit','180GB')))
        c.execute('SET temp_directory='+q(spill));c.execute('SET max_temp_directory_size='+q(cfg.get('max_temp_size','2TB')))
        c.execute('ATTACH '+q(cfg['cache_base'])+' AS reuse_source (READ_ONLY)')
        if cfg['cache_history']!=cfg['cache_base']:
            c.execute('ATTACH '+q(cfg['cache_history'])+' AS history_source (READ_ONLY)');hist='history_source'
        else:hist='reuse_source'
        cache=m.Cache(c,st,sp,stage)
        cache.table('target_entries',f'SELECT * FROM {hist}.main.entries_outcomes WHERE '+m.COHORT)
        # Both current and actual previous jobs are needed. Never filter previous
        # country/year, and never derive this universe from matched window3 rows.
        cache.table('needed_jobs','''SELECT user_id,startdate,enddate,position_id,rcid,role_k50,country,metro_area FROM target_entries
          UNION SELECT user_id,prev_startdate,prev_enddate,prev_position_id,prev_rcid,prev_role_k50,prev_country,prev_metro_area
          FROM target_entries WHERE prev_startdate IS NOT NULL''')
        m.assert_unique_keys(c,'needed_jobs',KEY,allow_null=True)
        cache.view('postings_monthly','SELECT * FROM reuse_source.main.postings_monthly')
        cache.table('known_nearest','SELECT p.* FROM reuse_source.main.posting_nearest p SEMI JOIN needed_jobs j ON '+key_equal('p','j'))
        cache.table('missing_jobs','SELECT j.* FROM needed_jobs j ANTI JOIN known_nearest p ON '+key_equal('j','p'))
        cache.table('additional_nearest',incremental_nearest_sql())
        cache.view('posting_nearest','SELECT * FROM known_nearest UNION ALL SELECT * FROM additional_nearest')
        m.assert_unique_keys(c,'posting_nearest',KEY,allow_null=True)
        cache.view('entries_outcomes','SELECT * FROM target_entries')
        for name in ['entries_with_window','entries_treatment','entries_treatment_with_prevflags']:
            cache.view(name,qs[name])
        cache.table('core_entries','SELECT * FROM entries_treatment_with_prevflags WHERE '+m.CORE_WHERE)
        core=st['tables']['core_entries']['rows']
        cache.table('core_users','SELECT DISTINCT user_id FROM core_entries')
        cache.table('missing_profile_users','SELECT u.user_id FROM core_users u ANTI JOIN reuse_source.main.user_profile_latest p USING(user_id)')
        missing_users=st['tables']['missing_profile_users']['rows']
        if missing_users:
            if not cfg.get('allow_new_id_lookups'):raise RuntimeError('Additional profile lookup permission required')
            raw=qs['user_profile_raw'];assert raw.count('FROM core_users')==1
            cache.view('user_profile_raw',raw.replace('FROM core_users','FROM missing_profile_users'))
            cache.view('user_profile',qs['user_profile'])
            cache.table('profile_delta',qs['user_profile_latest'])
        else:cache.table('profile_delta','SELECT * FROM reuse_source.main.user_profile_latest WHERE FALSE')
        cache.view('user_profile_latest','''SELECT p.* FROM reuse_source.main.user_profile_latest p
          SEMI JOIN core_users u USING(user_id) UNION ALL SELECT * FROM profile_delta''')
        m.assert_unique_keys(c,'user_profile_latest',['user_id'])
        cache.view('modeling_table_full',qs['modeling_table_full'])
        cache.table('modeling_table_core',qs['modeling_table_core']);cache.check_count('modeling_table_core',core)
        cache.table('needed_entity_ids','''SELECT CAST(rcid AS BIGINT) rcid FROM modeling_table_core WHERE rcid IS NOT NULL
          UNION SELECT CAST(prev_rcid AS BIGINT) FROM modeling_table_core WHERE prev_rcid IS NOT NULL''')
        cache.table('new_entity_ids',f'''SELECT n.rcid FROM needed_entity_ids n
          ANTI JOIN {hist}.main.needed_entity_ids old USING(rcid)''')
        new_entities=st['tables']['new_entity_ids']['rows']
        if new_entities:
            if not cfg.get('allow_new_id_lookups'):raise RuntimeError('Additional company lookup permission required')
            raw=qs['company_mapping'];assert raw.count('FROM needed_entity_ids')==1
            cache.table('mapping_delta',raw.replace('FROM needed_entity_ids','FROM new_entity_ids'))
        else:cache.table('mapping_delta',f'SELECT * FROM {hist}.main.company_mapping WHERE FALSE')
        cache.view('company_mapping',f'''SELECT p.* FROM {hist}.main.company_mapping p
          SEMI JOIN needed_entity_ids n USING(rcid) UNION ALL SELECT * FROM mapping_delta''')
        m.assert_unique_keys(c,'company_mapping',['rcid'])
        cache.table('modeling_table_core_with_company',qs['modeling_table_core_with_company'])
        cache.check_count('modeling_table_core_with_company',core)
        cache.view('prestige_parent','SELECT * FROM reuse_source.main.prestige_parent')
        for level,idfield in [('parent','resolved_ultimate_parent_rcid'),('entity','rcid')]:
            prev='prev_resolved_ultimate_parent_rcid' if level=='parent' else 'prev_rcid'
            cache.table('needed_'+level+'_sizes',f'''SELECT CAST({idfield} AS BIGINT) AS company_id,CAST(entry_year AS BIGINT) AS "year"
              FROM modeling_table_core_with_company WHERE {idfield} IS NOT NULL
              UNION SELECT CAST({prev} AS BIGINT),CAST(prev_year AS BIGINT)
              FROM modeling_table_core_with_company WHERE {prev} IS NOT NULL AND prev_year IS NOT NULL''')
            cache.table('size_'+level,qs['size_'+level]);m.assert_unique_keys(c,'size_'+level,['company_id','year'])
        cache.table('modeling_table_final','SELECT ROW_NUMBER() OVER(ORDER BY user_id,startdate,enddate,position_id) row_id,m.* FROM ('+qs['modeling_table_final']+') m')
        cache.check_count('modeling_table_final',core);m.assert_unique_keys(c,'modeling_table_final',KEY,allow_null=True)
        c.read_parquet(cfg['baseline_main']).create_view('baseline')
        common=key_equal('b','n')
        omitted=c.execute('SELECT count(*) FROM baseline b ANTI JOIN modeling_table_final n ON '+common).fetchone()[0]
        assert omitted==0
        invariants=['eligible_sharp','treat_month','remote_share_single','posts_in_treat_month','prev_position_id','prev_startdate','prev_enddate',
          'prev_country','prev_role_k50','prev_seniority','prev_wage','log_wage_growth','promotion_at_entry','cross_metro_move',
          'curr_parent_headcount','prev_parent_headcount','curr_pagerank_z','prev_pagerank_z','naics2','prev_naics2','f_prob','ethnicity_predicted']
        changed=c.execute('SELECT count(*) FROM baseline b JOIN modeling_table_final n ON '+common+' WHERE '+
          ' OR '.join('b.'+v+' IS DISTINCT FROM n.'+v for v in invariants)).fetchone()[0]
        assert changed==0,('Unexpected change on existing matched entries',changed)
        bad=c.execute('''SELECT count(*) FROM modeling_table_final WHERE country<>'United States'
          OR entry_year NOT BETWEEN 2020 AND 2024 OR has_sufficient_posts<>1 OR remote_share_single IS NULL
          OR eligible_sharp<>CASE WHEN remote_share_single>=.5 THEN 1 ELSE 0 END
          OR treat_month<win_start OR treat_month>win_end''').fetchone()[0]
        assert bad==0
        new_bad=c.execute('''SELECT count(*) FROM modeling_table_final n ANTI JOIN baseline b ON '''+key_equal('n','b')+
          ''' WHERE date_diff('month',treat_month,entry_month) NOT BETWEEN 4 AND 6''').fetchone()[0]
        assert new_bad==0
        by_t=c.execute('SELECT eligible_sharp,count(*) FROM modeling_table_final GROUP BY 1 ORDER BY 1').fetchall()
        by_year=m.small_rows(c,'SELECT entry_year,count(*) n,count(*) FILTER(WHERE eligible_sharp=1) treated FROM modeling_table_final GROUP BY 1 ORDER BY 1')
        coverage=m.small_rows(c,'''SELECT count(*) n,count(*) FILTER(WHERE user_profile_observed) profile_observed,
          count(curr_pagerank_z) curr_pagerank_valid,count(prev_pagerank_z) prev_pagerank_valid,
          count(*) FILTER(WHERE size_pair_observed) size_pair_observed FROM modeling_table_final''')[0]
        stage('window6 export validated main',rows=core)
        c.execute('COPY modeling_table_final TO '+q(out)+" (FORMAT PARQUET,COMPRESSION 'snappy')")
        assert pq.ParquetFile(out).metadata.num_rows==core
        report=dict(status='PASS',spec='window6',window_months=6,threshold=.5,rows=core,
          role_valid_cohort_rows=st['tables']['target_entries']['rows'],baseline_omitted=omitted,
          baseline_invariant_mismatches=changed,new_entries_outside_months4to6=new_bad,
          baseline_rows=pq.ParquetFile(cfg['baseline_main']).metadata.num_rows,
          treatment=[dict(eligible_sharp=a,n=b) for a,b in by_t],by_year=by_year,coverage=coverage,
          new_profile_users_requested=missing_users,new_profile_users_found=st['tables']['profile_delta']['rows'],
          new_company_ids_requested=new_entities,new_company_ids_found=st['tables']['mapping_delta']['rows'],
          recomputed='only matching/previous flags, new-ID lookup complements, final joins and row_id',
          history_PageRank_size_rebuilt=False,RAW_positions_postings_read=False,
          columns_compared_on_baseline=invariants,preflight=preflight)
        write_json(cfg['prepare_validation'],report);st['completed']=True;cache.save();c.execute('CHECKPOINT')
        stage('window6 main ready',rows=core)
    finally:c.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',required=True);p.add_argument('--stage-file')
    p.add_argument('--action',choices=['threshold08','preflight6','window6','c3'],required=True)
    a=p.parse_args();cfg=json.loads(Path(a.config).read_text())
    if a.action=='c3':prepare_c3(cfg,Stage(a.stage_file))
    elif a.action=='threshold08':prepare_threshold(cfg,Stage(a.stage_file))
    elif a.action=='preflight6':window6_preflight(cfg)
    else:prepare_window6(cfg,Stage(a.stage_file))

if __name__=='__main__':main()
