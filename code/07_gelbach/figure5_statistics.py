#!/usr/bin/env python3
"""Compute group wage-growth summaries by previous-wage decile."""

import sys as _sys
from pathlib import Path as _Path
_pkg=next(p for p in _Path(__file__).resolve().parents if (p/"run.py").is_file())
for _d in (_pkg/"code").glob("*"):
    if _d.is_dir():_sys.path.insert(0,str(_d))

import argparse,json,subprocess

from pathlib import Path

import numpy as np,pandas as pd

from step10_common import *

def figure5b(cfg):
 guards(cfg)
 out=Path(cfg['out'])
 out.mkdir(parents=True,exist_ok=True)
 c=connect(cfg)
 stage(cfg,'figure5b_narrow_read')
 # Original WHERE clauses. No IPW join/weighting, additional wage/PS restrictions,
 # or occupation filters. Country is only a predicate, not a repeated string column.
 sql=f"""SELECT eligible_sharp,prev_wage,log_wage_growth FROM read_parquet({q(cfg['main'])})
 WHERE country='United States' AND log_wage_growth IS NOT NULL AND prev_wage IS NOT NULL AND eligible_sharp IN (0,1)"""
 df=c.execute(sql).df();assert np.isfinite(df[['prev_wage','log_wage_growth']].to_numpy()).all()
 stage(cfg,'figure5b_original_pandas_qcut',n=len(df))
 codes,edges=pd.qcut(df.prev_wage,q=10,labels=False,duplicates='drop',retbins=True)
 df['wage_decile']=(codes+1).astype('int8');assert not df.wage_decile.isna().any()
 sm=df.groupby(['wage_decile','eligible_sharp'],observed=True).agg(n=('log_wage_growth','size'),mean_w=('log_wage_growth','mean'),sd_w=('log_wage_growth','std')).reset_index()
 sm['se_w']=sm.sd_w/np.sqrt(sm.n);sm['ci_low']=sm.mean_w-1.96*sm.se_w;sm['ci_high']=sm.mean_w+1.96*sm.se_w
 sm['group']=np.where(sm.eligible_sharp==1,'Remote-eligible job','On-site-dominant job');sm['wage_decile_label']='D'+sm.wage_decile.astype(str)
 sm.to_csv(out/'figure5B_wage_growth_by_decile.csv',index=False)
 # Independent boundary implementation and SQL group moments on the SAME in-memory
 # three-column read. This avoids another main-table scan or wide data copy.
 c.register('f5b',df)
 case='CASE '+' '.join(f'WHEN prev_wage<={float(x)!r} THEN {i}' for i,x in enumerate(edges[1:],1))+' END'
 mismatch=c.execute('SELECT count(*) FROM f5b WHERE wage_decile IS DISTINCT FROM ('+case+')').fetchall()[0][0]
 assert mismatch==0
 check=c.execute('SELECT '+case+' AS wage_decile,eligible_sharp,count(*) n,avg(log_wage_growth) mean_w,stddev_samp(log_wage_growth) sd_w FROM f5b GROUP BY ALL ORDER BY 1,2').df()
 z=sm.merge(check,on=['wage_decile','eligible_sharp'],suffixes=('_pandas','_sql'),validate='1:1');assert len(z)==len(sm)
 assert (z.n_pandas==z.n_sql).all();me=float(np.max(abs(z.mean_w_pandas-z.mean_w_sql)));se=float(np.max(abs(z.sd_w_pandas-z.sd_w_sql)))
 assert me<1e-10 and se<1e-10 and int(sm.n.sum())==len(df)
 cut=pd.DataFrame(dict(wage_decile=range(1,len(edges)),lower=edges[:-1],upper=edges[1:]))
 sums=sm.assign(treated=np.where(sm.eligible_sharp==1,sm.n,0),control=np.where(sm.eligible_sharp==0,sm.n,0)).groupby('wage_decile').agg(N=('n','sum'),treated=('treated','sum'),control=('control','sum')).reset_index()
 cut=cut.merge(sums,on='wage_decile',validate='1:1');cut.to_csv(out/'figure5B_decile_cutpoints.csv',index=False)
 # Groupwise marginal difference is descriptive, not a new regression or SE test.
 dif=sm.pivot(index='wage_decile',columns='eligible_sharp',values='mean_w').rename(columns={0:'onsite_mean',1:'remote_mean'}).reset_index()
 dif['remote_minus_onsite']=dif.remote_mean-dif.onsite_mean;dif.to_csv(out/'figure5B_descriptive_gaps.csv',index=False)
 save(out/'figure5B_validation.json',dict(status='PASS',N=len(df),treated=int(df.eligible_sharp.sum()),control=int(len(df)-df.eligible_sharp.sum()),n_deciles=len(edges)-1,
  sample_query=sql,weights='none: original descriptive producer',quantile='pandas.qcut(q=10,labels=False,duplicates=drop); same original algorithm, not ntile',
  boundary='right-closed; lowest value included; ties retained together',cutpoints=list(map(float,edges)),
  same_read_independent_boundary_mismatches=mismatch,max_mean_error=me,max_sd_error=se,CI='mean +/- 1.96 * sample_sd(ddof=1)/sqrt(n)',
  pandas=pd.__version__,numpy=np.__version__,figure5A_denominator_inferred=False))
 guards(cfg);stage(cfg,'figure5b_complete',n=len(df),n_deciles=len(edges)-1)

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--config',required=True);a=p.parse_args();figure5b(load(a.config))
