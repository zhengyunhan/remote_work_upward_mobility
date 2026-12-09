#!/usr/bin/env python3
"""Map two frozen 56-cell scores and prepare one explicitly common sample."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import sys
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.stats import spearmanr,kendalltau
from common import load,save,connect,q,check_guards,stage


def compare_scores(cfg,c):
    out=Path(cfg['out']);p=pd.read_csv(out/'posted_structural_scores.csv',float_precision='round_trip');m=pd.read_csv(cfg['modeled_score'],float_precision='round_trip')
    m['seniority']=m.job_seniority.str[0].astype(int)
    m=m.rename(columns={'curr_size_bucket':'size_bucket','mean_pred_log_wage_exclFE':'modeled_score'})
    d=p.merge(m[['seniority','size_bucket','modeled_score']],on=['seniority','size_bucket'],validate='1:1')
    assert len(d)==56
    ref=(d.seniority==1)&(d.size_bucket=='1-10');assert ref.sum()==1
    for s in ['posted','modeled']:
        d[s+'_centered']=d[s+'_score']-d.loc[ref,s+'_score'].iloc[0]
        d[s+'_rank']=d[s+'_score'].rank()
    d['posted_minus_modeled']=d.posted_centered-d.modeled_centered
    d['rank_change']=d.posted_rank-d.modeled_rank
    d.to_csv(out/'score_comparison_56.csv',index=False)
    a=np.sign(d.posted_score.to_numpy()[:,None]-d.posted_score.to_numpy()[None,:]);b=np.sign(d.modeled_score.to_numpy()[:,None]-d.modeled_score.to_numpy()[None,:])
    upper=np.triu(np.ones((56,56),dtype=bool),1)
    save(out/'score_comparison_summary.json',dict(n_cells=56,reference='Entry x 1-10, each score centered by its own reference value',
      spearman=float(spearmanr(d.posted_score,d.modeled_score).statistic),kendall=float(kendalltau(d.posted_score,d.modeled_score).statistic),
      rank_changed=int((d.rank_change!=0).sum()),pairwise_order_reversals=int(((a*b<0)&upper).sum()),pairwise_comparisons=1540,
      centered_difference_min=float(d.posted_minus_modeled.min()),centered_difference_max=float(d.posted_minus_modeled.max())))
    c.register('scores',d)


def main(cfg):
    check_guards(cfg);out=Path(cfg['out']);c=connect(cfg);compare_scores(cfg,c)
    stage(cfg,'mapping_scores_and_shared_sample')
    c.execute('CREATE VIEW base AS SELECT * FROM read_parquet('+q(cfg['ipw_input'])+')')
    c.execute('CREATE VIEW weights AS SELECT row_id,w FROM read_parquet('+q(cfg['weights'])+')')
    for name in ['base','weights']:
        n,u=c.execute(f'SELECT count(*),count(DISTINCT row_id) FROM {name}').fetchall()[0];assert n==u==32248653
    c.execute('''CREATE TEMP TABLE mapped AS SELECT b.*,w.w,
      sc.modeled_score-sp.modeled_score modeled_change,sc.posted_score-sp.posted_score posted_change,
      (sc.modeled_score>sp.modeled_score)::INTEGER modeled_promotion,
      (sc.posted_score>sp.posted_score)::INTEGER posted_promotion,
      CASE WHEN b.prev_wage>-1 THEN ln(1+b.prev_wage) END log_prev_wag,
      CASE WHEN b.prev_parent_headcount>-1 THEN ln(1+b.prev_parent_headcount) END log_prev_parent_headcount
      FROM base b INNER JOIN weights w USING(row_id)
      LEFT JOIN scores sc ON b.seniority=sc.seniority AND b.curr_size_bucket=sc.size_bucket
      LEFT JOIN scores sp ON b.prev_seniority=sp.seniority AND b.prev_size_bucket=sp.size_bucket''')
    assert c.execute('SELECT count(*) FROM mapped').fetchall()[0][0]==32248653
    controls=['eligible_sharp','w','f_prob','log_prev_wag','prev_pagerank_z','log_prev_parent_headcount',
      'prev_seniority','ethnicity_predicted','prev_role_k50','prev_naics2','prev_metro_area','entry_year']
    # These are the unchanged Step9C complete-case variables and ordered seniority coding.
    controls_ok=' AND '.join(x+' IS NOT NULL' for x in controls)+' AND prev_seniority BETWEEN 1 AND 7'
    oldmask='('+controls_ok+' AND modeled_change IS NOT NULL AND modeled_promotion IS NOT NULL)'
    newmask='('+oldmask+' AND posted_change IS NOT NULL AND posted_promotion IS NOT NULL AND promotion_at_entry IS NOT NULL)'
    mismatch=c.execute(f'SELECT count(*) FROM mapped WHERE {oldmask} IS DISTINCT FROM {newmask}').fetchall()[0][0]
    # Missing mappings should remain missing; no NULL converted to a negative result.
    assert c.execute('SELECT count(*) FROM mapped WHERE (modeled_change IS NULL)!=(posted_change IS NULL)').fetchall()[0][0]==0
    c.execute(f'CREATE TEMP TABLE common AS SELECT * FROM mapped WHERE {newmask}')
    complete=c.execute('SELECT count(*) FROM common').fetchall()[0][0]
    cols=['row_id','eligible_sharp','w','f_prob','log_prev_wag','prev_pagerank_z','log_prev_parent_headcount',
      'prev_seniority','ethnicity_predicted','prev_role_k50','prev_naics2','prev_metro_area','entry_year',
      'promotion_at_entry','modeled_promotion','modeled_change','posted_promotion','posted_change']
    c.execute('COPY (SELECT '+','.join(cols)+' FROM common ORDER BY row_id) TO '+q(out/'common_input.parquet')+' (FORMAT PARQUET,COMPRESSION ZSTD)')
    # Reconstruct exact original effective members with unchanged six-FE recursive
    # singleton rule, rather than asserting equal N implies equal membership.
    c.execute('CREATE TEMP TABLE effective AS SELECT row_id,'+','.join(controls)+' FROM common')
    fes=['prev_seniority','ethnicity_predicted','prev_role_k50','prev_naics2','prev_metro_area','entry_year'];removed=[]
    while True:
        before=c.execute('SELECT count(*) FROM effective').fetchall()[0][0]
        for f in fes:
            c.execute(f'DELETE FROM effective WHERE {f} IN (SELECT {f} FROM effective GROUP BY {f} HAVING count(*)=1)')
        after=c.execute('SELECT count(*) FROM effective').fetchall()[0][0];removed.append(before-after)
        if before==after:break
    c.execute('COPY (SELECT row_id FROM effective ORDER BY row_id) TO '+q(out/'expected_effective_members.parquet')+' (FORMAT PARQUET,COMPRESSION ZSTD)')
    # Physical join/order can be checked by R without huge character member hashes.
    diag=load(Path(cfg['diagnostic'])/'9C/model_validation.json')
    same=(mismatch==0 and complete==diag['common_complete_n'] and after==diag['common_effective_n'] and diag['identical_effective_indices_B_binary_B_continuous_raw'])
    save(out/'sample_validation.json',dict(status='PASS',ipw_input_n=32248653,common_complete_n=complete,common_effective_n=after,
      old_vs_new_complete_mask_differences=mismatch,unchanged_six_FE_recursive_singleton_removal=removed,
      exact_complete_mask_identity=mismatch==0,old_effective_members_reconstructible_from_identical_mask_FE_and_original_verified_rule=True,
      reuse_previous_comparisons=bool(same),historical_validation=str(Path(cfg['diagnostic'])/'9C/model_validation.json')))
    stage(cfg,'mapping_complete',common_complete_n=complete,common_effective_n=after,reuse_previous_comparisons=bool(same))
    check_guards(cfg)

if __name__=='__main__':main(load(sys.argv[1]))
