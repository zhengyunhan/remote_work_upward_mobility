#!/usr/bin/env python3
"""Export figures from numerical summary tables."""
import argparse,json,csv
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import pandas as pd,numpy as np
import coefficient_plots as review
from table_io import read,load

def rows(path):
    records = read(path)
    for line, record in enumerate(records, start=2):
        location = f"{path}, row {line}"
        ceiling = record.get("status") == "N/A_ceiling"
        for name in review.NUMERIC:
            value = (record.get(name) or "").strip()
            if ceiling and value.lower() in {"", "na", "nan"}:
                record[name] = np.nan
            elif value:
                try:
                    record[name] = float(value)
                except ValueError as exc:
                    raise ValueError(f"{location} has invalid {name}") from exc
        p = record.get("p_value")
        if ceiling:
            if not np.isnan(p):
                raise ValueError(f"{location} has a p value for an inapplicable outcome")
            expected = ""
        else:
            if not isinstance(p, float) or not 0.0 <= p <= 1.0:
                raise ValueError(f"{location} needs a finite p_value in [0, 1]")
            expected = review.stars(p)
        for key in ("plot_stars", "p_stars"):
            if key in record and (record[key] or "").strip() != expected:
                raise ValueError(f"{location} has {key} inconsistent with p_value={p}")
        record["plot_stars"] = expected
    return records

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--figure',required=True,choices=['2','3','4','industry-current','industry-previous','5','9d'])
 p.add_argument('--input',required=True);p.add_argument('--size-sidecar');p.add_argument('--event');p.add_argument('--channels');p.add_argument('--access');p.add_argument('--out',required=True)
 a=p.parse_args()
 for key in ['input','event','channels','access','size_sidecar']:
  value=getattr(a,key,None)
  if value and not Path(value).is_file():p.error(f'Missing plotting input: {value}; produce the aggregate table first')
 # Validate coefficient inputs before creating an output directory.
 estimates = rows(a.input) if a.figure in ('3', '4', 'industry-current', 'industry-previous') else None
 out=Path(a.out);out.mkdir(parents=True,exist_ok=False);(out/'figures').mkdir()
 if a.figure=='2':
  from descriptive_plot import quarterly
  assert a.size_sidecar,'Record-level log-size summary required'
  quarterly(out,{'quarterly_source':a.input,'size_record_log':a.size_sidecar},{},final_labels=True)
 elif a.figure=='3':
  from compact_matrix import compact_matrix
  fig,_=compact_matrix(estimates);review.save(fig,out/'figures','Figure3')
 elif a.figure=='4':
  from heterogeneity_event import paper_figures
  paper_figures(out,estimates,read(a.event) if a.event else [],figure4_only=not a.event)
 elif a.figure.startswith('industry'):
  fig=review.industry(estimates,previous=a.figure.endswith('previous'));review.save(fig,out/'figures','Industry')
 elif a.figure=='5':
  from decomposition_plot import figure
  import shutil
  (out/'tables').mkdir();shutil.copyfile(a.access,out/'tables/figure5a_access.csv');figure(out,read(a.input),read(a.channels))
 else:
  from calibration_plot import draw
  draw(a.input,out)
 (out/'inputs.json').write_text(json.dumps(vars(a),indent=2))
if __name__=='__main__':main()
