#!/usr/bin/env python3
"""Portable entry points. Nothing is submitted, published or uploaded by this program."""
import argparse,os,subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent
STAGES={
 'descriptives':('python','02_remote_eligibility/descriptive_summaries.py'),
 'collect-results':('python','08_figures/collect_results.py'),
 'postings':('python','02_remote_eligibility/posting_monthlies.py'),
 'company-inputs':('python','01_data_preparation/employer_centrality.py','--stage','prepare'),
 'centrality':('python','01_data_preparation/employer_centrality.py','--stage','compute'),
 'size':('python','01_data_preparation/employer_size.py','--today-year','2026'),
 'entries':('python','01_data_preparation/job_entries.py'),
 'att':('R','03_att_weighting/att_weights.R'),
 'main':('R','04_main_models/main_models.R'),
 'industry':('R','04_main_models/industry_models.R'),
 'quarter':('R','04_main_models/quarter_models.R'),
 'area':('R','04_main_models/area_models.R'),
 'prepare-employer-controls':('python','05_robustness/prepare_employer_controls.py'),
 'employer-controls':('R','04_main_models/main_models.R'),
 'matching-input':('python','05_robustness/matching_sensitivity.py'),
 'availability':('R','07_gelbach/remote_availability.R'),
 'modeled-calibration':('R','05_robustness/modeled_calibration/1_calibrate_wage_space.R'),
 'modeled-promotion':('R','05_robustness/modeled_calibration/2_modeling_adjusted_promotion.R'),
 'period-exclusion':('python','05_robustness/period_exclusion.py'),
 'engineer-salary-input':('python','05_robustness/engineer_salary_input.py'),
 'within-inputs':('python','05_robustness/within_worker_inputs.py'),
 'within-worker':('R','05_robustness/within_worker_models.R'),
 'within-worker-same-occupation':('R','05_robustness/within_worker_same_occupation.R'),
 'posted-salary-input':('python','05_robustness/posted_salary_match.py'),
 'posted-salary':('R','05_robustness/posted_salary_models.R'),
 'occupation':('R','05_robustness/occupation_fe_models.R'),
 'ddd-cells':('python','06_ddd_event_study/historical_cells.py'),
 'ddd-prepare':('python','06_ddd_event_study/prepare_models.py'),
 'ddd':('R','06_ddd_event_study/ddd_event_study.R'),
 'gelbach':('R','07_gelbach/decomposition.R'),
 'access-deciles':('python','07_gelbach/access_deciles.py'),
 'wage-deciles':('python','07_gelbach/figure5_statistics.py'),
 'cosmos-input':('python','05_robustness/cosmos_calibration/prepare.py'),
 'cosmos-calibration':('R','05_robustness/cosmos_calibration/calibrate.R'),
 'cosmos-map':('python','05_robustness/cosmos_calibration/map_compare.py'),
 'cosmos-models':('R','05_robustness/cosmos_calibration/models.R'),
 'synthetic':('python','../examples/make_synthetic.py'),
 'smoke-data':('python','../tests/smoke_data.py'),
 'smoke-models':('R','../tests/smoke_models.R'),
 'figure-inputs':('python','08_figures/numerical_inputs.py'),
 'figures':('python','08_figures/render.py'),
}
def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('stage',choices=STAGES);p.add_argument('--config');p.add_argument('--check-inputs',action='store_true');p.add_argument('--dry-run',action='store_true');p.add_argument('--branch',choices=['5A','5B','5C']);p.add_argument('--rscript',default=os.environ.get('RSCRIPT','Rscript'))
 args,extra=p.parse_known_args();kind,file,*fixed=STAGES[args.stage]
 if args.check_inputs and not args.config:p.error('--check-inputs requires --config; no analysis was started')
 env=dict(os.environ,PROJECT_ROOT=str(ROOT),MPLCONFIGDIR=os.environ.get('MPLCONFIGDIR',str(ROOT/'work/font_cache')))
 env['PYTHONPATH']=os.pathsep.join([str(x) for x in (ROOT/'code').glob('*') if x.is_dir()]+[env.get('PYTHONPATH','')])
 if args.config:
  import json
  sys.path.insert(0,str(ROOT/'code/shared'))
  from input_contracts import config,check,InputContractError
  cfgpath=str(Path(args.config).resolve())
  try:
   cfg=config(cfgpath,ROOT)
   if args.check_inputs:
    checks=check(args.stage,cfg,ROOT);print(json.dumps({'stage':args.stage,'input_checks':checks},indent=2));return 0
  except (InputContractError,FileNotFoundError,json.JSONDecodeError) as error:p.error(str(error))
  if 'scope_file' in cfg and not args.dry_run:
   target=ROOT/'work/runtime_configs'/Path(args.config).name;target.parent.mkdir(parents=True,exist_ok=True)
   target.write_text(json.dumps(cfg,indent=2));cfgpath=str(target)

  if args.stage=='att':
   for k,v in {'IPW_INPUT':cfg.get('main',cfg.get('input')),'IPW_OUT_DIR':cfg.get('out_dir'),'IPW_WEIGHTS_OUT':cfg.get('weights'),'IPW_LABELS_OUT':cfg.get('labels')}.items():
    if v is not None:env[k]=str((ROOT/v).resolve())
  elif args.stage in ['main','industry','quarter','area']:
   for k,v in {'STEP4_INPUT':cfg.get('main',cfg.get('input')),'STEP4_WEIGHTS':cfg.get('weights'),'STEP4_RESULTS_BASE':cfg.get('results_base'),'STEP4_AUDIT_DIR':cfg.get('audit_dir'),'STEP4_LABELS':cfg.get('labels')}.items():
    if v is not None:env[k]=str((ROOT/v).resolve())
  elif args.stage=='employer-controls':
   if not args.branch:p.error('employer-controls requires --branch 5A, 5B or 5C')
   env.update(STEP5_CONFIG=cfgpath,STEP5_BRANCH=args.branch,STEP5_ACTIVE='1')
  elif args.stage in ['within-worker','within-worker-same-occupation','modeled-calibration','modeled-promotion']:env['STEP9_CONFIG']=cfgpath
  elif args.stage in ['gelbach','availability']:env['STEP10_CONFIG']=cfgpath
  elif args.stage=='occupation':extra=['production',cfgpath,*extra]
  elif args.stage=='period-exclusion':extra=[cfgpath,*extra]
  elif args.stage.startswith('cosmos-'):extra=[cfgpath,*extra]
  else:extra=['--config',cfgpath,*extra]
 command=[sys.executable if kind=='python' else args.rscript,str((ROOT/'code'/file).resolve()),*fixed,*extra]
 if args.dry_run:
  import json
  print(json.dumps({'stage':args.stage,'command':command,'environment_overrides':{k:v for k,v in env.items() if k.startswith(('IPW_','STEP4_','STEP5_','STEP9_','STEP10_'))}},indent=2));return 0
 return subprocess.run(command,cwd=ROOT,env=env,check=False).returncode
if __name__=='__main__':raise SystemExit(main())
