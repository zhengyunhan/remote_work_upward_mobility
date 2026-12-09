#!/usr/bin/env python3
"""Export figures from approved aggregate plot tables only; no model/data producer imports."""
import argparse,json,csv
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import pandas as pd,numpy as np
import coefficient_plots as review
from table_io import read,load

def rows(path):
 z=read(path)
 for r in z:
  for k in review.NUMERIC:
   if r.get(k) not in (None,''):r[k]=float(r[k])
  if 'plot_stars' not in r:r['plot_stars']=review.stars(float(r['p_value']))
 return z

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--figure',required=True,choices=['2','3','4','industry-current','industry-previous','5','9d'])
 p.add_argument('--input',required=True);p.add_argument('--size-sidecar');p.add_argument('--event');p.add_argument('--channels');p.add_argument('--access');p.add_argument('--out',required=True)
 a=p.parse_args()
 for key in ['input','event','channels','access','size_sidecar']:
  value=getattr(a,key,None)
  if value and not Path(value).is_file():p.error(f'Missing plotting input: {value}; produce the aggregate table first')
 out=Path(a.out);out.mkdir(parents=True,exist_ok=False);(out/'figures').mkdir()
 if a.figure=='2':
  from descriptive_plot import quarterly
  assert a.size_sidecar,'Approved record-log-size summary required'
  quarterly(out,{'quarterly_source':a.input,'size_record_log':a.size_sidecar},{},final_labels=True)
 elif a.figure=='3':
  from compact_matrix import compact_matrix
  fig,_=compact_matrix(rows(a.input));review.save(fig,out/'figures','Figure3')
 elif a.figure=='4':
  from heterogeneity_event import paper_figures
  paper_figures(out,rows(a.input),read(a.event) if a.event else [],figure4_only=not a.event)
 elif a.figure.startswith('industry'):
  fig=review.industry(rows(a.input),previous=a.figure.endswith('previous'));review.save(fig,out/'figures','Industry')
 elif a.figure=='5':
  from decomposition_plot import figure
  import shutil
  (out/'tables').mkdir();shutil.copyfile(a.access,out/'tables/figure5a_access.csv');figure(out,read(a.input),read(a.channels))
 else:
  from calibration_plot import draw
  draw(a.input,out)
 (out/'inputs.json').write_text(json.dumps(vars(a),indent=2))
if __name__=='__main__':main()
