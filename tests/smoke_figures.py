from pathlib import Path
import sys,json
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'code/08_figures'))
import numpy as np
import coefficient_plots as review
from compact_matrix import compact_matrix
from calibration_plot import draw
from descriptive_plot import quarterly
import pandas as pd
out=ROOT/'work/figure_smoke';out.mkdir(exist_ok=False);(out/'figures').mkdir()
rows=[]
for oc in review.OUTCOMES:
 for _,groups,_ in review.GROUPS:
  for spec in groups:rows.append(dict(outcome=oc,spec=spec,family='overall' if spec=='overall' else 'subgroup',status='estimated',coef_eligible=.02,se_eligible=.01,ci_low_95=-.01,ci_high_95=.05,p_value=.2,plot_stars=''))
fig,_=compact_matrix(rows);review.save(fig,out/'figures','synthetic_coefficients')
draw(ROOT/'work/calibration_smoke/synthetic_scores.csv',out)
# Artifacts are synthetic, never the paper's formal Figure3 or S2.
(out/'validation.json').write_text(json.dumps(dict(status='PASS',synthetic=True,estimates=50,score_cells=56)))
