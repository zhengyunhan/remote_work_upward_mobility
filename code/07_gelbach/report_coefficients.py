#!/usr/bin/env python3
"""Portable consumer of the paper scientific functions; no private workflow operations."""

import sys as _sys
from pathlib import Path as _Path
_pkg=next(p for p in _Path(__file__).resolve().parents if (p/"run.py").is_file())
for _d in (_pkg/"code").glob("*"):
    if _d.is_dir():_sys.path.insert(0,str(_d))

import csv

import json

import math

from datetime import datetime, timezone

from pathlib import Path

import sys

from scipy.stats import t

from step10_common import guards, load, save, sha

def rows(path):
    with Path(path).open(newline='') as f:
        return list(csv.DictReader(f))

def write_rows(path, records):
    p = Path(path); p.parent.mkdir(parents=True, exist_ok=True)
    with p.open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(records[0]), lineterminator='\n'); w.writeheader(); w.writerows(records)

def corrected(records, audit):
    assert len(records) == 6 and len(audit) == 8
    assert {int(a['n_year']) for a in audit.values()} == {5}
    df = min(int(audit['full']['n_year']), int(audit['full']['n_metro']))-1
    assert df == 4
    result = []
    for old in records:
        new = {k: v for k, v in old.items() if k not in ['beta_sig', 'pi_sig']}
        for prefix in ['beta', 'pi']:
            coef, se = float(old[prefix+'_k']), float(old[prefix+'_se'])
            assert math.isfinite(coef) and math.isfinite(se) and se > 0
            new[prefix+'_p'] = repr(float(2*t.sf(abs(coef/se), df)))
        new['coefficient_inference_df'] = str(df)
        new['contribution_inference'] = 'not_tested'
        # Exact string-level invariance of every non-inference field.
        assert all(new[k] == v for k, v in old.items()
                   if k not in ['beta_p', 'pi_p', 'beta_sig', 'pi_sig'])
        result.append(new)
    return result

if __name__=='__main__':
 import argparse
 p=argparse.ArgumentParser();p.add_argument('--raw',required=True);p.add_argument('--audit',required=True);p.add_argument('--out',required=True);a=p.parse_args()
 target=Path(a.out)
 if target.exists():raise FileExistsError(target)
 write_rows(target,corrected(rows(a.raw),{r['model']:r for r in rows(a.audit)}))
