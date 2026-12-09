#!/usr/bin/env python3
"""Step11A only: aggregate accepted history and inspect fixed baseline exposures.

No regressions, RAW readers, IPW, geographic imputation or ambiguous SOC expansion.
Exposure candidate columns explicitly require researcher review before Step11B.
"""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse
import csv
import json
from pathlib import Path
import duckdb
from step10_common import q, save, load, stat, sha, guards, stage


def rows(c, sql):
    cur = c.execute(sql)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def csv_write(path, records):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not records:
        raise ValueError(f'Empty diagnostic without schema: {path}')
    with path.open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(records[0]), lineterminator='\n')
        w.writeheader()
        w.writerows(records)


def build_code_map(dn_path, walk_path):
    """Map only official antecedents with complete, unanimous rule classification.

    Even an unchanged numeric code may have merged antecedents. Do not give its
    identical 2010 spelling priority over the official 2019 crosswalk.
    """
    with open(dn_path, newline='', encoding='utf-8-sig') as f:
        dn_rows = list(csv.DictReader(f))
    dn = {}
    for x in dn_rows:
        k, v = x['onetsoccode'], int(x['teleworkable'])
        assert k not in dn and v in (0, 1), ('Bad DN key/value', k)
        dn[k] = v
    targets = {}
    with open(walk_path, newline='', encoding='utf-8-sig') as f:
        for x in csv.DictReader(f):
            old = x['O*NET-SOC 2010 Code']
            new = x['O*NET-SOC 2019 Code']
            targets.setdefault(new, set()).add(old)
    result = []
    for new, old in sorted(targets.items()):
        values = {dn[x] for x in old if x in dn}
        complete = all(x in dn for x in old)
        resolved = complete and len(values) == 1
        status = ('unanimous_complete_2019_crosswalk' if resolved else
                  'mixed_2010_classifications' if len(values) > 1 else
                  'incomplete_2010_classification')
        result.append(dict(onet_code=new, dn_rule_candidate=next(iter(values)) if resolved else None,
                           mapping_status=status, n_antecedents=len(old),
                           n_classified_antecedents=sum(x in dn for x in old),
                           antecedent_2010_codes=';'.join(sorted(old)),
                           also_present_as_2010_code=new in dn))
    return result


def transition_sql(source):
    # Preserve each accepted outcome's own missingness; no common complete case.
    return f"""SELECT prev_metro_area AS origin_metro, prev_role_k150 AS previous_k150,
      entry_year, COUNT(*) AS n_transitions,
      COUNT(log_wage_growth) AS n_wage, SUM(log_wage_growth) AS sum_log_wage_growth,
      SUM(log_wage_growth*log_wage_growth) AS sumsq_log_wage_growth,
      AVG(log_wage_growth) AS mean_log_wage_growth,
      COUNT(promotion_at_entry) AS n_promotion,
      SUM(promotion_at_entry)::BIGINT AS sum_promotion,
      AVG(promotion_at_entry) AS promotion_rate,
      COUNT(*) FILTER(WHERE metro_area IS NULL OR trim(metro_area)='') AS n_missing_destination_metro,
      COUNT(*) FILTER(WHERE metro_area IS DISTINCT FROM prev_metro_area) AS n_different_metro_keys,
      COUNT(DISTINCT metro_area) AS n_destination_metros,
      COUNT(*) FILTER(WHERE prev_rcid=rcid) AS n_same_entity
      FROM {source} GROUP BY 1,2,3"""


def baseline_cells_sql(source):
    return f"""SELECT metro_area AS origin_metro,role_k150 AS previous_k150,
      COUNT(*) AS n_baseline_starts,
      COUNT(*) FILTER(WHERE ultimate_parent_rcid>0) AS n_positive_parent_starts,
      COUNT(*) FILTER(WHERE ultimate_parent_rcid IS NULL) AS n_null_parent_starts,
      COUNT(*) FILTER(WHERE ultimate_parent_rcid<=0) AS n_nonpositive_parent_starts,
      COUNT(*) FILTER(WHERE rcid>0) AS n_positive_entity_starts,
      COUNT(DISTINCT ultimate_parent_rcid) FILTER(WHERE ultimate_parent_rcid>0) AS n_parent_employers,
      COUNT(DISTINCT rcid) FILTER(WHERE rcid>0) AS n_entity_employers,
      -LN(1+COUNT(DISTINCT ultimate_parent_rcid) FILTER(WHERE ultimate_parent_rcid>0))
        AS thin_parent_observed_candidate
      FROM {source} GROUP BY 1,2"""


def usable(m='origin_metro', o='previous_k150'):
    return f"{m} IS NOT NULL AND trim({m})<>'' AND {o} IS NOT NULL AND trim({o})<>''"


def run(cfg):
    guards(cfg)
    out, data = Path(cfg['out']), Path(cfg['data'])
    c = duckdb.connect(cfg['cache'])
    c.execute('SET threads=' + str(cfg['threads']))
    c.execute('SET memory_limit=' + q(cfg['memory_limit']))
    c.execute('SET max_temp_directory_size=' + q(cfg['spill_limit']))
    c.execute('SET temp_directory=' + q(cfg['temp_dir']))
    for name, path in [('transitions', cfg['transitions']), ('baseline', cfg['baseline'])]:
        c.execute(f'CREATE OR REPLACE VIEW {name} AS SELECT * FROM read_parquet({q(path)})')
    def table(name, sql):
        # Resume only within one immutable config/source run. Never reuse other runs.
        done = Path(cfg['logs']) / (name + '.complete.json')
        if done.exists():
            assert load(done)['config_sha256'] == sha(cfg['config_path'])
            return
        stage(cfg, name, completed_substages=len(list(Path(cfg['logs']).glob('*.complete.json'))))
        c.execute(f'CREATE OR REPLACE TABLE {name} AS {sql}')
        c.execute('CHECKPOINT')
        save(done, dict(config_sha256=sha(cfg['config_path']), rows=c.execute(f'SELECT count(*) FROM {name}').fetchall()[0][0]))
    table('transition_year_checks', """SELECT entry_year,COUNT(*) AS n_transitions,
      COUNT(log_wage_growth) AS n_wage,COUNT(promotion_at_entry) AS n_promotion,
      COUNT(*) FILTER(WHERE country<>'United States' OR prev_country<>'United States'
        OR country IS NULL OR prev_country IS NULL) AS bad_country,
      COUNT(*) FILTER(WHERE entry_year<2015 OR entry_year>2024
        OR entry_year IS DISTINCT FROM year(startdate)) AS bad_year,
      COUNT(*) FILTER(WHERE NOT isfinite(log_wage_growth)) AS nonfinite_wage_outcomes,
      COUNT(*) FILTER(WHERE log_wage_growth IS DISTINCT FROM
        CASE WHEN entry_wage>0 AND prev_wage>0 THEN ln(entry_wage)-ln(prev_wage) ELSE NULL END) AS wage_definition_mismatch,
      COUNT(*) FILTER(WHERE promotion_at_entry IS DISTINCT FROM
        CASE WHEN seniority IS NOT NULL AND prev_seniority IS NOT NULL
        THEN CASE WHEN seniority>prev_seniority THEN 1 ELSE 0 END ELSE NULL END) AS promotion_definition_mismatch,
      COUNT(*) FILTER(WHERE prev_startdate>startdate) AS future_predecessor,
      COUNT(*) FILTER(WHERE prev_metro_area IS NULL OR trim(prev_metro_area)='') AS missing_origin_metro,
      COUNT(*) FILTER(WHERE metro_area IS NULL OR trim(metro_area)='') AS missing_destination_metro,
      COUNT(*) FILTER(WHERE prev_role_k150 IS NULL OR trim(prev_role_k150)='') AS missing_origin_k150,
      COUNT(*) FILTER(WHERE role_k150 IS NULL OR trim(role_k150)='') AS missing_destination_k150,
      COUNT(*) FILTER(WHERE log_wage_growth IS NOT NULL AND promotion_at_entry IS NULL) AS wage_only,
      COUNT(*) FILTER(WHERE log_wage_growth IS NULL AND promotion_at_entry IS NOT NULL) AS promotion_only
      FROM transitions GROUP BY 1 ORDER BY 1""")
    checks = rows(c, 'SELECT * FROM transition_year_checks ORDER BY entry_year')
    for x in checks:
        for k in ['bad_country','bad_year','nonfinite_wage_outcomes','wage_definition_mismatch',
                  'promotion_definition_mismatch','future_predecessor']:
            assert x[k] == 0, (k, x)
    assert sum(x['n_transitions'] for x in checks) == cfg['expected_transitions']
    table('baseline_year_checks', """SELECT entry_year,COUNT(*) AS n_starts,
      COUNT(*) FILTER(WHERE country IS DISTINCT FROM 'United States' OR entry_year<2015 OR entry_year>2019
        OR entry_year IS DISTINCT FROM year(startdate)) AS invalid_baseline,
      COUNT(*) FILTER(WHERE metro_area IS NULL OR trim(metro_area)='') AS missing_metro,
      COUNT(*) FILTER(WHERE role_k150 IS NULL OR trim(role_k150)='') AS missing_k150,
      COUNT(*) FILTER(WHERE onet_code IS NULL OR trim(onet_code)='') AS missing_onet,
      COUNT(*) FILTER(WHERE ultimate_parent_rcid IS NULL) AS missing_parent,
      COUNT(*) FILTER(WHERE ultimate_parent_rcid<=0) AS nonpositive_parent,
      COUNT(*) FILTER(WHERE rcid IS NULL OR rcid<=0) AS invalid_entity
      FROM baseline GROUP BY 1 ORDER BY 1""")
    base_checks = rows(c, 'SELECT * FROM baseline_year_checks ORDER BY entry_year')
    assert sum(x['n_starts'] for x in base_checks) == cfg['expected_baseline']
    assert all(x['invalid_baseline'] == 0 for x in base_checks)
    table('transition_cells_all', transition_sql('transitions'))
    table('baseline_cells_all', baseline_cells_sql('baseline'))
    table('composition', """SELECT role_k150 AS previous_k150,onet_code,COUNT(*) AS n_starts
      FROM baseline GROUP BY 1,2""")
    code_map = build_code_map(cfg['dn'], cfg['crosswalk'])
    csv_write(out / 'onet2019_dn_rule_mapping_candidates.csv', code_map)
    c.execute(f"CREATE OR REPLACE TABLE code_map AS SELECT * FROM read_csv({q(out/'onet2019_dn_rule_mapping_candidates.csv')},header=true, nullstr='')")
    assert c.execute('SELECT count(*)=count(DISTINCT onet_code) FROM code_map').fetchall()[0][0]
    table('composition_mapped', """SELECT a.*, b.dn_rule_candidate,
       COALESCE(b.mapping_status,'not_in_2019_crosswalk') AS mapping_status,
       b.n_antecedents,b.n_classified_antecedents
       FROM composition a LEFT JOIN code_map b USING(onet_code)""")
    assert c.execute('SELECT (SELECT count(*) FROM composition)=(SELECT count(*) FROM composition_mapped)').fetchall()[0][0]
    table('remoteability', """SELECT previous_k150,SUM(n_starts)::BIGINT AS n_baseline_starts,
       COALESCE(SUM(n_starts) FILTER(WHERE dn_rule_candidate IS NOT NULL),0)::BIGINT AS n_mapped_starts,
       SUM(n_starts*dn_rule_candidate)::BIGINT AS n_teleworkable_starts,
       SUM(n_starts*dn_rule_candidate)::DOUBLE/NULLIF(SUM(n_starts) FILTER(WHERE dn_rule_candidate IS NOT NULL),0)
         AS remoteability_mapped_only_candidate,
       COALESCE(SUM(n_starts) FILTER(WHERE dn_rule_candidate IS NOT NULL),0)::DOUBLE/SUM(n_starts) AS mapping_coverage,
       'PENDING_RESEARCHER_REVIEW_indicator_crosswalk_missingness' AS approval_status
       FROM composition_mapped GROUP BY 1""")
    table('panel', f"""SELECT a.*,b.n_baseline_starts,b.n_parent_employers,
       b.n_null_parent_starts,b.n_nonpositive_parent_starts,
       CASE WHEN b.n_parent_employers>0 THEN b.thin_parent_observed_candidate END AS thin_parent_observed_candidate,
       r.remoteability_mapped_only_candidate,r.mapping_coverage,
       b.n_parent_employers>0 AS baseline_parent_supported,
       CASE WHEN a.origin_metro IS NULL OR trim(a.origin_metro)='' THEN 'missing_origin_metro'
            WHEN a.previous_k150 IS NULL OR trim(a.previous_k150)='' THEN 'missing_origin_k150'
            ELSE 'named_origin_key_requires_metro_inventory_review' END AS geographic_status,
       'NOT_APPROVED_FOR_STEP11B' AS estimation_status
       FROM transition_cells_all a LEFT JOIN baseline_cells_all b
       ON a.origin_metro=b.origin_metro AND a.previous_k150=b.previous_k150
       LEFT JOIN remoteability r ON a.previous_k150=r.previous_k150""")
    stage(cfg, 'small aggregate validation and diagnostics')
    assert c.execute('SELECT count(*)=(SELECT count(*) FROM transition_cells_all) FROM panel').fetchall()[0][0]
    assert c.execute('SELECT sum(n_transitions) FROM panel').fetchall()[0][0] == cfg['expected_transitions']
    assert c.execute('SELECT sum(n_baseline_starts) FROM baseline_cells_all').fetchall()[0][0] == cfg['expected_baseline']
    assert c.execute('SELECT sum(n_starts) FROM composition_mapped').fetchall()[0][0] == cfg['expected_baseline']
    for t, keys in [('panel','origin_metro,previous_k150,entry_year'),('baseline_cells_all','origin_metro,previous_k150'),('remoteability','previous_k150')]:
        assert c.execute(f'SELECT count(*) FROM (SELECT {keys},count(*) AS n FROM {t} GROUP BY {keys} HAVING n>1)').fetchall()[0][0] == 0
    for x in checks:
        y = rows(c, f"SELECT SUM(n_transitions) AS n_transitions,SUM(n_wage) AS n_wage,SUM(n_promotion) AS n_promotion FROM panel WHERE entry_year={x['entry_year']}")[0]
        assert all(int(y[k]) == x[k] for k in y)
    outputs = {}
    for table_name, name in [('panel','transition_outcomes_metro_k150_year'),
                             ('baseline_cells_all','market_thickness_metro_k150'),
                             ('remoteability','remoteability_k150')]:
        p = data / (name+'.parquet')
        assert not p.exists(), ('Do not overwrite artifact', p)
        c.execute(f'COPY (SELECT * FROM {table_name}) TO {q(p)} (FORMAT PARQUET, COMPRESSION ZSTD)')
        outputs[name] = dict(path=str(p), rows=c.execute(f'SELECT count(*) FROM {table_name}').fetchall()[0][0], **stat(p))
    diagnostics = {
      'transitions_by_year': 'SELECT * FROM transition_year_checks ORDER BY entry_year',
      'baseline_starts_by_year': 'SELECT * FROM baseline_year_checks ORDER BY entry_year',
      'remoteability_k150_coverage': 'SELECT * FROM remoteability ORDER BY mapping_coverage,previous_k150',
      'onet_k150_composition_mapping': 'SELECT * FROM composition_mapped ORDER BY previous_k150,onet_code',
      'remoteability_mapping_status': 'SELECT mapping_status,sum(n_starts)::BIGINT AS n_starts,count(*) AS k150_onet_pairs FROM composition_mapped GROUP BY 1 ORDER BY 1',
      'origin_metro_inventory': 'SELECT origin_metro,sum(n_transitions)::BIGINT AS n_transitions,sum(n_wage)::BIGINT AS n_wage,sum(n_promotion)::BIGINT AS n_promotion,count(DISTINCT previous_k150) AS n_k150,count(DISTINCT entry_year) AS n_years FROM panel GROUP BY 1 ORDER BY n_transitions DESC',
      'origin_occupation_inventory': 'SELECT previous_k150,sum(n_transitions)::BIGINT AS n_transitions,sum(n_wage)::BIGINT AS n_wage,sum(n_promotion)::BIGINT AS n_promotion,count(DISTINCT origin_metro) AS n_metros,count(DISTINCT entry_year) AS n_years FROM panel GROUP BY 1 ORDER BY 1',
      'cell_year_support': f'''SELECT entry_year,count(*) AS n_cells,
         count(DISTINCT origin_metro) AS n_origin_metros,count(DISTINCT previous_k150) AS n_previous_k150,
         sum(n_transitions)::BIGINT AS n_transitions,sum(n_wage)::BIGINT AS n_wage,
         sum(n_promotion)::BIGINT AS n_promotion,
         sum(n_wage) FILTER(WHERE baseline_parent_supported)::BIGINT AS n_wage_parent_supported,
         sum(n_promotion) FILTER(WHERE baseline_parent_supported)::BIGINT AS n_promotion_parent_supported,
         count(*) FILTER(WHERE n_wage>0) AS cells_wage,count(*) FILTER(WHERE n_promotion>0) AS cells_promotion,
         min(n_wage) AS min_n_wage,median(n_wage) AS median_n_wage,max(n_wage) AS max_n_wage,
         min(n_promotion) AS min_n_promotion,median(n_promotion) AS median_n_promotion,max(n_promotion) AS max_n_promotion,
         sum(sum_log_wage_growth)/nullif(sum(n_wage),0) AS mean_wage,
         sum(sum_promotion)::DOUBLE/nullif(sum(n_promotion),0) AS promotion_rate
         FROM panel WHERE {usable()} GROUP BY 1 ORDER BY 1''',
      'baseline_thickness_summary': f'''SELECT count(*) AS n_named_market_cells,
         sum(n_baseline_starts)::BIGINT AS n_starts,sum(n_null_parent_starts)::BIGINT AS n_null_parent_starts,
         sum(n_nonpositive_parent_starts)::BIGINT AS n_nonpositive_parent_starts,
         count(*) FILTER(WHERE n_parent_employers=0) AS no_parent_cells,
         min(n_parent_employers) AS min_parent,median(n_parent_employers) AS median_parent,
         quantile_cont(n_parent_employers,.9) AS p90_parent,max(n_parent_employers) AS max_parent,
         count(*) FILTER(WHERE n_parent_employers<=5) AS cells_parent_le5
         FROM baseline_cells_all WHERE {usable()}''',
      'pretrend_2018_2019_support': f'''SELECT count(*) AS union_cells,
         count(*) FILTER(WHERE n18_w>0 AND n19_w>0) AS cells_both_wage,
         count(*) FILTER(WHERE n18_p>0 AND n19_p>0) AS cells_both_promotion,
         sum(n18_w)::BIGINT AS n2018_wage,sum(n19_w)::BIGINT AS n2019_wage,
         sum(n18_p)::BIGINT AS n2018_promotion,sum(n19_p)::BIGINT AS n2019_promotion
         FROM (SELECT origin_metro,previous_k150,
           max(n_wage) FILTER(WHERE entry_year=2018) AS n18_w,
           max(n_wage) FILTER(WHERE entry_year=2019) AS n19_w,
           max(n_promotion) FILTER(WHERE entry_year=2018) AS n18_p,
           max(n_promotion) FILTER(WHERE entry_year=2019) AS n19_p
           FROM panel WHERE entry_year IN (2018,2019) AND {usable()} GROUP BY 1,2)'''
    }
    for name, sql in diagnostics.items():
        csv_write(out / (name+'.csv'), rows(c, sql))
    # Two small descriptive outcome-specific tables; no worker level artifact.
    for outcome, n, total, mean in [('wage','n_wage','sum_log_wage_growth','mean_log_wage_growth'),
                                     ('promotion','n_promotion','sum_promotion','promotion_rate')]:
        p = data / ('panel_'+outcome+'_candidate.parquet')
        assert not p.exists()
        c.execute(f'''COPY (SELECT origin_metro,previous_k150,entry_year,{n} AS n_valid,{total} AS outcome_sum,
         {mean} AS outcome_mean,thin_parent_observed_candidate,remoteability_mapped_only_candidate,
         mapping_coverage,baseline_parent_supported,estimation_status FROM panel
         WHERE {usable()} AND {n}>0) TO {q(p)} (FORMAT PARQUET,COMPRESSION ZSTD)''')
        outputs[outcome+'_candidate'] = dict(path=str(p), **stat(p))
    guards(cfg)
    save(out/'input_manifest.json', dict(run_id=cfg['run_id'], inputs={p:stat(p) for p in [cfg['transitions'],cfg['baseline']]},
         history_contract='double_US_2015_2024_deterministic_spells', outputs=outputs,
         unit='origin prev_metro_area x prev_role_k150 x entry_year',
         outcome_missingness='separate valid sums/counts; no zero filled absent cells',
         exposure_status='CANDIDATES ONLY pending researcher indicator/crosswalk, mapped-only renormalization, parent missing handling, geography review',
         ready_for_step11b=False, regression_executed=False))
    save(Path(cfg['logs'])/'validation.json', dict(status='PASS_INPUT_PREPARATION_CONDITIONAL_EXPOSURES',
         transition_count_conserved=cfg['expected_transitions'], baseline_count_conserved=cfg['expected_baseline'],
         cell_keys_unique=True, lookup_cardinality='many-to-one/no expansion',
         separate_outcome_counts=True, input_and_accepted_result_guards='PASS', regression_executed=False))
    c.close()
    stage(cfg, 'Step11A aggregation complete; exposure/model design pending review')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', required=True)
    a = p.parse_args()
    cfg = load(a.config)
    cfg['config_path'] = a.config
    run(cfg)
