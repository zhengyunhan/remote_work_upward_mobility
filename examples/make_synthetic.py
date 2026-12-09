#!/usr/bin/env python3
"""Create wholly artificial job-entry examples. Not sampled from any supplier data."""
import argparse,json
from pathlib import Path
import numpy as np
import pandas as pd

def make(out,n=12000):
 out=Path(out);out.mkdir(parents=True,exist_ok=False);rng=np.random.default_rng(20261209)
 year=rng.integers(2020,2025,n);role=rng.choice(['SYNTH_A','SYNTH_B','SYNTH_C','SYNTH_D','SYNTH_E'],n)
 prevrole=rng.choice(['SYNTH_A','SYNTH_B','SYNTH_C','SYNTH_D','SYNTH_E'],n)
 area=rng.choice([f'SYNTH_AREA_{i}' for i in range(24)],n)
 f=rng.uniform(.05,.95,n);wage=np.exp(rng.normal(10.7,.35,n));sen=rng.integers(1,8,n)
 size=np.exp(rng.normal(5,.9,n));prevz=rng.normal(size=n)
 ps=1/(1+np.exp(-(-2.7+.35*f+.1*(np.log1p(wage)-10.7)-.05*prevz)))
 treat=rng.binomial(1,ps);remote=np.where(treat,.75,.25)
 d=pd.DataFrame(dict(row_id=np.arange(1,n+1),user_id=np.arange(1,n+1),eligible_sharp=treat,
 country='United States',entry_year=year,entry_month=pd.to_datetime(dict(year=year,month=rng.integers(1,13,n),day=np.ones(n,dtype=int))),
 f_prob=f,ethnicity_predicted=rng.choice(['A','B','C'],n),prev_role_k50=prevrole,role_k50=role,
 prev_seniority=sen,seniority=rng.integers(1,8,n),prev_wage=wage,entry_wage=wage*np.exp(rng.normal(.02,.15,n)),
 prev_pagerank_z=prevz,curr_pagerank_z=-.1*treat+rng.normal(size=n),prev_parent_headcount=size,
 curr_parent_headcount=np.exp(rng.normal(5,.9,n)),prev_naics2=rng.choice(['51','54','62','72'],n),
 naics2=rng.choice(['51','54','62','72'],n),prev_metro_area=area,metro_area=rng.choice([f'SYNTH_AREA_{i}' for i in range(24)],n),
 job_category=rng.choice(['Engineer','Other'],n),time_to_hire_days=rng.integers(-90,1,n),rcid=rng.integers(1,121,n),
 size_pair_observed=True,curr_size_bucket='51-200',prev_size_bucket='51-200',remote_share_single=remote,total_posts_single=8))
 d['log_wage_growth']=np.log(d.entry_wage)-np.log(d.prev_wage)
 d['promotion_at_entry']=(d.seniority>d.prev_seniority).astype(int)
 d['cross_metro_move']=(d.metro_area!=d.prev_metro_area).astype(int)
 d.to_parquet(out/'main.parquet',index=False)
 # Outcome missingness must not remove observations from the other outcome models.
 d.loc[0,'curr_pagerank_z']=np.nan;d.loc[1,'log_wage_growth']=np.nan
 d.to_parquet(out/'main_missing.parquet',index=False)
 availability=d[['metro_area','naics2','entry_year']].drop_duplicates().copy()
 availability['country']='United States';availability=availability.rename(columns={'entry_year':'year'})
 availability['avail_remote_share']=rng.uniform(.05,.8,len(availability));availability.to_parquet(out/'availability.parquet',index=False)
 (out/'SYNTHETIC.json').write_text(json.dumps(dict(synthetic=True,seed=20261209,rows=n,
 note='All IDs, categories, wages, geography and outcomes are invented; no real records or official estimates.'),indent=2))
 print(out.resolve())
if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',default='work/synthetic');p.add_argument('--rows',type=int,default=12000)
 a=p.parse_args();make(a.out,a.rows)
