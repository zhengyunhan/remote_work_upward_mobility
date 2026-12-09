"""Synthetic input-contract and command-dispatch checks; no empirical estimation."""
from pathlib import Path
import sys,json,tempfile,subprocess,hashlib
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'code/shared'))
from input_contracts import config,check,InputContractError
import pyarrow as pa
import pyarrow.parquet as pq

def invoke(*args):return subprocess.run([sys.executable,str(ROOT/'run.py'),*args],cwd=ROOT,text=True,capture_output=True)
def main():
 results=[]
 z=invoke('main','--check-inputs');assert z.returncode==2 and '--config' in z.stderr
 results.append('preflight without config cannot start analysis')
 with tempfile.TemporaryDirectory(prefix='code_contract_') as tmp:
  t=Path(tmp);p=t/'absent.parquet';cfg=t/'main.json';cfg.write_text(json.dumps(dict(main=str(p))))
  z=invoke('att','--config',str(cfg),'--check-inputs');assert z.returncode==2 and 'required input not found' in z.stderr
  results.append('missing licensed input: explanatory error')
  pq.write_table(pa.table({'row_id':[1]}),p)
  z=invoke('att','--config',str(cfg),'--check-inputs');assert z.returncode==2 and 'missing columns' in z.stderr
  results.append('missing main fields: explanatory error')
  z=invoke('main','--config','config/main.json','--dry-run');assert z.returncode==0
  cmd=json.loads(z.stdout);assert 'main_models.R' in cmd['command'][-1] and 'STEP4_WEIGHTS' in cmd['environment_overrides']
  results.append('main dry-run dispatch and weight path')
  # Purely synthetic scope tests the adapter; never substitutes the empirical107/150 scope.
  fake={'metros':['synthetic_metro'],'all_k150':['synthetic_role'],'low_coverage_k150':[]}
  scope=t/'scope.json';scope.write_text(json.dumps(fake));c=t/'DDD.json';c.write_text(json.dumps(dict(scope_file=str(scope),scope_sha256=hashlib.sha256(json.dumps(fake,sort_keys=True,separators=(',',':')).encode()).hexdigest())))
  assert config(c,ROOT)['metros']==['synthetic_metro']
  scope.write_text('{}')
  try:config(c,ROOT)
  except InputContractError as e:assert 'fingerprint' in str(e)
  else:raise AssertionError('Altered scope accepted')
  results.append('external scope hash and refusal of substitutions')
  pairs=[('figure-inputs','figure_inputs'),('postings','pipeline'),('entries','pipeline'),('att','main'),('industry','main'),('quarter','main'),('area','main'),('prepare-employer-controls','employer_controls'),('employer-controls','employer_controls'),('matching-input','strict80_0'),('availability','gelbach'),('within-inputs','within_worker'),('within-worker','within_worker'),('posted-salary-input','posted_salary'),('posted-salary','posted_salary'),('occupation','occupation'),('gelbach','gelbach'),('access-deciles','access_deciles'),('wage-deciles','gelbach'),('cosmos-input','cosmos_calibration')]
  for stage,name in pairs:
   extra=['--branch','5A'] if stage=='employer-controls' else []
   z=invoke(stage,'--config','config/'+name+'.json','--dry-run',*extra);assert z.returncode==0,(stage,z.stderr)
  results.append(f'{len(pairs)} licensed-stage commands parse and dispatch without execution')
 print(json.dumps(dict(status='PASS',synthetic_only=True,checks=results),indent=2))
if __name__=='__main__':main()
