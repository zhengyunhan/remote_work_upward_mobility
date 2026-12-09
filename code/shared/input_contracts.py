"""Input-only preflight. Never estimates a model or scans table rows."""
from pathlib import Path
import json,hashlib,glob
MAIN=['row_id','eligible_sharp','country','entry_year','prev_seniority','ethnicity_predicted','prev_role_k50','prev_naics2','prev_metro_area','f_prob','prev_wage','prev_pagerank_z','prev_parent_headcount','log_wage_growth','promotion_at_entry','cross_metro_move','curr_parent_headcount','curr_pagerank_z','naics2']
class InputContractError(ValueError):pass
def config(path,root):
 p=Path(path)
 if not p.is_file():raise InputContractError(f'Configuration not found: {p}')
 d=json.loads(p.read_text())
 if 'scope_file' in d:
  p=Path(root)/d['scope_file']
  if not p.is_file():raise InputContractError(f'DDD scope file missing: {d["scope_file"]}; generate it with code/06_ddd_event_study/build_scope.py as described in DDD_REPRODUCTION.md')
  z=json.loads(p.read_text());h=hashlib.sha256(json.dumps(z,sort_keys=True,separators=(',',':')).encode()).hexdigest()
  if h!=d['scope_sha256']:raise InputContractError('DDD scope fingerprint differs from the frozen research design; do not substitute categories')
  d.update(z)
 return d
RULES={
 'postings':[('postings_raw_glob',[]),('role_lookup',[])],
 'company-inputs':[('positions_glob',[]),('company_mapping_glob',[])],
 'centrality':[('company_cache_db',[]),('company_cache_manifest',[])],
 'size':[('company_cache_db',[])],
 'entries':[(x,[]) for x in ['positions_glob','user_glob','role_lookup','company_mapping_glob','postings_monthly','prestige_parent','size_parent','size_entity']],
 'figure-inputs':[('main',MAIN+['entry_month','entry_wage','job_category','role_k50','metro_area']),('postings',[]),('geographic_lookup',[])],
 'att':[('main',MAIN)],'main':[('main',MAIN),('weights',['row_id','w'])],
 'industry':[('main',MAIN),('weights',['row_id','w']),('labels',[])],
 'quarter':[('main',MAIN+['entry_month']),('weights',['row_id','w'])],
 'area':[('main',MAIN),('weights',['row_id','w'])],
 'prepare-employer-controls':[('main',MAIN+['rcid','size_pair_observed']),('weights',['row_id','w'])],
 'employer-controls':[('input',MAIN+['rcid','w']),('baseline',[])],
 'within-inputs':[('main',MAIN),('weights',['row_id','w'])],
 'within-worker':[('pairs_all',[]),('pair_input',[])],
 'within-worker-same-occupation':[('pairs_same',[]),('pair_input',[])],
 'posted-salary-input':[('main',MAIN+['rcid','role_k50','metro_area','entry_month']),('salary_monthly',[]),('salary_producer_manifest',[])],
 'posted-salary':[('model_input',['row_id','eligible_sharp','log_posted_salary','w'])],
 'engineer-salary-input':[('main',MAIN+['job_category']),('sidecar',['row_id']),('source_b3_input',[])],
 'occupation':[('input',MAIN+['w']),('role_input',['row_id','role_k50'])],
 'gelbach':[('main',MAIN),('weights',['row_id','w']),('availability',['year','country','metro_area','naics2','avail_remote_share'])],
 'availability':[('postings',[]),('mapping_glob',[])],
 'access-deciles':[('main',MAIN+['prev_wage'])],'wage-deciles':[('main',MAIN+['prev_wage'])],
 'ddd-cells':[('transitions',[]),('baseline',[]),('dn',[]),('crosswalk',[])],
 'ddd-prepare':[('source_panel',[]),('source_thickness',[]),('source_remoteability',[])],
 'ddd':[('data',[])],
 'matching-input':[('baseline_main',MAIN+['remote_share_single','posts_in_treat_month'])],
 'period-exclusion':[('baseline_main',MAIN+['entry_month','treat_month']),('baseline_weights',['row_id','w'])],
 'descriptives':[('main',MAIN),('monthly',[]),('coverage',[])],
 'modeled-calibration':[('ipw_input',[])],'modeled-promotion':[('ipw_input',[])]}
def check(stage,d,root):
 if stage not in RULES:raise InputContractError(f'No generic preflight is defined for {stage}; use its documented input contract')
 if stage in ['postings','company-inputs','centrality','size','entries']:
  from pipeline_paths import load_config
  defaults=load_config();defaults.update(d);d=defaults
 rules=RULES[stage];checked=[]
 for key,columns in rules:
  if not d.get(key):raise InputContractError(f'{stage}: required input path key missing: {key}')
  pattern=str(Path(root)/d[key]);p=next(glob.iglob(pattern),None)
  if not p:raise InputContractError(f'{stage}: required input not found: {d[key]}. See DATA_DICTIONARY.md; licensed data are not distributed.')
  p=Path(p)
  if columns and p.suffix=='.parquet':
   import pyarrow.parquet as pq
   names=set(pq.read_schema(p).names);missing=sorted(set(columns)-names)
   if missing:raise InputContractError(f'{stage}: {key} is missing columns: {", ".join(missing)}')
  checked.append({'key':key,'path':d[key],'schema_checked':bool(columns and p.suffix=='.parquet')})
 return checked
