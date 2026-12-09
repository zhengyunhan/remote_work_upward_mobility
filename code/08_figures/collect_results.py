#!/usr/bin/env python3
"""Concatenate five model summaries for later consumers; no model or inference calculation."""
import argparse,csv
from pathlib import Path
OUTCOMES=['log_wage_growth','promotion_at_entry','curr_parent_headcount','curr_pagerank_z','cross_metro_move']
def collect(source,out):
 out=Path(out);assert not out.exists();records=[]
 for oc in OUTCOMES:
  with (Path(source)/'PSM_effects'/oc/'overall_US.csv').open(newline='') as f:z=list(csv.DictReader(f))
  assert len(z)==1;z[0]['outcome']=oc;records.extend(z)
 out.parent.mkdir(parents=True,exist_ok=True)
 with out.open('w',newline='') as f:w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in records for k in r)));w.writeheader();w.writerows(records)
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--source',required=True);p.add_argument('--out',required=True);a=p.parse_args();collect(a.source,a.out)
