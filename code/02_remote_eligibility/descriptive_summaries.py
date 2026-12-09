# Pure code cells from the approved notebook; no outputs or legacy RAW cells.
import sys
from pathlib import Path
root=next(p for p in Path(__file__).resolve().parents if (p/'run.py').exists());sys.path.insert(0,str(root/'code/shared'))
ALIASES = {
 'georgia nonmetropolitan area (united states)': 'georgia nonmetropolitan area',
 'long beach metropolitan area': 'los angeles metropolitan area',
 'anaheim metropolitan area': 'los angeles metropolitan area',
 'fort lauderdale metropolitan area': 'miami metropolitan area',
 'fort worth metropolitan area': 'dallas metropolitan area',
 'tacoma metropolitan area': 'seattle metropolitan area',
 'west palm beach metropolitan area': 'miami metropolitan area'}
import os,json,csv,hashlib,math,shutil
from pathlib import Path
from datetime import datetime,timezone
import duckdb
from step10_common import load,save,sha,stat,guards,q

# Step6-only confirmed display alias; never mutate the accepted B6 consumer.
C2_MAP_ALIASES={**ALIASES,
 'winston salem metropolitan area':'winston-salem metropolitan area'}
COUNTS=['WFH_fully_office','WFH_partial_office','WFH_fully_remote','WFH_territory_remote','WFH_temporary_remote']
MAIN_COLS=['row_id','rcid','eligible_sharp','year_founded','entry_year','naics2','state','metro_area','prev_seniority',
 'curr_parent_headcount','curr_parent_size_observed','remote_share_single','posts_in_treat_month','treat_month']+COUNTS
REGIONS={
 'Northeast':'Connecticut|Maine|Massachusetts|New Hampshire|Rhode Island|Vermont|New Jersey|New York|Pennsylvania',
 'Midwest':'Illinois|Indiana|Michigan|Ohio|Wisconsin|Iowa|Kansas|Minnesota|Missouri|Nebraska|North Dakota|South Dakota',
 'South':'Delaware|District of Columbia|Florida|Georgia|Maryland|North Carolina|South Carolina|Virginia|West Virginia|Alabama|Kentucky|Mississippi|Tennessee|Arkansas|Louisiana|Oklahoma|Texas',
 'West':'Arizona|Colorado|Idaho|Montana|Nevada|New Mexico|Utah|Wyoming|Alaska|California|Hawaii|Oregon|Washington'}
ABBR=dict(zip('AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY'.split(),
 'Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming'.split('|')))
REGION_SOURCE='https://www.census.gov/programs-surveys/economic-census/guidance-geographies/levels.html'
def step6_region_lookup():
 names={s:region for region,states in REGIONS.items() for s in states.split('|')}
 assert len(names)==51 and len(ABBR)==51 and set(ABBR.values())==set(names)
 lookup=[dict(state_key=s.lower(),state_name=s,region=g,source=REGION_SOURCE) for s,g in names.items()]
 lookup += [dict(state_key=a.lower(),state_name=s,region=names[s],source=REGION_SOURCE) for a,s in ABBR.items()]
 lookup.append(dict(state_key='washington, d.c.',state_name='District of Columbia',region='South',source=REGION_SOURCE))
 assert len({x['state_key'] for x in lookup})==len(lookup)
 return lookup
def records(c,sql):
 z=c.execute(sql);return [dict(zip([x[0] for x in z.description],r)) for r in z.fetchall()]
def read(p):
 with Path(p).open(newline='') as f:return list(csv.DictReader(f))
def write(p,rows):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
 if p.exists():raise FileExistsError('Do not overwrite '+str(p))
 keys=list(dict.fromkeys(k for x in rows for k in x))
 with p.open('w',newline='') as f:
  z=csv.DictWriter(f,keys,lineterminator='\n');z.writeheader();z.writerows(rows)
def emit(c,cfg,name,sql,unit,denominator,missing):
 rows=records(c,sql)
 for x in rows:x.update(statistical_unit=unit,denominator_definition=denominator,missing_handling=missing,ATT_weighted=False)
 write(Path(cfg['out'])/name,rows);return rows
def stage(cfg,name,**extra):
 z=dict(stage=name,updated_at=datetime.now(timezone.utc).isoformat(),**extra)
 save(Path(cfg['logs'])/'stage.json',z);print(json.dumps(z),flush=True)
def connect(cfg):
 guards(cfg);c=duckdb.connect(cfg['cache']);c.execute('SET threads=6')
 for key,value in [('memory_limit','64GB'),('temp_directory',cfg['spill']),('max_temp_directory_size','300GB')]:c.execute('SET '+key+'='+q(value))
 return c
def raw_hist_quantile(rows,p,value='n_posts',frequency='frequency'):
 rows=sorted([x for x in rows if int(x[frequency])>0],key=lambda x:float(x[value]));n=sum(int(x[frequency]) for x in rows)
 if n==0:return None
 rank=(n-1)*p;lo=math.floor(rank);hi=math.ceil(rank);cur=0;a=b=None
 for x in rows:
  end=cur+int(x[frequency])
  if cur<=lo<end:a=float(x[value])
  if cur<=hi<end:b=float(x[value])
  cur=end
 return a+(rank-lo)*(b-a)
def hist_summary(hist,**extra):
 n=sum(int(x['frequency']) for x in hist);posts=sum(int(x['frequency'])*int(x['n_posts']) for x in hist)
 z=dict(**extra,n=n,sum_cell_size_over_statistical_units=posts,
  n_zero=sum(int(x['frequency']) for x in hist if int(x['n_posts'])==0),
  n_1=sum(int(x['frequency']) for x in hist if int(x['n_posts'])==1),
  n_2=sum(int(x['frequency']) for x in hist if int(x['n_posts'])==2),
  n_le2=sum(int(x['frequency']) for x in hist if int(x['n_posts'])<=2),
  n_le5=sum(int(x['frequency']) for x in hist if int(x['n_posts'])<=5))
 for k in ['n_zero','n_1','n_2','n_le2','n_le5']:z[k+'_share']=z[k]/n if n else None
 for p in [.25,.5,.75,.9,.99]:z['P'+str(int(p*100))]=raw_hist_quantile(hist,p)
 z.update(quantile_method='exact frequency histogram; linear/type7 equivalent to DuckDB quantile_cont',ATT_weighted=False)
 return z
def cell_view(c,source):
 c.execute('''CREATE OR REPLACE VIEW us_cells AS SELECT *,
 WFH_partial_office+WFH_fully_remote+WFH_territory_remote+WFH_temporary_remote remote_n,
 CASE WHEN total_posts=0 THEN 'undefined_n0' WHEN WFH_partial_office+WFH_fully_remote+WFH_territory_remote+WFH_temporary_remote=0 THEN '0'
 WHEN WFH_partial_office+WFH_fully_remote+WFH_territory_remote+WFH_temporary_remote=total_posts THEN '1'
 WHEN WFH_partial_office+WFH_fully_remote+WFH_territory_remote+WFH_temporary_remote<.5*total_posts THEN '(0,.5)' ELSE '[.5,1)' END share_bin
 FROM '''+source+''' WHERE lower(trim(country))='united states' AND year BETWEEN 2020 AND 2024''')
def cell_aggregates(c):
 # One scan of the accepted monthly source; grouping sets remain small.
 agg=['COUNT(*) frequency','COUNT(*) FILTER(WHERE total_posts>0) positive_cells','SUM(total_posts) classified_posts',
  'SUM(remote_n) remote_posts','SUM(diagnostic_n_postings) all_ads','SUM(diagnostic_n_unknown) unknown_including_missing',
  'SUM(diagnostic_n_missing_label) missing_label_ads',
  'SUM(remote_n/NULLIF(total_posts,0)) cell_remote_fraction_sum',
  'COUNT(*) FILTER(WHERE rcid IS NULL OR role_k50 IS NULL OR metro_area IS NULL) missing_matching_key_cells',
  'COUNT(*) FILTER(WHERE total_posts<0 OR NOT isfinite(total_posts) OR total_posts<>floor(total_posts) OR total_posts IS DISTINCT FROM '+ '+'.join(COUNTS)+
   ' OR diagnostic_n_postings<>total_posts+diagnostic_n_unknown OR diagnostic_n_unknown<diagnostic_n_missing_label OR remote_n<0 OR remote_n>total_posts) invalid_cells']
 for k in COUNTS:agg += ['SUM('+k+') '+k,'SUM('+k+'/NULLIF(total_posts,0)) '+k+'_cell_fraction_sum','COUNT(*) FILTER(WHERE '+k+'>0) '+k+'_cells_with_any']
 return 'SELECT year,total_posts n_posts,share_bin,GROUPING(year) g_year,GROUPING(total_posts) g_n,GROUPING(share_bin) g_share,'+','.join(agg)+''' FROM us_cells
 GROUP BY GROUPING SETS ((),(year),(total_posts),(share_bin),(share_bin,total_posts>=5))'''

def task_cells(cfg):
 c=connect(cfg);stage(cfg,'aggregate_US_monthly_cells_once')
 cell_view(c,'read_parquet('+q(cfg['monthly'])+')')
 # GROUPING SETS carry enough small sufficient statistics to avoid rescans.
 sql=cell_aggregates(c).replace('share_bin,GROUPING(year)',
  "share_bin,CASE WHEN GROUPING(total_posts>=5)=0 THEN (total_posts>=5)::VARCHAR ELSE 'all' END n_ge5,GROUPING(year)")
 c.execute('CREATE TABLE monthly_aggregates AS '+sql)
 a=records(c,'SELECT * FROM monthly_aggregates')
 overall=next(x for x in a if x['g_year']==x['g_n']==x['g_share']==1)
 assert all(x['invalid_cells']==0 for x in a)
 assert overall['all_ads']==overall['classified_posts']+overall['unknown_including_missing']
 overall['unknown_nonmissing_label_ads']=overall['unknown_including_missing']-overall['missing_label_ads']
 overall['cell_weighted_remote_share']=overall['cell_remote_fraction_sum']/overall['positive_cells']
 overall['posting_weighted_remote_share']=overall['remote_posts']/overall['classified_posts']
 overall.update(statistical_unit='unique validated monthly cell, or classified advertisement as labelled',
  cell_key='rcid,role_k50,country,metro_area,year,month; company excluded',
  scope='country US and years 2020-2024; no new geography mode or matching-key restriction',
  classification='unknown includes missing; missing subtracted only for unknown-nonmissing diagnostic; neither classified as on-site')
 write(Path(cfg['out'])/'cosmos_overall.csv',[overall])
 annual=[x for x in a if x['g_year']==0 and x['g_n']==x['g_share']==1]
 write(Path(cfg['out'])/'cosmos_annual.csv',annual)
 hist=[dict(n_posts=int(x['n_posts']),frequency=int(x['frequency'])) for x in a if x['g_year']==x['g_share']==1 and x['g_n']==0]
 write(Path(cfg['out'])/'cosmos_cell_size_histogram.csv',hist)
 summaries=[hist_summary(hist,population='all_US_monthly_cells',statistical_unit='unique monthly cell'),
  hist_summary([x for x in hist if x['n_posts']>0],population='positive_classified_monthly_cells',statistical_unit='unique monthly cell'),
  hist_summary([dict(n_posts=x['n_posts'],frequency=x['frequency']*x['n_posts']) for x in hist if x['n_posts']>0],
   population='classified_ads_weighted_by_their_cell_size',statistical_unit='classified advertisement')]
 write(Path(cfg['out'])/'cosmos_cell_size_summary.csv',summaries)
 bins=[x for x in a if x['g_year']==x['g_n']==1 and x['g_share']==0]
 for x in bins:
  denom=overall if x['n_ge5']=='all' else dict(frequency=sum(t['frequency'] for t in bins if t['n_ge5']==x['n_ge5']),
   classified_posts=sum(t['classified_posts'] for t in bins if t['n_ge5']==x['n_ge5']))
  x['cell_weighted_share']=x['frequency']/denom['frequency'] if denom['frequency'] else None
  x['posting_weighted_share']=x['classified_posts']/denom['classified_posts'] if denom['classified_posts'] else None
  x['cell_denominator']=denom['frequency'];x['classified_ad_denominator']=denom['classified_posts']
  x['statistical_unit']='unique cell frequency; classified-ad frequency separately';x['undefined_share_zero_classified_posts']=x['share_bin']=='undefined_n0'
 write(Path(cfg['out'])/'cosmos_remote_share_distribution.csv',bins)
 types=[]
 for k in COUNTS:
  types.append(dict(arrangement=k,classified_ad_count=overall[k],classified_ad_denominator=overall['classified_posts'],
   posting_weighted_share=overall[k]/overall['classified_posts'],
   cell_fraction_sum=overall[k+'_cell_fraction_sum'],positive_cell_denominator=overall['positive_cells'],
   cell_weighted_mean_fraction=overall[k+'_cell_fraction_sum']/overall['positive_cells'],
   cells_with_any=overall[k+'_cells_with_any'],cells_with_any_share=overall[k+'_cells_with_any']/overall['positive_cells'],
   note='cells may contain several arrangements; cells-with-any shares are nonexclusive; no dominant-cell classification',ATT_weighted=False))
 assert abs(sum(x['posting_weighted_share'] for x in types)-1)<1e-12
 assert abs(sum(x['cell_weighted_mean_fraction'] for x in types)-1)<1e-10
 write(Path(cfg['out'])/'cosmos_arrangements.csv',types)
 save(Path(cfg['out'])/'monthly_validation.json',dict(status='PASS',source_key_uniqueness='reuse accepted Step1A validation; no redundant full key audit',
  original_total_posts_denominator_retained=True,unknown_not_onsite=True,all_ads_conserved=True,
  zero_classified_cells_separate=True,one_narrow_monthly_scan=True))
 c.close();guards(cfg)

def task_prepare(cfg):
 c=connect(cfg);stage(cfg,'project_main_once_no_IPW_or_outcome_mask')
 assert c.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='entries'").fetchone()[0]==0
 c.execute('CREATE TABLE entries AS SELECT '+','.join(MAIN_COLS)+' FROM read_parquet('+q(cfg['main'])+')')
 z=records(c,'''SELECT count(*) n,count(DISTINCT row_id) unique_rows,sum(eligible_sharp=1) treated,
  sum(eligible_sharp=0) control,sum(eligible_sharp NOT IN (0,1) OR eligible_sharp IS NULL) invalid_treatment,
  sum(posts_in_treat_month<=0 OR NOT isfinite(posts_in_treat_month) OR posts_in_treat_month<>floor(posts_in_treat_month)
   OR abs(posts_in_treat_month-('''+'+'.join(COUNTS)+'''))>0
   OR abs(remote_share_single-('''+'+'.join(COUNTS[1:])+''')/posts_in_treat_month)>1e-14
   OR eligible_sharp<>(remote_share_single>=.5)::INTEGER) invalid_exposure FROM entries''')[0]
 expected=cfg.get('expected_main',dict(n=40658309,unique_rows=40658309,treated=1251940,control=39406369,invalid_treatment=0,invalid_exposure=0))
 assert z==expected,z
 save(Path(cfg['out'])/'main_cache_validation.json',dict(status='PASS',**z,
  no_IPW_or_wage_growth_filter=True,selected_posting_month_unchanged=True))
 c.close();guards(cfg)

def task_exposure(cfg):
 c=connect(cfg);stage(cfg,'selected_cell_exposure_job_entry_weighted_not_unique_cells')
 hist=records(c,'''SELECT eligible_sharp,CAST(posts_in_treat_month AS BIGINT) n_posts,count(*) frequency
 FROM entries GROUP BY 1,2 ORDER BY 1,2''')
 write(Path(cfg['out'])/'matched_cell_exposure_size_histogram.csv',hist)
 summary=[hist_summary([x for x in hist if x['eligible_sharp']==g],eligible_sharp=g,
  statistical_unit='matched job-entry record; repeated cell exposures retained',population='all_matched_entries_in_treatment') for g in [0,1]]
 summary+=[hist_summary(hist,eligible_sharp='all',statistical_unit='matched job-entry record',population='all_matched_entries')]
 write(Path(cfg['out'])/'matched_cell_exposure_size_summary.csv',summary)
 emit(c,cfg,'matched_cell_exposure_share_distribution.csv','''WITH a AS(SELECT eligible_sharp,
 CASE WHEN remote_share_single=0 THEN '0' WHEN remote_share_single=1 THEN '1'
 WHEN remote_share_single<.5 THEN '(0,.5)' ELSE '[.5,1)' END share_bin,
 posts_in_treat_month>=5 n_ge5 FROM entries),
 b AS(SELECT eligible_sharp,share_bin,CASE WHEN GROUPING(n_ge5)=1 THEN 'all' ELSE n_ge5::VARCHAR END n_ge5,count(*) n_entries
 FROM a GROUP BY GROUPING SETS((eligible_sharp,share_bin),(eligible_sharp,share_bin,n_ge5)))
 SELECT *,SUM(n_entries) OVER(PARTITION BY eligible_sharp,n_ge5) denominator,
 n_entries::DOUBLE/SUM(n_entries) OVER(PARTITION BY eligible_sharp,n_ge5) entry_weighted_share FROM b ORDER BY 1,3,2''',
 'matched job-entry exposure to its final nearest posting cell','matched entries in treatment/subset, NOT unique cells or unique advertisements',
 'fixed selected month; no rematching or minimum-size analysis sample filtering; n>=5 is descriptive subset only')
 save(Path(cfg['out'])/'exposure_validation.json',dict(status='PASS',n_matched=sum(x['frequency'] for x in hist),
  total_posts_original_five_class_denominator=True,cell_key_or_month_not_changed=True,
  unique_cells_not_claimed=True,PhaseC_minimum_size_models_not_run=True))
 c.close();guards(cfg)

def task_profile(cfg):
 assert cfg['approved_entity_age'] and cfg['approved_state_region']
 c=connect(cfg);stage(cfg,'entry_weighted_employer_profile_no_ATT')
 lookup=step6_region_lookup()
 write(Path(cfg['out'])/'state_census_region_lookup.csv',lookup)
 c.execute('CREATE TABLE state_regions AS SELECT * FROM read_csv_auto('+q(Path(cfg['out'])/'state_census_region_lookup.csv')+')')
 c.execute('''CREATE VIEW profile_entries AS SELECT e.*,COALESCE(r.region,'Unknown_or_outside_50_states_DC') census_region,
  CASE WHEN year_founded IS NULL THEN 'missing' WHEN year_founded<=0 THEN 'nonpositive'
   WHEN year_founded>entry_year THEN 'after_entry_year' ELSE 'valid_positive_not_after_entry' END founding_status,
  CASE WHEN year_founded>0 AND year_founded<=entry_year THEN entry_year-year_founded ELSE NULL END entity_age
  FROM entries e LEFT JOIN state_regions r ON lower(trim(e.state))=r.state_key''')
 assert c.execute('SELECT count(*) FROM profile_entries').fetchone()[0]==cfg['expected_main']['n']
 emit(c,cfg,'employer_profile.csv','''SELECT eligible_sharp,count(*) n_matched_entries,count(DISTINCT rcid) distinct_hiring_entities,
  count(DISTINCT rcid) FILTER(WHERE entity_age IS NOT NULL) distinct_entities_with_valid_age,
  count(entity_age) valid_age_entries,avg(entity_age) mean_entity_age,median(entity_age) median_entity_age,
  count(entity_age)::DOUBLE/count(*) valid_age_share,
  min(entity_age) min_entity_age,max(entity_age) max_entity_age,
  count(*) FILTER(WHERE founding_status='missing') founding_year_missing,
  avg((founding_status='missing')::DOUBLE) founding_year_missing_share,
  count(*) FILTER(WHERE founding_status='nonpositive') founding_year_nonpositive,
  count(*) FILTER(WHERE founding_status='after_entry_year') founding_year_after_entry,
  count(*) FILTER(WHERE curr_parent_size_observed) parent_size_observed_entries,
  avg(curr_parent_size_observed::DOUBLE) parent_size_observed_share,
  median(curr_parent_headcount) FILTER(WHERE curr_parent_size_observed) observed_parent_size_median,
  median(curr_parent_headcount) main_field_including_original_fill_parent_size_median,
  count(*) FILTER(WHERE NOT curr_parent_size_observed) original_size_fill_entries
  FROM profile_entries GROUP BY eligible_sharp ORDER BY eligible_sharp''',
  'matched job-entry record; distinct rcid counts separately','all matched entries within treatment; valid-age/observed-size denominators separately labelled',
  'entity year_founded; missing/nonpositive/future excluded only from age moments; no parent fallback; original size fills excluded from observed-size median')
 emit(c,cfg,'employer_group_overlap.csv','''SELECT count(DISTINCT rcid) distinct_entities_overall,
  count(DISTINCT rcid) FILTER(WHERE eligible_sharp=1) distinct_entities_remote,
  count(DISTINCT rcid) FILTER(WHERE eligible_sharp=0) distinct_entities_control,
  count(DISTINCT rcid) FILTER(WHERE eligible_sharp=1)+count(DISTINCT rcid) FILTER(WHERE eligible_sharp=0)-count(DISTINCT rcid) entities_in_both_groups
  FROM profile_entries''','distinct hiring entity rcid','unique rcid in matched entries; groups may overlap','no unique-employer reweighting of entry distributions')
 emit(c,cfg,'founding_year_status.csv', '''SELECT eligible_sharp,founding_status,count(*) n_entries,count(DISTINCT rcid) n_entities
  FROM profile_entries GROUP BY 1,2 ORDER BY 1,2''','matched job-entry record','all matched entries in treatment','all founding statuses retained; entry-year-specific validity')
 emit(c,cfg,'founding_year_values_diagnostic.csv','''SELECT year_founded,count(*) n_entries,count(DISTINCT rcid) n_entities,
 min(entry_year) min_entry_year,max(entry_year) max_entry_year FROM profile_entries GROUP BY year_founded ORDER BY year_founded NULLS FIRST''',
 'matched job-entry record; entity counts separately','all matched entries','all raw years incl null; no arbitrary historical-year cutoff or extra exclusion')
 for column,name in [('naics2','industry'),('census_region','region')]:
  emit(c,cfg,'employer_'+name+'_composition.csv','''WITH a AS(SELECT eligible_sharp,
   COALESCE(NULLIF(trim(CAST('''+column+''' AS VARCHAR)),''),'Unknown_missing') category,
   count(*) n_entries,count(DISTINCT rcid) n_distinct_hiring_entities
   FROM profile_entries GROUP BY 1,2)
   SELECT *,SUM(n_entries) OVER(PARTITION BY eligible_sharp) denominator,
    n_entries::DOUBLE/SUM(n_entries) OVER(PARTITION BY eligible_sharp) entry_share FROM a ORDER BY 1,2''',
   'matched job-entry record','all matched entries in treatment; not unique-employer weighted',
   'unknown explicit; current position state for region; cross-state metro not assigned a single region; exact current NAICS2 retained')
 emit(c,cfg,'position_state_region_diagnostic.csv', '''SELECT state,census_region,count(*) n_entries,count(DISTINCT metro_area) n_metros
 FROM profile_entries GROUP BY 1,2 ORDER BY n_entries DESC''','matched job-entry record','all matched entries','state lookup only; no HQ or inferred metro fallback')
 save(Path(cfg['out'])/'profile_validation.json',dict(status='PASS',entity_age_approved=True,parent_founding_year_not_used=True,
  state_region_approved=True,region_source=REGION_SOURCE,region_lookup_unique=True,join_n_preserved=True,
  no_unique_employer_weighted_profile=True,original_size_values_unchanged=True))
 c.close();guards(cfg)

def task_access(cfg):
 c=connect(cfg);stage(cfg,'seven_level_prior_seniority_access_without_IPW_or_wage_mask')
 emit(c,cfg,'prior_seniority_access.csv','''WITH levels AS(SELECT unnest([1,2,3,4,5,6,7]) prior_seniority),
 a AS(SELECT prev_seniority,count(*) denominator,sum(eligible_sharp=1) numerator,
 sum(eligible_sharp=0) control FROM entries WHERE prev_seniority BETWEEN 1 AND 7 GROUP BY prev_seniority)
 SELECT prior_seniority,COALESCE(denominator,0) denominator,COALESCE(numerator,0) numerator,COALESCE(control,0) control,
 numerator::DOUBLE/NULLIF(denominator,0) remote_entry_share FROM levels LEFT JOIN a ON prior_seniority=prev_seniority ORDER BY 1''',
 'matched job-entry record with prior seniority 1-7','all T=0/1 matched entries within prior seniority; no wage-growth or IPW completeness restriction',
 'missing or out-of-range prior seniority separately counted; zero denominator yields NA')
 emit(c,cfg,'prior_seniority_missing.csv','''SELECT CASE WHEN prev_seniority IS NULL THEN 'missing'
 WHEN prev_seniority NOT BETWEEN 1 AND 7 THEN 'outside_1_7' ELSE 'valid_1_7' END prior_seniority_status,
 count(*) n_entries,sum(eligible_sharp=1) n_remote,sum(eligible_sharp=0) n_control
 FROM entries GROUP BY 1 ORDER BY 1''','matched job-entry record','all matched entries','no outcomes or IPW table read')
 ret=[x for x in read(cfg['step4_estimates']) if x['family']=='subgroup' and x['spec'].startswith('seniority_')]
 assert len(ret)==35 and sum(x['status']=='N/A_ceiling' for x in ret)==1
 write(Path(cfg['out'])/'prior_seniority_returns_reused_step4.csv',ret)
 save(Path(cfg['out'])/'access_validation.json',dict(status='PASS',levels=7,Step4_return_rows_reused=35,
  highest_promotion_NA_ceiling_preserved=True,no_return_regressions=True,no_IPW_join=True))
 c.close();guards(cfg)

def task_geography(cfg):
 c=connect(cfg);stage(cfg,'matched_entry_denominators_state_metro_year')
 c.execute('''CREATE TABLE entry_geography AS SELECT NULLIF(lower(trim(state)),'') state_key,NULLIF(lower(trim(metro_area)),'') metro_key,
 entry_year,count(*) main_matched_entries,sum(eligible_sharp=1) remote_entries,sum(eligible_sharp=0) control_entries
 FROM entries GROUP BY 1,2,3''')
 c.execute('''CREATE TABLE upstream_denominators AS SELECT NULLIF(lower(trim(state)),'') state_key,NULLIF(lower(trim(metro_area)),'') metro_key,
 entry_year,SUM(raw_job_entries) raw_job_entries,SUM(normalized_job_entries) normalized_job_entries,
 SUM(role_valid_job_entries) role_valid_job_entries,SUM(matched_job_entries) posting_matched_job_entries,
 SUM(remote_share_valid_job_entries) eligibility_valid_job_entries,SUM(core_job_entries) core_job_entries
 FROM read_csv_auto('''+q(cfg['coverage'])+''') GROUP BY 1,2,3''')
 c.execute('''CREATE TABLE geo_joined AS SELECT COALESCE(m.state_key,d.state_key) state_key,COALESCE(m.metro_key,d.metro_key) metro_key,
 COALESCE(m.entry_year,d.entry_year) entry_year,COALESCE(main_matched_entries,0) main_matched_entries,
 COALESCE(remote_entries,0) remote_entries,COALESCE(control_entries,0) control_entries,
 COALESCE(raw_job_entries,0) raw_job_entries,COALESCE(normalized_job_entries,0) normalized_job_entries,
 COALESCE(role_valid_job_entries,0) role_valid_job_entries,COALESCE(posting_matched_job_entries,0) posting_matched_job_entries,
 COALESCE(eligibility_valid_job_entries,0) eligibility_valid_job_entries,COALESCE(core_job_entries,0) core_job_entries
 FROM entry_geography m FULL JOIN upstream_denominators d ON m.state_key IS NOT DISTINCT FROM d.state_key
 AND m.metro_key IS NOT DISTINCT FROM d.metro_key AND m.entry_year=d.entry_year''')
 check=records(c,'''SELECT count(*) keys,sum(abs(core_job_entries-main_matched_entries)) core_difference,
 sum(main_matched_entries) main_n,sum(remote_entries) remote_n,
 sum(main_matched_entries>raw_job_entries) main_exceeds_raw,sum(posting_matched_job_entries>role_valid_job_entries) match_exceeds_role
 FROM geo_joined''')[0]
 assert check['main_n']==cfg['expected_main']['n'] and check['remote_n']==cfg['expected_main']['treated']
 assert check['core_difference']==check['main_exceeds_raw']==check['match_exceeds_role']==0,check
 c.execute('''CREATE TABLE geography_rates AS SELECT *,remote_entries::DOUBLE/NULLIF(main_matched_entries,0) remote_matched_entry_share,
 main_matched_entries::DOUBLE/NULLIF(raw_job_entries,0) final_main_coverage_of_raw_entries,
 posting_matched_job_entries::DOUBLE/NULLIF(raw_job_entries,0) upstream_posting_match_rate_of_raw_entries,
 posting_matched_job_entries::DOUBLE/NULLIF(role_valid_job_entries,0) upstream_posting_match_rate_of_role_valid_entries
 FROM geo_joined''')
 emit(c,cfg,'matched_entry_geography_state_metro_year.csv','SELECT * FROM geography_rates ORDER BY state_key,metro_key,entry_year',
 'current-position state x metro x entry year aggregated job-entry counts',
 'remote share = remote/main matched; raw/role-valid matching rates separate','no zero-filled ratios; zero denominator yields NA; raw/normalized/role-valid/matched/core counts kept separate')
 # Accepted display aliases plus the confirmed Step6 Winston-Salem alias; count first.
 whens=' '.join('WHEN '+q(a)+' THEN '+q(b) for a,b in C2_MAP_ALIASES.items())
 c.execute('''CREATE TABLE metro_sums AS SELECT CASE metro_key '''+whens+''' ELSE metro_key END key,
 sum(main_matched_entries) matched_entries,sum(remote_entries) remote_entries,sum(control_entries) control_entries,
 sum(raw_job_entries) raw_job_entries,sum(normalized_job_entries) normalized_job_entries,sum(role_valid_job_entries) role_valid_job_entries,
 sum(posting_matched_job_entries) posting_matched_job_entries,sum(eligibility_valid_job_entries) eligibility_valid_job_entries
 FROM geo_joined GROUP BY 1''')
 emit(c,cfg,'matched_entry_map.csv','''SELECT *,remote_entries::DOUBLE/NULLIF(matched_entries,0) remote_matched_entry_share,
 matched_entries::DOUBLE/NULLIF(raw_job_entries,0) final_main_coverage_of_raw_entries,
 posting_matched_job_entries::DOUBLE/NULLIF(raw_job_entries,0) upstream_posting_match_rate_of_raw_entries,
 posting_matched_job_entries::DOUBLE/NULLIF(role_valid_job_entries,0) upstream_posting_match_rate_of_role_valid_entries
 FROM metro_sums ORDER BY key''',
 'metro/nonmetro display key; all constituent states and 2020-2024 entries summed',
 'remote/main matched distinct from posting share; three labelled coverage denominators',
 'all N exported, no small-N threshold; missing geometry not a zero; alias aggregation preserves counts')
 emit(c,cfg,'geographic_coverage_overall.csv','''SELECT sum(raw_job_entries) raw_job_entries,sum(role_valid_job_entries) role_valid_job_entries,
 sum(posting_matched_job_entries) posting_matched_job_entries,sum(eligibility_valid_job_entries) eligibility_valid_job_entries,
 sum(main_matched_entries) main_matched_entries,sum(remote_entries) remote_entries,
 sum(remote_entries)::DOUBLE/sum(main_matched_entries) remote_matched_share,
 sum(posting_matched_job_entries)::DOUBLE/sum(raw_job_entries) upstream_posting_match_rate,
 sum(main_matched_entries)::DOUBLE/sum(raw_job_entries) final_main_coverage FROM geo_joined''',
 'US 2020-2024 job-entry record aggregated over current regions','all raw job entries from accepted Step2 denominator; no reverse inference from matched main',
 'unmatched entries remain in upstream denominators')
 save(Path(cfg['out'])/'geography_validation.json',dict(status='PASS',**check,all_stage_counts_retained=True,no_posting_share_substitution=True))
 c.close();guards(cfg)


if __name__=='__main__':
 import argparse
 p=argparse.ArgumentParser();p.add_argument('--config',required=True);p.add_argument('--task',choices=['prepare','exposure','profile','access','geography','cells'],required=True);a=p.parse_args()
 cfg=load(a.config);globals()['task_'+a.task](cfg)
