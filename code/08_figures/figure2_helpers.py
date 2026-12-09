"""Descriptive outcome statistics and plotting definitions for Figure 2."""
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.gridspec import GridSpec
from matplotlib.ticker import FuncFormatter,MaxNLocator

LOG_SIZE='log1p_curr_parent_headcount'
GROUPS=[(1,'#C43C2F','Into remote-eligible jobs'),(0,'#4B83B5','Into on-site-dominant jobs')]

def statistic_spec(outcome):
 """Filter original source missingness; transform each record before aggregation."""
 if outcome=='curr_parent_headcount':return 'ln(1.0 + curr_parent_headcount)',LOG_SIZE
 return outcome,outcome

def draw_panel(ax,df,outcome,label,i,log_size,historical_style=False):
 for t,color,name in GROUPS:
  z=df.loc[(df.outcome==outcome)&(df.eligible_sharp==t)].sort_values('bin_start')
  assert len(z)==20,(outcome,t,len(z))
  scale=100 if outcome in ['promotion_at_entry','cross_metro_move'] else 1
  ax.fill_between(z.bin_start,z.ci_low*scale,z.ci_high*scale,color=color,alpha=.15 if i==0 else .12,linewidth=0)
  ax.plot(z.bin_start,z.avg*scale,'-s' if i==0 else '-',color=color,lw=2 if i==0 else 1.5,ms=3,label=name)
 ax.set_title(label,fontsize=24 if i==0 else 17,pad=10)
 letter_x=-.12 if i==0 else -.10 if outcome==LOG_SIZE else -.25
 ax.text(letter_x,1.04,'ABCDE'[i],transform=ax.transAxes,fontsize=17,fontweight='bold')
 ax.xaxis.set_major_locator(mdates.YearLocator(1 if i==0 else 2));ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y'))
 ax.tick_params(labelsize=18 if i else 22);ax.yaxis.set_major_locator(MaxNLocator(4))
 for side in ['top','right']:ax.spines[side].set_visible(False)
 for side in ['left','bottom']:ax.spines[side].set_linewidth(1.2)
 if outcome in ['promotion_at_entry','cross_metro_move']:ax.yaxis.set_major_formatter(FuncFormatter(lambda v,_:f'{v:.0f}%'))
 if outcome=='curr_parent_headcount':ax.yaxis.set_major_formatter(FuncFormatter(lambda v,_:f'{v/1000:.0f}k'))
 if outcome==LOG_SIZE:
  assert log_size
  if historical_style:ax.set_ylabel('Log destination employer size',fontsize=17)
 if i==0:
  if historical_style:ax.set_ylabel('Log wage change',fontsize=26)
  ax.legend(loc='lower left',frameon=False,fontsize=16)
 if not historical_style:ax.set_ylabel('')

def build_figure2(df,log_size=True,historical_style=False):
 """Original five-panel layout/colors/fonts; default E requires record-log data.

 log_size=False is for explicit historical visual comparison only, never silently
 relabels raw headcount as a log value. Inputs are already-computed summaries.
 """
 fig=plt.figure(figsize=(19,8));gs=GridSpec(2,3,figure=fig,width_ratios=[2.6,1,1],wspace=.3,hspace=.42)
 labels=['Log wage change between\nconsecutive jobs','Upward seniority move (%)',
  'Cross-metro job change (%)','Destination employer\ncentrality',
  'Destination employer\nsize (log)' if log_size else 'Destination employer\nheadcount']
 if historical_style:
  # Explicit snapshots/comparison consumers only; production defaults above.
  labels[3]='Destination employer\ncentrality score'
  labels[4]='Destination employer\nsize' if log_size else 'Destination employer\nheadcount'
 outcomes=['log_wage_growth','promotion_at_entry','cross_metro_move','curr_pagerank_z',LOG_SIZE if log_size else 'curr_parent_headcount']
 axes=[]
 for i,(y,label) in enumerate(zip(outcomes,labels)):
  ax=fig.add_subplot(gs[:,0] if i==0 else gs[(i-1)//2,(i-1)%2+1]);axes.append(ax)
  draw_panel(ax,df,y,label,i,log_size,historical_style=historical_style)
 fig.supxlabel('Calendar quarter of job entry',fontsize=18,y=.015)
 return fig,axes

def fixture():
 import duckdb
 c=duckdb.connect();c.execute('CREATE TABLE x(g INTEGER,h DOUBLE)');c.execute('INSERT INTO x VALUES (0,0),(0,99),(0,NULL),(1,9),(1,9)')
 expr,y=statistic_spec('curr_parent_headcount');assert y==LOG_SIZE
 a=c.execute('SELECT avg(ln(1+h)),stddev_samp(ln(1+h)),count(h) FROM x WHERE g=0').fetchone()
 np.testing.assert_allclose(a[:2],[np.mean(np.log1p([0,99])),np.std(np.log1p([0,99]),ddof=1)])
 assert a[2]==2 and not np.isclose(a[0],np.log1p(np.mean([0,99])))
 b=c.execute('SELECT avg(ln(1+h)),stddev_samp(ln(1+h)),count(h) FROM x WHERE g=1').fetchone()
 assert b[1]==0 and b[2]==2
 assert statistic_spec('curr_pagerank_z')==('curr_pagerank_z','curr_pagerank_z')
 print('PASS recordwise log vs log(mean); original NULL denominator; SD/SE; zero allowed; D unchanged')
