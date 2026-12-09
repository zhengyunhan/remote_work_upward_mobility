"""Original numerical summaries for descriptive figures, without artwork assembly."""
from pathlib import Path
import sys
ROOT=next(p for p in Path(__file__).resolve().parents if (p/'run.py').exists())
for p in (ROOT/'code').glob('*'):
 if p.is_dir():sys.path.insert(0,str(p))
import numpy as np
import pandas as pd
from step12_common import guards,load,save,sqlpath,stage
OUTCOMES=['log_wage_growth','promotion_at_entry','curr_pagerank_z','curr_parent_headcount','cross_metro_move']
ALIASES = {
 'georgia nonmetropolitan area (united states)': 'georgia nonmetropolitan area',
 'long beach metropolitan area': 'los angeles metropolitan area',
 'anaheim metropolitan area': 'los angeles metropolitan area',
 'fort lauderdale metropolitan area': 'miami metropolitan area',
 'fort worth metropolitan area': 'dallas metropolitan area',
 'tacoma metropolitan area': 'seattle metropolitan area',
 'west palm beach metropolitan area': 'miami metropolitan area'}
def connect(cfg):
 import duckdb
 c=duckdb.connect(str(Path(cfg['temp'])/'descriptives.duckdb'))
 c.execute('SET threads=6');c.execute("SET memory_limit='32GB'")
 c.execute("SET max_temp_directory_size='200GB'")
 c.execute("SET temp_directory='"+str(Path(cfg['temp'])/'spill').replace("'","''")+"'")
 return c
def descriptives(cfg):
 guards(cfg);o=Path(cfg['out']);d=o/'descriptives';c=connect(cfg)
 stage(cfg,'original_main_descriptives_narrow_read')
 fields=['eligible_sharp','entry_month','entry_year','country','log_wage_growth','promotion_at_entry',
  'cross_metro_move','curr_pagerank_z','curr_parent_headcount','prev_metro_area','metro_area',
  'role_k50','job_category','entry_wage','naics2']
 c.execute('CREATE TABLE IF NOT EXISTS main_narrow AS SELECT '+','.join(fields)+' FROM read_parquet('+sqlpath(cfg['main'])+')')
 n,bad=c.execute("SELECT count(*), count(*) FILTER(WHERE country IS DISTINCT FROM 'United States' OR entry_year NOT BETWEEN 2020 AND 2024 OR eligible_sharp IS NULL OR eligible_sharp NOT IN(0,1)) FROM main_narrow").fetchone()
 assert n==40658309 and bad==0,(n,bad)
 rows=[]
 for outcome in OUTCOMES:
  from figure2_helpers import statistic_spec
  expression,reported_outcome=statistic_spec(outcome)
  table=c.execute('''SELECT date_trunc('quarter',entry_month)::DATE bin_start,eligible_sharp,
   avg('''+expression+''') avg,stddev_samp('''+expression+''') sd,count(*) n
   FROM main_narrow WHERE entry_month IS NOT NULL AND '''+outcome+''' IS NOT NULL
   GROUP BY 1,2 ORDER BY 1,2''').df()
  table['outcome']=reported_outcome;table['se']=table.sd/np.sqrt(table.n)
  table['ci_low']=table.avg-1.96*table.se;table['ci_high']=table.avg+1.96*table.se
  rows.append(table)
 quarter=pd.concat(rows,ignore_index=True);quarter.to_csv(d/'Figure2_quarterly_descriptives.csv',index=False)
 # Separate copy of the same saved log-size rows for the figure consumer; no recalculation.
 quarter.loc[quarter.outcome.eq('log1p_curr_parent_headcount')].to_csv(d/'Figure2_log_size_sidecar.csv',index=False)
 # Independent outcome counts on the SAME narrow table; never common complete cases.
 for y in OUTCOMES:
  expected=c.execute('SELECT count(*) FROM main_narrow WHERE entry_month IS NOT NULL AND '+y+' IS NOT NULL').fetchone()[0]
  assert int(quarter.loc[quarter.outcome==statistic_spec(y)[1],'n'].sum())==expected
 stage(cfg,'original_OD_aggregation_before_display_threshold')
 od=c.execute('''SELECT eligible_sharp::INT eligible,lower(trim(prev_metro_area)) prev,
  lower(trim(metro_area)) curr,count(*) n FROM main_narrow
  WHERE prev_metro_area IS NOT NULL AND metro_area IS NOT NULL GROUP BY 1,2,3''').df()
 original_n=int(od.n.sum())
 for col in ['prev','curr']:od[col]=od[col].replace(ALIASES)
 od=od.groupby(['eligible','prev','curr'],as_index=False).n.sum();assert int(od.n.sum())==original_n
 # Preserve the original PR exclusions; no new map/difference/gray threshold.
 mapping=pd.read_csv(Path(cfg['geographic_lookup']))
 import ast
 states=mapping.states.map(lambda x:ast.literal_eval(x) if isinstance(x,str) and x.startswith('[') else x)
 pr=set(mapping.loc[states.map(lambda x:isinstance(x,list) and 'PR' in x),'linkedin_msa_name'].str.strip().str.lower())
 assert pr
 before_pr=int(od.n.sum());od=od.loc[~od.prev.isin(pr)&~od.curr.isin(pr)].copy()
 totals=od.groupby(['eligible','prev'],as_index=False).n.sum().rename(columns={'n':'row_total'})
 od=od.merge(totals,on=['eligible','prev'],validate='m:1');od['share']=od.n/od.row_total
 assert not od.duplicated(['eligible','prev','curr']).any()
 np.testing.assert_allclose(od.groupby(['eligible','prev']).share.sum(),1,atol=1e-12)
 od.to_csv(d/'Figure1CD_OD_counts_before_MIN_SHARE.csv',index=False)
 within=od.loc[od.prev==od.curr].groupby(['eligible','prev']).n.sum().rename('within')
 nodes=totals.set_index(['eligible','prev']).join(within).fillna({'within':0}).reset_index()
 nodes['out_cross']=nodes.row_total-nodes.within
 nodes['retention']=np.where(nodes.row_total>0,nodes.within/nodes.row_total,np.nan)
 nodes.to_csv(d/'Figure1CD_origin_retention.csv',index=False)
 # Existing SI role/industry summaries: preserve each original WHERE clause.
 role=c.execute('''SELECT role_k50,job_category,count(*) n_role,sum(eligible_sharp) n_remote_eligible,
  avg(entry_wage) avg_wage FROM main_narrow WHERE role_k50 IS NOT NULL AND job_category IS NOT NULL
  AND eligible_sharp IS NOT NULL AND entry_wage IS NOT NULL GROUP BY 1,2''').df()
 assert role.groupby('role_k50').job_category.nunique().max()==1
 role['share_of_positions_pct']=100*role.n_role/role.n_role.sum()
 role['share_remote_eligible_pct']=100*role.n_remote_eligible/role.n_role
 role.sort_values('n_role',ascending=False).to_csv(d/'SI_occupation_composition.csv',index=False)
 stage(cfg,'original_posting_map_counts_with_global_country_mode')
 # Exactly the old country mode is based on monthly CELL counts, not ad weights,
 # over the complete monthly source. The map's counts use the paper's 2020-24.
 c.execute('''CREATE TABLE IF NOT EXISTS metro_country AS SELECT lower(trim(metro_area)) key,
  lower(trim(country)) country,count(*) mode_cell_count,
  sum(WFH_fully_remote+WFH_territory_remote+WFH_temporary_remote+WFH_partial_office)
   FILTER(WHERE year BETWEEN 2020 AND 2024) remote_numer_sum,
  sum(WFH_fully_office+WFH_fully_remote+WFH_territory_remote+WFH_temporary_remote+WFH_partial_office)
   FILTER(WHERE year BETWEEN 2020 AND 2024) total_posts_sum
  FROM read_parquet('''+sqlpath(cfg['postings'])+''') WHERE metro_area IS NOT NULL GROUP BY 1,2''')
 geo=c.execute('''WITH ranked AS (SELECT *,row_number() OVER(PARTITION BY key
  ORDER BY mode_cell_count DESC,country) rn FROM metro_country)
  SELECT * EXCLUDE(rn) FROM ranked WHERE rn=1 AND country='united states'
  AND total_posts_sum IS NOT NULL ORDER BY key''').df()
 raw_total=float(geo.total_posts_sum.sum());geo['key']=geo.key.replace(ALIASES)
 geo=geo.groupby('key',as_index=False)[['remote_numer_sum','total_posts_sum']].sum()
 assert float(geo.total_posts_sum.sum())==raw_total
 geo['remote_share']=geo.remote_numer_sum/geo.total_posts_sum
 geo['meets_original_MIN_POSTS_10']=geo.total_posts_sum>=10
 assert geo.remote_share.between(0,1).all() and geo.key.is_unique
 geo.to_csv(d/'Figure1A_metro_posting_counts.csv',index=False)
 save(d/'descriptive_validation.json',dict(status='PASS',main_rows=n,
  original_main_query_scope='Published strict current-US 2020-24 matched main; no IPW completeness or weights',
  outcome_specific_N=True,quarter_rows=len(quarter),original_OD_aggregated_entries=original_n,
  OD_before_PR=before_pr,OD_after_PR=int(od.n.sum()),OD_keys=len(od),origin_rows=len(nodes),
  no_missing_retention_filled_zero=True,row_normalization_before_MIN_SHARE=True,
  map_MIN_SHARE=.01,map_MIN_POSTS=10,posting_map_keys=len(geo),posting_map_posts=raw_total,
  posting_mode_scope='Original all-source monthly-cell-count modal country; year restriction applies to map ad-count sums only',
  PhaseC_R27_difference_map_not_run=True,main_read='one necessary narrow projected cache; no RAW',
  monthly_read='one narrow aggregation of validated month table; no RAW',original_sources=[
   '3_1_descriptive_graph.ipynb','3_3_descriptive_dependent.ipynb','3_4_descriptive_move.ipynb','SI_role_summary_table.ipynb']))
 c.close();guards(cfg);stage(cfg,'original_descriptive_sources_complete',main_rows=n,OD_keys=len(od),posting_map_keys=len(geo))
if __name__=='__main__':
 import argparse
 p=argparse.ArgumentParser();p.add_argument('--config',required=True);a=p.parse_args();c=load(a.config)
 for key in ['out','logs','temp']:Path(c[key]).mkdir(parents=True,exist_ok=True)
 (Path(c['out'])/'descriptives').mkdir(exist_ok=True);descriptives(c)
