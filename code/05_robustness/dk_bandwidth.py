#!/usr/bin/env python3
"""DK bandwidth and score influence diagnostics from 60 frozen monthly sums only."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from scipy.stats import t as student_t

LAGS = (6, 12, 18, 24)
MODELS = ('log_wage_growth__baseline', 'log_wage_growth__destination_NAICS2',
          'log_wage_growth__destination_firm_FE')


def read(path):
    with Path(path).open(newline='') as f:
        return list(csv.DictReader(f))


def write(path, rows):
    with Path(path).open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader();w.writerows(rows)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def hac(h, lag):
    return float(h @ h + 2*sum((1-j/(lag+1))*float(h[j:] @ h[:-j]) for j in range(1,lag+1)))


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--source', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    a=ap.parse_args();source=a.source.resolve();out=a.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    source_files=[source/p for p in ('inference_review.md','independent_validation.json','inference_comparison.csv')]
    for model in MODELS:
        source_files += [source/(model+s) for s in ('_monthly_scores.csv','_inference.csv','_model.json','_score_ACF.csv')]
    source_hashes={str(p):sha(p) for p in source_files}
    # Freeze all requested bandwidths and diagnostic definitions before computing.
    config=dict(source=str(source),out=str(out),started_at=datetime.now(timezone.utc).isoformat(),
                source_commit='0e06579403f046249e4ff617cdf57eb8150f6285',source_sha256=source_hashes,
                models=MODELS,lags=LAGS,kernel='Bartlett: 1-j/(L+1)',time_periods=60,df_t=59,
                correction='(N-1)/(N-K) * 60/59; K copied from validated DK model',
                ACF='R acf default: demeaned, denominator sum of all 60 centered squares, lags 1:24',
                influence='exact quadratic month/year allocation; score masking preserves 60 calendar positions, N/K/df and beta; no masked p-values or coefficient re-estimation',
                no_RAW_main_data_weights_or_model_fits_read=True,no_estimation=True)
    (out/'config.json').write_text(json.dumps(config,indent=2)+'\n')
    assert json.loads((source/'independent_validation.json').read_text())['status']=='PASS'
    results=[];acfs=[];lag_terms=[];months=[];years=[];mask_rows=[];summaries=[];checks=[]
    for model in MODELS:
        records=read(source/(model+'_monthly_scores.csv'))
        assert [int(x['time_month']) for x in records]==list(range(1,61))
        h=np.array([float(x['treatment_coefficient_influence_sum']) for x in records])
        assert np.isfinite(h).all()
        old=next(x for x in read(source/(model+'_inference.csv')) if x['method']=='DK_month_L12')
        meta=json.loads((source/(model+'_model.json')).read_text())
        beta=float(old['coefficient']);N=int(old['N']);K=int(old['df_K']);df=59
        multiplier=(N-1)/(N-K)*60/59
        assert int(old['df_t'])==df and int(old['time_clusters'])==60 and N==meta['n']
        centered=h-h.mean();denom=float(centered@centered)
        old_ac=read(source/(model+'_score_ACF.csv'))
        for lag in range(1,25):
            ac=float(centered[lag:]@centered[:-lag])/denom
            acfs.append(dict(model=model,lag=lag,ACF=ac,pairs_available=60-lag,formal_significance_test=False))
            if lag<=12:assert math.isclose(ac,float(old_ac[lag-1]['monthly_score_ACF']),rel_tol=1e-10,abs_tol=1e-13)
        for lag in LAGS:
            distances=np.abs(np.subtract.outer(np.arange(60),np.arange(60)))
            kernel=np.maximum(1-distances/(lag+1),0.)
            q=hac(h,lag);q_matrix=float(h@kernel@h)
            # Independent PSD construction: all zero-padded moving-window sums.
            q_windows=float(np.sum(np.convolve(h,np.ones(lag+1),mode='full')**2)/(lag+1))
            assert q>0 and np.linalg.eigvalsh(kernel).min()>-1e-12
            assert math.isclose(q,q_matrix,rel_tol=1e-12,abs_tol=1e-20)
            assert math.isclose(q,q_windows,rel_tol=1e-12,abs_tol=1e-20)
            variance=q*multiplier;se=math.sqrt(variance);t=beta/se;p=2*student_t.sf(abs(t),df)
            lo,hi=beta+np.array([-1,1])*student_t.ppf(.975,df)*se
            results.append(dict(model=model,lag_months=lag,coefficient=beta,SE=se,t_statistic=t,
                                p_value=float(p),CI_low=float(lo),CI_high=float(hi),N=N,T=int(old['T']),C=int(old['C']),
                                time_periods=60,df_t=df,df_K=K,finite_multiplier=multiplier,
                                lag_to_T=lag/60,kernel_scale_to_T=(lag+1)/60,unadjusted_DK_variance=q,
                                row_id_sha256=meta['row_id_sha256'],weights_sha256=meta['weights_sha256']))
            if lag==12:
                for key,value in [('SE',se),('t_statistic',t),('p_value',p),('CI_low',lo),('CI_high',hi)]:
                    assert math.isclose(float(old[key]),float(value),rel_tol=2e-11,abs_tol=1e-14),(model,key)
            for j in range(0,lag+1):
                product=float(h@h) if j==0 else float(h[j:]@h[:-j])
                weight=1-j/(lag+1)
                lag_terms.append(dict(model=model,bandwidth=lag,covariance_lag=j,pairs=60-j,
                                      raw_product_sum=product,Bartlett_weight=weight,
                                      adjusted_variance_contribution=multiplier*product*weight*(1 if j==0 else 2)))
            # c_t=h_t(Kh)_t allocates each cross-month term half to each endpoint.
            contribution=multiplier*h*(kernel@h)
            assert math.isclose(float(contribution.sum()),variance,rel_tol=1e-12)
            for j in range(60):
                months.append(dict(model=model,bandwidth=lag,year=2020+j//12,month=j%12+1,
                                   time_month=j+1,coefficient_influence_sum=float(h[j]),
                                   signed_variance_contribution=float(contribution[j]),
                                   signed_share=float(contribution[j]/variance),
                                   absolute_contribution_share=float(abs(contribution[j])/np.abs(contribution).sum()),
                                   diagonal_score_square_share=float(h[j]**2/(h@h))))
            for year in range(2020,2025):
                select=np.arange((year-2020)*12,(year-2019)*12)
                years.append(dict(model=model,bandwidth=lag,year=year,
                                  signed_variance_contribution=float(contribution[select].sum()),
                                  signed_share=float(contribution[select].sum()/variance),
                                  absolute_contribution_share=float(np.abs(contribution[select]).sum()/np.abs(contribution).sum()),
                                  diagonal_score_square_share=float((h[select]@h[select])/(h@h))))
            for unit in ('month','year'):
                unit_masks=[]
                for b in range(60 if unit=='month' else 5):
                    ix=np.array([b]) if unit=='month' else np.arange(b*12,(b+1)*12)
                    masked=h.copy();masked[ix]=0.
                    masked_q=hac(masked,lag)
                    exact_change=2*float(h[ix]@(kernel@h)[ix])-float(h[ix]@kernel[np.ix_(ix,ix)]@h[ix])
                    assert math.isclose(q-masked_q,exact_change,rel_tol=1e-10,abs_tol=1e-19)
                    assert masked_q>=0
                    label=f'{2020+b//12}-{b%12+1:02d}' if unit=='month' else str(2020+b)
                    row=dict(model=model,bandwidth=lag,masked_unit=unit,masked_label=label,
                             covariance_change_fraction=(q-masked_q)/q,diagnostic_SE_ratio=math.sqrt(masked_q/q),
                             original_beta_held_fixed=beta,calendar_positions_kept=60,
                             not_a_refitted_or_valid_subsample_inference=True)
                    mask_rows.append(row);unit_masks.append(row)
                lower=min(unit_masks,key=lambda x:x['diagnostic_SE_ratio']);upper=max(unit_masks,key=lambda x:x['diagnostic_SE_ratio'])
                summaries.append(dict(model=model,bandwidth=lag,masked_unit=unit,
                                      min_diagnostic_SE_ratio=lower['diagnostic_SE_ratio'],min_ratio_period=lower['masked_label'],
                                      max_diagnostic_SE_ratio=upper['diagnostic_SE_ratio'],max_ratio_period=upper['masked_label']))
            checks.append(dict(model=model,bandwidth=lag,lag_sum_equals_quadratic_and_moving_windows=True,
                               exact_month_and_year_allocation=True,lag12_matches_prior_fixest=lag==12))
    for filename,rows in [('dk_bandwidth_results.csv',results),('score_ACF_1_24.csv',acfs),
                          ('lag_variance_contributions.csv',lag_terms),('monthly_influence.csv',months),
                          ('yearly_influence.csv',years),('score_mask_diagnostics.csv',mask_rows),
                          ('score_mask_summary.csv',summaries),('numerical_checks.csv',checks)]:write(out/filename,rows)
    for p,expected in source_hashes.items():assert sha(p)==expected
    (out/'python_validation.json').write_text(json.dumps(dict(status='PASS',models=3,bandwidth_results=12,
        prior_DK12_reproduced=True,all_original_sample_weight_hashes_reused=True,
        source_files_unchanged=True,no_model_PS_or_upstream_data_read_or_estimation=True,
        exact_kernel_PSD_quadratic_moving_window_and_mask_checks=True),indent=2)+'\n')
    print(json.dumps(dict(out=str(out),status='PASS',models=3,bandwidth_results=12),indent=2))


if __name__=='__main__':main()
