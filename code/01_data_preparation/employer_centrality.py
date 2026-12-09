#!/usr/bin/env python3
"""Published weighted PageRank kernels; fixed reviewed employer-ID exclusions."""

# Portable sibling-module lookup; no external project checkout is needed.
import sys as _sys
from pathlib import Path as _Path
_pkg = next(p for p in _Path(__file__).resolve().parents if (p / "run.py").is_file())
for _dir in (_pkg / "code").glob("*"):
    if _dir.is_dir(): _sys.path.insert(0, str(_dir))

import argparse

from datetime import datetime, timezone

import hashlib

import json

from pathlib import Path

import time

import duckdb

import numpy as np

import pyarrow as pa

from scipy import sparse

from pipeline_paths import load_config, prepare_output, assert_unique_keys

from company_pipeline import (Stage, q, configure, prepare_cache, attach_cache,
                              write_json, publish, LEGACY_BLOCK_IDS)

ALPHA = 0.85

RESIDUAL_TOL = 1e-12

STABILITY_TOL = 1e-10

MAX_ITER = 1000

def transition_sql():
    # Preserve date precedence and dedup; resolve exact date ties deterministically.
    return """
    WITH filtered_real AS (
      SELECT p.*,COALESCE(p.uprcid,p.rcid) AS company_id
      FROM positions p LEFT JOIN legacy_blocks b
        ON COALESCE(p.uprcid,p.rcid)=b.company_id
      WHERE p.user_id IS NOT NULL AND COALESCE(p.uprcid,p.rcid) IS NOT NULL
        AND p.start_dt>=DATE '2020-01-01' AND p.start_dt<DATE '2025-01-01'
        AND b.company_id IS NULL
    ), dedup AS (
      SELECT * FROM (
        SELECT *,ROW_NUMBER() OVER (
          PARTITION BY user_id,company_id,start_dt ORDER BY position_id NULLS LAST
        ) AS rn FROM filtered_real
      ) t WHERE rn=1
    ), ordered AS (
      SELECT *,ROW_NUMBER() OVER (
        PARTITION BY user_id ORDER BY start_dt,COALESCE(end_dt,DATE '2999-12-31'),
          position_id NULLS LAST,company_id
      ) AS seq FROM dedup
    ), transitions AS (
      SELECT user_id,company_id AS company_from,
        LEAD(company_id) OVER (PARTITION BY user_id ORDER BY seq) AS company_to,
        country AS from_country,
        LEAD(country) OVER (PARTITION BY user_id ORDER BY seq) AS to_country,
        start_dt AS from_start,end_dt AS from_end,
        LEAD(start_dt) OVER (PARTITION BY user_id ORDER BY seq) AS to_start,
        1.0::DOUBLE AS unit_w FROM ordered
    ) SELECT * FROM transitions
      WHERE company_to IS NOT NULL AND company_to<>company_from AND to_start IS NOT NULL
    """

def build_edges(con, excluded):
    con.execute('CREATE TABLE candidate_edges AS SELECT company_from,company_to,'
                'SUM(unit_w) AS flow_count,COUNT(DISTINCT user_id) AS movers '
                'FROM (' + transition_sql() + ') GROUP BY company_from,company_to')
    con.execute('CREATE TEMP TABLE added_exclusions(company_id BIGINT PRIMARY KEY)')
    if excluded:
        con.executemany('INSERT INTO added_exclusions VALUES (?)', [(x,) for x in excluded])
    # New generic IDs act ONLY on already determined edges: never resequence careers.
    con.execute('CREATE TABLE clean_edges AS SELECT e.* FROM candidate_edges e '
                'WHERE NOT EXISTS(SELECT 1 FROM added_exclusions x '
                'WHERE x.company_id=e.company_from OR x.company_id=e.company_to)')
    for table in ['candidate_edges', 'clean_edges']:
        assert_unique_keys(con, table, ['company_from', 'company_to'])
        if con.execute(f'SELECT 1 FROM {table} WHERE flow_count<=0 OR movers<=0 '
                       'OR movers>flow_count OR company_from=company_to LIMIT 1').fetchone():
            raise ValueError('Invalid aggregated edge')
    counts = {}
    for table in ['candidate_edges', 'clean_edges']:
        n, flow, movers = con.execute(f'SELECT COUNT(*),COALESCE(SUM(flow_count),0),'
                                     f'COALESCE(SUM(movers),0) FROM {table}').fetchone()
        counts[table] = {'edge_rows': n, 'flow_count': flow, 'edge_movers_sum': movers}
    counts['removed_edge_rows'] = counts['candidate_edges']['edge_rows'] - counts['clean_edges']['edge_rows']
    counts['removed_flow_count'] = counts['candidate_edges']['flow_count'] - counts['clean_edges']['flow_count']
    return counts

def sparse_graph(con, edges):
    nodes = con.execute(f'SELECT company_from AS company_id FROM {edges} '
        f'UNION SELECT company_to FROM {edges} ORDER BY company_id').fetchnumpy()['company_id']
    nodes = np.asarray(nodes, dtype=np.int64)
    con.register('node_input', pa.table({'company_id': nodes, 'idx': np.arange(len(nodes), dtype=np.int64)}))
    con.execute('CREATE OR REPLACE TEMP TABLE node_index AS SELECT * FROM node_input')
    con.unregister('node_input')
    reader = con.sql(f'SELECT a.idx AS src,b.idx AS dst,e.flow_count AS w '
        f'FROM {edges} e JOIN node_index a ON e.company_from=a.company_id '
        'JOIN node_index b ON e.company_to=b.company_id').to_arrow_reader(batch_size=1_000_000)
    chunks = [[], [], []]
    for batch in reader:
        for i in range(3):
            chunks[i].append(batch.column(i).to_numpy(zero_copy_only=False))
    src, dst, weights = [np.concatenate(c) if c else np.empty(0, dtype=d)
                        for c, d in zip(chunks, [np.int64, np.int64, np.float64])]
    del chunks
    n = len(nodes)
    outflow = np.bincount(src, weights=weights, minlength=n)
    if len(weights):
        weights /= outflow[src]
    matrix = sparse.coo_matrix((weights, (dst, src)), shape=(n, n)).tocsr()
    return nodes, matrix, outflow == 0

def solve_pagerank(matrix, dangling, *, tol=RESIDUAL_TOL, start=None, max_iter=MAX_ITER,
                   progress=None):
    n = matrix.shape[0]
    if n == 0:
        return np.empty(0), {'iterations': 0, 'residual_l1': 0.0, 'probability_sum': 0.0,
                             'converged': True, 'nodes': 0, 'edges': 0}
    x = np.full(n, 1.0/n) if start is None else np.array(start, dtype=np.float64, copy=True)
    begin = time.monotonic()
    def apply(v):
        return ALPHA * (matrix @ v + v[dangling].sum()/n) + (1-ALPHA)/n
    for iteration in range(1, max_iter + 1):
        new = apply(x)
        delta = float(np.abs(new-x).sum())
        x = new
        if progress and (iteration == 1 or iteration % 10 == 0 or delta <= tol):
            progress(iteration=iteration, global_delta_l1=delta,
                     solver_elapsed_seconds=time.monotonic()-begin)
        if delta <= tol:
            residual = float(np.abs(apply(x)-x).sum())
            mass = float(x.sum())
            if residual > tol or not np.isfinite(x).all() or x.min() < 0 or abs(mass-1) > 1e-10:
                raise ValueError('PageRank residual/probability validation failed')
            return x, {'iterations': iteration, 'residual_l1': residual,
                       'last_delta_l1': delta, 'probability_sum': mass, 'converged': True,
                       'nodes': n, 'edges': matrix.nnz, 'alpha': ALPHA,
                       'global_tolerance': tol, 'elapsed_seconds': time.monotonic()-begin}
    raise RuntimeError(f'PageRank did not converge after {max_iter} iterations')

def prestige_table(con, edges, table, nodes, values):
    con.register('rank_input', pa.table({'company_id': nodes, 'pagerank': values}))
    con.execute(f"""CREATE TABLE {table} AS
    WITH universe AS (
      SELECT company_id FROM rank_input UNION SELECT company_id FROM legacy_blocks
    ), inf AS (SELECT company_to AS company_id,SUM(flow_count) AS inflow FROM {edges} GROUP BY 1),
    outf AS (SELECT company_from AS company_id,SUM(flow_count) AS outflow FROM {edges} GROUP BY 1),
    joined AS (
      SELECT u.company_id,COALESCE(i.inflow,0.0) AS inflow,COALESCE(o.outflow,0.0) AS outflow,
        COALESCE(r.pagerank,0.0) AS pagerank FROM universe u
      LEFT JOIN inf i USING(company_id) LEFT JOIN outf o USING(company_id)
      LEFT JOIN rank_input r USING(company_id)
    ), stats AS (SELECT AVG(pagerank) AS mu,STDDEV_POP(pagerank) AS sigma FROM joined)
    SELECT j.company_id,j.inflow,j.outflow,j.inflow-j.outflow AS net_flow,
      j.inflow/NULLIF(j.inflow+j.outflow,0) AS inflow_share,j.pagerank,
      CASE WHEN s.sigma IS NULL OR s.sigma=0 THEN 0.0 ELSE (j.pagerank-s.mu)/s.sigma END AS pagerank_z
    FROM joined j CROSS JOIN stats s""")
    con.unregister('rank_input')
    assert_unique_keys(con, table, ['company_id'])
    if con.execute(f'SELECT 1 FROM {table} p JOIN legacy_blocks b USING(company_id) '
                   'WHERE pagerank<>0 OR inflow<>0 OR outflow<>0 LIMIT 1').fetchone():
        raise ValueError('Legacy pseudo-employer no longer has original zero rule')

def ranking_tables(con):
    # Exact published Table S4 rule: all-history RAW parent (no rcid fallback),
    # raw start present, nonblank country; US modal, >=2000 US and >=5000 total.
    con.execute("""CREATE TEMP TABLE ranking_candidates AS
      SELECT company_id FROM (SELECT company_id FROM preclean_prestige ORDER BY pagerank_z DESC LIMIT 20000)
      UNION SELECT company_id FROM (SELECT company_id FROM clean_prestige ORDER BY pagerank_z DESC LIMIT 20000)""")
    con.execute("""CREATE TEMP TABLE country_counts AS
      SELECT p.uprcid AS company_id,p.country,COUNT(*) AS n_spells
      FROM positions p JOIN ranking_candidates c ON p.uprcid=c.company_id
      WHERE p.country IS NOT NULL GROUP BY 1,2""")
    con.execute("""CREATE TEMP TABLE us_employers AS
      SELECT company_id,SUM(n_spells) AS all_spells,
        SUM(CASE WHEN country='United States' THEN n_spells ELSE 0 END) AS us_spells
      FROM country_counts GROUP BY 1 HAVING SUM(n_spells)>=5000
        AND SUM(CASE WHEN country='United States' THEN n_spells ELSE 0 END)>=2000
        AND arg_min(country,struct_pack(n:=-n_spells,c:=country))='United States'""")
    con.execute("""CREATE TEMP TABLE ranking_names AS SELECT company_id,name FROM (
      SELECT uprcid AS company_id,TRIM(regexp_replace(upname,' *\\([^)]*\\)$','')) AS name,
        ROW_NUMBER() OVER(PARTITION BY uprcid ORDER BY COUNT(*) DESC,name) AS rn
      FROM mapping WHERE uprcid IN (SELECT company_id FROM ranking_candidates) AND upname IS NOT NULL
        AND TRIM(regexp_replace(upname,' *\\([^)]*\\)$',''))<>'' GROUP BY 1,2) WHERE rn=1""")
    for version in ['preclean', 'clean']:
        con.execute(f"""CREATE TABLE {version}_top100 AS
          WITH candidates AS (SELECT * FROM {version}_prestige ORDER BY pagerank_z DESC LIMIT 20000)
          SELECT ROW_NUMBER() OVER(ORDER BY p.pagerank_z DESC,p.company_id) AS rank,p.company_id,
            COALESCE(n.name,CAST(p.company_id AS VARCHAR)) AS employer,p.pagerank,p.pagerank_z,
            u.us_spells,u.all_spells FROM candidates p JOIN us_employers u USING(company_id)
          LEFT JOIN ranking_names n USING(company_id) ORDER BY rank LIMIT 100""")
    con.execute("""CREATE TABLE top20_comparison AS
      SELECT COALESCE(a.company_id,b.company_id) AS company_id,COALESCE(a.employer,b.employer) AS employer,
        a.rank AS preclean_rank,b.rank AS clean_rank,a.pagerank AS preclean_pagerank,b.pagerank AS clean_pagerank,
        x.company_id IS NOT NULL AS newly_excluded
      FROM (SELECT * FROM preclean_top100 WHERE rank<=20) a
      FULL JOIN (SELECT * FROM clean_top100 WHERE rank<=20) b USING(company_id)
      LEFT JOIN added_exclusions x ON x.company_id=COALESCE(a.company_id,b.company_id)""")


EXCLUDE_IDS = [92793476]  # Additional placeholder node; original legacy screen is separate.
RETAIN_IDS = [98784324]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config')
    parser.add_argument('--stage',choices=['prepare','compute'],required=True)
    parser.add_argument('--include-before',action='store_true',help='Optional same-snapshot incremental ranking check')
    args=parser.parse_args();cfg=load_config(args.config);stage=Stage(None)
    if args.stage=='prepare':return prepare_cache(cfg,stage)
    for key in ['prestige_parent','company_flows']:prepare_output(cfg[key])
    con=duckdb.connect(str(prepare_output(cfg['pagerank_work_db'])))
    try:
        configure(con,cfg);meta=attach_cache(con,cfg)
        edges=build_edges(con,EXCLUDE_IDS);solvers={}
        versions=[('preclean','candidate_edges'),('clean','clean_edges')] if args.include_before else [('clean','clean_edges')]
        for version,table in versions:
            nodes,matrix,dangling=sparse_graph(con,table)
            loose,_=solve_pagerank(matrix,dangling,tol=STABILITY_TOL)
            values,summary=solve_pagerank(matrix,dangling,start=loose)
            if not np.array_equal(np.lexsort((nodes,-loose))[:100],np.lexsort((nodes,-values))[:100]):
                raise ValueError('Top 100 unstable at stricter precision')
            prestige_table(con,table,version+'_prestige',nodes,values);solvers[version]=summary
            del nodes,matrix,dangling,loose,values
        if args.include_before:
            ranking_tables(con)
            review=Path(cfg['company_review_dir']);review.mkdir(parents=True,exist_ok=True)
            for version in ['preclean','clean']:
                dest=prepare_output(review/(version+'_top20.csv'))
                con.execute('COPY (SELECT * FROM '+version+'_top100 WHERE rank<=20 ORDER BY rank) TO '+q(dest)+' (FORMAT CSV,HEADER)')
        products={Path(cfg['company_flows']):('SELECT * FROM clean_edges',"FORMAT PARQUET,COMPRESSION 'snappy'"),
                  Path(cfg['prestige_parent']):('SELECT * FROM clean_prestige',"FORMAT PARQUET,COMPRESSION 'snappy'")}
        publish(con,products,Path(cfg['company_review_dir'])/'pagerank_manifest.json',
                dict(excluded_additional_ids=EXCLUDE_IDS,retained_named_id=RETAIN_IDS,edge_summary=edges,solver=solvers,input_cache=cfg['company_cache_db']))
    finally:con.close()

if __name__=='__main__':main()
