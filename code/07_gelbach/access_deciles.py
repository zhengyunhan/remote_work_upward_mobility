#!/usr/bin/env python3
"""Portable consumer of the paper scientific functions; no private workflow operations."""

import sys as _sys
from pathlib import Path as _Path
_pkg=next(p for p in _Path(__file__).resolve().parents if (p/"run.py").is_file())
for _d in (_pkg/"code").glob("*"):
    if _d.is_dir():_sys.path.insert(0,str(_d))

import argparse

from pathlib import Path

from statistics import NormalDist

import numpy as np

import pandas as pd

from step10_common import connect, guards, load, now, save, sha, stage

def summarize(df):
    """Exact approved qcut and unweighted Bernoulli counts, retaining ties."""
    assert len(df) and df.eligible_sharp.isin([0, 1]).all()
    assert np.isfinite(df.prev_wage.to_numpy()).all(), 'Nonfinite previous wage: stop, do not silently change sample'
    codes, edges = pd.qcut(df.prev_wage, q=10, labels=False,
                          duplicates='drop', retbins=True)
    assert not codes.isna().any(), 'Degenerate qcut: cannot silently redefine deciles'
    df['wage_decile'] = (codes + 1).astype('int8')
    sm = df.groupby('wage_decile', observed=True).agg(
        denominator=('eligible_sharp', 'size'), numerator=('eligible_sharp', 'sum'),
        missing_wage_growth=('growth_missing', 'sum')).reset_index()
    sm['numerator'] = sm.numerator.astype('int64')
    sm['control'] = sm.denominator - sm.numerator
    sm['access'] = sm.numerator / sm.denominator
    sm['se_binomial'] = np.sqrt(sm.access * (1 - sm.access) / sm.denominator)
    z = NormalDist().inv_cdf(.975)
    den = 1 + z*z / sm.denominator
    mid = (sm.access + z*z/(2*sm.denominator)) / den
    half = z*np.sqrt(sm.access*(1-sm.access)/sm.denominator + z*z/(4*sm.denominator**2)) / den
    sm['ci_low_wilson95'] = np.maximum(0, mid-half)
    sm['ci_high_wilson95'] = np.minimum(1, mid+half)
    sm['wage_decile_label'] = 'D' + sm.wage_decile.astype(str)
    cut = pd.DataFrame(dict(wage_decile=range(1, len(edges)), lower=edges[:-1], upper=edges[1:]))
    cut['lower_inclusive'] = cut.wage_decile == 1
    cut['upper_inclusive'] = True
    assert len(sm) == len(cut)
    return sm, cut, edges

def produce(cfg):
    guards(cfg)
    out = Path(cfg['out'])
    c = connect(cfg)
    stage(cfg, 'figure5a_narrow_read')
    # Valid prior wage follows the original nonmissing rule, with a fatal finite
    # check below. No positivity restriction, wage-growth filter, or IPW join.
    from step10_common import q
    sql = f"""SELECT eligible_sharp, prev_wage,
        log_wage_growth IS NULL AS growth_missing
        FROM read_parquet({q(cfg['main'])})
        WHERE country='United States' AND entry_year BETWEEN 2020 AND 2024
        AND eligible_sharp IN (0,1) AND prev_wage IS NOT NULL"""
    df = c.execute(sql).df()
    stage(cfg, 'figure5a_exact_pandas_qcut', n=len(df))
    sm, cut, edges = summarize(df)
    # Independent boundary assignment/counts on the same narrow read; no second
    # scan of the main table. Right-closed bins, minimum explicitly included.
    c.register('f5a', df)
    case = 'CASE ' + ' '.join(f'WHEN prev_wage <= {float(x)!r} THEN {i}'
                              for i, x in enumerate(edges[1:], 1)) + ' END'
    mismatches = c.execute('SELECT count(*) FROM f5a WHERE wage_decile IS DISTINCT FROM (' + case + ')').fetchone()[0]
    assert mismatches == 0
    chk = c.execute('SELECT ' + case + ''' AS wage_decile, count(*) AS denominator,
        sum(eligible_sharp)::BIGINT AS numerator,
        sum(growth_missing)::BIGINT AS missing_wage_growth
        FROM f5a GROUP BY 1 ORDER BY 1''').df()
    for field in ['wage_decile', 'denominator', 'numerator', 'missing_wage_growth']:
        np.testing.assert_array_equal(sm[field], chk[field])
    # Independent counts and interval identities, not just a shared pandas formula.
    n, tr, missing = c.execute('SELECT count(*),sum(eligible_sharp),sum(growth_missing) FROM f5a').fetchone()
    assert sm.denominator.sum() == n and sm.numerator.sum() == tr
    assert sm.control.sum() == n-tr and sm.missing_wage_growth.sum() == missing
    np.testing.assert_allclose(sm.access, chk.numerator / chk.denominator, atol=0, rtol=0)
    assert ((sm.ci_low_wilson95 <= sm.access) & (sm.access <= sm.ci_high_wilson95)).all()
    assert sm.ci_low_wilson95.between(0, 1).all() and sm.ci_high_wilson95.between(0, 1).all()
    # Do not replace B's independently established sample or cutpoints.
    b = load(Path(cfg['base_out']) / 'figure5B_validation.json')
    assert n-int(missing) == b['N'], 'Unexpected difference from saved B sample; report before publishing'
    sm.to_csv(out / 'figure5A_access_by_decile.csv', index=False)
    cut.merge(sm[['wage_decile', 'denominator', 'numerator']], validate='1:1').to_csv(
        out / 'figure5A_decile_cutpoints.csv', index=False)
    save(out / 'figure5A_validation.json', dict(status='PASS', N=int(n), treated=int(tr),
         control=int(n-tr), missing_wage_growth_retained=int(missing), n_deciles=len(edges)-1,
         sample_query=sql, weights='none; no IPW sample restrictions',
         quantile='pandas.qcut(q=10, labels=False, duplicates=drop, retbins=True)',
         boundary='right-closed; lowest value included; ties retained together',
         cutpoints=list(map(float, edges)), independent_boundary_mismatches=int(mismatches),
         independent_group_count_checks='exact match', original_reproduction_claimed=False,
         original_producer_found=False, researcher_approved_denominator='option1_matched_entries',
         se='sqrt(p*(1-p)/n)', ci='Wilson score 95%, z=NormalDist().inv_cdf(.975)',
         inference_limit='Descriptive binomial intervals assume independent entries; repeated workers/clustering not accounted for. Not causal or regression inference.',
         figure5B_N=b['N'], figure5B_unchanged=True, figure5B_cutpoints=b['cutpoints'],
         pandas=pd.__version__, numpy=np.__version__))
    save(out / 'figure5A_status.json', dict(state='computed_validated_pending_review',
         researcher_approved_option=1, original_reproduction_claimed=False,
         awaiting_review=True, N=int(n)))
    (out / 'figure5AB_caption_notes.md').write_text(
        'Figure 5A uses unweighted remote-eligible entries / all matched eligible entries '
        'within previous-wage deciles, for current US jobs starting in 2020–2024 with '
        'nonmissing finite previous wage and eligible_sharp in {0,1}. Wage-growth '
        'observability and baseline IPW covariate completeness are not required. '
        'This denominator was newly confirmed by the researcher; the original '
        'Figure 5A producer was not located, so exact reproduction is not claimed.\n\n'
        'A uses its own pandas qcut(q=10, duplicates="drop") cutpoints. B remains '
        'unchanged: it additionally requires observed wage growth and uses its own '
        'cutpoints. The panels therefore use different valid samples and bins. '
        'A intervals are descriptive Wilson 95% intervals, without worker/cluster '
        'adjustment; B retains its original mean ± 1.96 SE intervals.\n')
    save(out / 'source_fingerprints.json', {str(p): sha(p) for p in
         [Path(cfg['root'])/'code/07_gelbach/access_deciles.py', Path(cfg['root'])/'run.py']})
    guards(cfg)
    stage(cfg, 'figure5a_complete', N=int(n), treated=int(tr), control=int(n-tr),
          missing_wage_growth_retained=int(missing))

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--config',required=True);a=p.parse_args();produce(load(a.config))
