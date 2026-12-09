"""Small synthetic tests for scope reconstruction; no licensed categories or data."""
from pathlib import Path
import tempfile,csv,sys,importlib.util
ROOT=Path(__file__).resolve().parents[1];spec=importlib.util.spec_from_file_location('scope_builder',ROOT/'code/06_ddd_event_study/build_scope.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
def write(p,rows):
 with p.open('w',newline='') as f:w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
with tempfile.TemporaryDirectory() as tmp:
 t=Path(tmp);a=t/'inventory.csv';b=t/'coverage.csv'
 write(a,[{'origin_metro':x} for x in ['beta metropolitan area (state)','alpha metropolitan area','state nonmetropolitan area']])
 rows=[dict(previous_k150=k,mapping_coverage=c,n_baseline_starts=10,n_mapped_starts=n) for k,c,n in [('C',.9,9),('A',.4,4),('B',.5,5)]];write(b,rows)
 s,z=m.scope_from_diagnostics(a,b,2,3,1);assert s['metros']==['alpha metropolitan area','beta metropolitan area (state)'];assert s['all_k150']==['A','B','C'];assert s['low_coverage_k150']==[{'previous_k150':'A','mapping_coverage':.4}];assert z['native_nonmetros_excluded']==1
 write(a,[{'origin_metro':'untyped place'}])
 try:m.scope_from_diagnostics(a,b,2,3,1)
 except ValueError:pass
 else:raise AssertionError('Unknown geography silently accepted')
 print('PASS synthetic metro/nonmetro separation, alphabetical determinism, strict <0.5, and rejection of unknown types')
