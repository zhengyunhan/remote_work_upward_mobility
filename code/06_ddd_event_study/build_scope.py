#!/usr/bin/env python3
"""Rebuild the fixed DDD scope from licensed-data diagnostics; never reads RAW or estimates a model."""
import argparse,csv,hashlib,json,math,re
from pathlib import Path

def canonical(scope):
 return json.dumps(scope,sort_keys=True,separators=(',',':')).encode('utf-8')

def scope_from_diagnostics(inventory,coverage,expected_metros=107,expected_occupations=150,expected_low=8):
 # Country identity comes from the upstream double-U.S. historical contract,
 # not from matching city names. This pattern separates native metro/nonmetro types.
 def read(p):
  with Path(p).open(newline='',encoding='utf-8-sig') as f:return list(csv.DictReader(f))
 origins=read(inventory);remote=read(coverage)
 if not origins or 'origin_metro' not in origins[0]:raise ValueError('Missing origin_metro inventory field')
 keys=[r['origin_metro'] for r in origins if r['origin_metro'].strip()]
 if len(keys)!=len(set(keys)):raise ValueError('Duplicate native origin labels; do not combine or guess geography')
 metros=[];nonmetros=[]
 for value in keys:
  if re.fullmatch(r'.+ metropolitan area(?: \([^()]+\))?',value):metros.append(value)
  elif re.fullmatch(r'.+ nonmetropolitan area(?: \([^()]+\))?',value):nonmetros.append(value)
  else:raise ValueError(f'Unrecognized native region type: {value!r}; stop without inferring identity')
 required={'previous_k150','mapping_coverage','n_baseline_starts','n_mapped_starts'}
 if not remote or not required<=set(remote[0]):raise ValueError('Missing K150 mapped-coverage sufficient statistics')
 labels=[];low=[]
 for row in remote:
  label=row['previous_k150']
  if not label.strip():raise ValueError('Missing K150 label; stop without imputing')
  n=int(row['n_baseline_starts']);m=int(row['n_mapped_starts']);c=float(row['mapping_coverage'])
  if n<=0 or not 0<=m<=n or not math.isfinite(c) or not 0<=c<=1:raise ValueError('Invalid occupational mapping support')
  if abs(c-m/n)>1e-14:raise ValueError('Coverage differs from saved mapped/all baseline count definition')
  labels.append(label)
  if c<.5:low.append({'previous_k150':label,'mapping_coverage':c})
 if len(labels)!=len(set(labels)):raise ValueError('Duplicate K150 coverage keys')
 scope={'metros':sorted(metros),'all_k150':sorted(labels),'low_coverage_k150':sorted(low,key=lambda r:r['previous_k150'])}
 if (len(metros),len(labels),len(low))!=(expected_metros,expected_occupations,expected_low):
  raise ValueError('Scope support differs from the fixed design; do not change geographic or occupation inclusion')
 return scope,{'native_metros':len(metros),'native_nonmetros_excluded':len(nonmetros),'K150':len(labels),'low_mapping_K150':len(low)}

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',required=True);p.add_argument('--inputs-config',required=True);p.add_argument('--output');a=p.parse_args()
 model=json.loads(Path(a.config).read_text());inputs=json.loads(Path(a.inputs_config).read_text());root=Path(model.get('root','.'));folder=root/inputs['out']
 inventory=folder/'origin_metro_inventory.csv';coverage=folder/'remoteability_k150_coverage.csv'
 for f in [inventory,coverage]:
  if not f.is_file():p.error(f'Missing diagnostic: {f}; run ddd-cells with the licensed historical inputs first')
 scope,counts=scope_from_diagnostics(inventory,coverage,model['geography_count'],model['main_occupations'],8)
 digest=hashlib.sha256(canonical(scope)).hexdigest()
 if digest!=model['scope_sha256']:p.error('Rebuilt scope does not match the frozen publication fingerprint; no scope was published or substituted')
 out=Path(a.output) if a.output else root/model['scope_file']
 if out.exists():
  prior=json.loads(out.read_text())
  if canonical(prior)!=canonical(scope):p.error('Existing scope differs; refusing to overwrite')
 else:out.parent.mkdir(parents=True,exist_ok=True);out.write_bytes(canonical(scope)+b'\n')
 print(json.dumps({'status':'PASS','scope_sha256':digest,'counts':counts,'output':str(out),'formal_estimation':False},indent=2))
if __name__=='__main__':main()
