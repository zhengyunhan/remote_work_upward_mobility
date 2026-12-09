#!/usr/bin/env python3
"""Apply the destination-entry period restriction and summarize December posting matches."""
import sys
_pkg=next(p for p in __import__("pathlib").Path(__file__).resolve().parents if (p/"run.py").exists())
sys.path.insert(0,str(_pkg/"code/shared"))
import argparse
from pathlib import Path

import duckdb

from step12_common import guards, load, save, sqlpath, stage, write

DECEMBER = "DATE '2020-12-01'"
APRIL = "DATE '2021-04-01'"
WINDOW = f"entry_month >= {DECEMBER} AND entry_month < {APRIL}"
MODEL_COLUMNS = """
row_id eligible_sharp f_prob ethnicity_predicted prev_role_k50 prev_seniority
prev_wage prev_pagerank_z prev_parent_headcount curr_parent_headcount curr_pagerank_z
prev_naics2 naics2 prev_metro_area entry_year country job_category log_wage_growth
time_to_hire_days promotion_at_entry cross_metro_move entry_month treat_month
""".split()
PREVIOUS_KEYS = ["user_id", "prev_startdate", "prev_enddate", "prev_position_id"]


def rows(con, sql):
    cursor = con.execute(sql)
    names = [col[0] for col in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def columns(con, rel):
    return {r["column_name"] for r in rows(con, f"DESCRIBE {rel}")}


def december_match_cache(con, cache):
    if not cache or not Path(cache).is_file():
        return "unavailable: validated Step 2 posting_nearest cache missing"
    con.execute(f"ATTACH {sqlpath(cache)} AS step2 (READ_ONLY)")
    source = "step2.main.posting_nearest"
    required = {"user_id", "startdate", "enddate", "position_id", "ym", "remote_share", "total_posts", "country"}
    if not rows(con, """SELECT table_name FROM information_schema.tables
        WHERE table_catalog='step2' AND table_schema='main' AND table_name='posting_nearest'"""):
        return "unavailable: validated cache lacks posting_nearest"
    if not required <= columns(con, source):
        return "unavailable: posting_nearest lacks exact key, month or classification fields"
    con.execute(f"""
        CREATE TEMP TABLE december_previous AS
        SELECT user_id, startdate, enddate, position_id, ym, remote_share, total_posts, country
        FROM {source}
        WHERE ym = {DECEMBER}
    """)
    return "verified source: accepted Step 2 selected posting month by four-field predecessor key"


def exposure_counts(con, prior_available):
    # Step 2 counts a previous episode with a four-field key, with NULL-safe
    # enddate/position_id. Keep the original treatment and all eligible controls.
    prior_cols = """
        p.ym IS NOT NULL AS december_previous,
        p.ym IS NOT NULL AND p.country='United States' AS december_previous_us,
        p.ym IS NOT NULL AND (
            m.prev_country IS DISTINCT FROM p.country OR
            m.prev_remote_share_single IS DISTINCT FROM p.remote_share OR
            m.prev_eligible_sharp IS DISTINCT FROM
                CASE WHEN p.total_posts >= 1 AND p.remote_share >= .5 THEN 1 ELSE 0 END
        ) AS prior_flag_mismatch
    """ if prior_available else "NULL::BOOLEAN AS december_previous, NULL::BOOLEAN AS december_previous_us, NULL::BOOLEAN AS prior_flag_mismatch"
    prior_join = """
        LEFT JOIN december_previous p
        ON m.user_id=p.user_id AND m.prev_startdate=p.startdate
        AND m.prev_enddate IS NOT DISTINCT FROM p.enddate
        AND m.prev_position_id IS NOT DISTINCT FROM p.position_id
    """ if prior_available else ""
    con.execute(f"""
        CREATE TEMP TABLE exposure AS
        SELECT m.row_id, m.eligible_sharp, m.entry_month, m.treat_month,
               ({WINDOW}) AS excluded_window, m.treat_month={DECEMBER} AS december_current,
               w.row_id IS NOT NULL AS baseline_ipw, {prior_cols}
        FROM baseline m LEFT JOIN baseline_weights w ON m.row_id=w.row_id
        {prior_join}
    """)
    previous_totals = """
        count(*) FILTER(WHERE december_previous) AS december_previous_n,
        count(*) FILTER(WHERE december_previous AND NOT excluded_window) AS retained_december_previous_n,
        count(*) FILTER(WHERE december_previous_us) AS december_previous_us_n,
        count(*) FILTER(WHERE december_previous_us AND NOT excluded_window) AS retained_december_previous_us_n,
        count(*) FILTER(WHERE december_current AND december_previous) AS december_both_n,
        count(*) FILTER(WHERE prior_flag_mismatch) AS prior_flag_mismatches
    """ if prior_available else """
        NULL::BIGINT AS december_previous_n, NULL::BIGINT AS retained_december_previous_n,
        NULL::BIGINT AS december_previous_us_n, NULL::BIGINT AS retained_december_previous_us_n,
        NULL::BIGINT AS december_both_n, NULL::BIGINT AS prior_flag_mismatches
    """
    return rows(con, f"""
        WITH populations AS (
            SELECT 'matched' AS population, * FROM exposure
            UNION ALL SELECT 'baseline_ipw' AS population, * FROM exposure WHERE baseline_ipw
        )
        SELECT population, eligible_sharp, count(*) AS baseline_n,
               count(*) FILTER(WHERE excluded_window) AS excluded_n,
               count(*) FILTER(WHERE NOT excluded_window) AS retained_n,
               count(*) FILTER(WHERE december_current) AS december_current_n,
               count(*) FILTER(WHERE december_current AND NOT excluded_window) AS retained_december_current_n,
               {previous_totals}
        FROM populations GROUP BY population, GROUPING SETS ((eligible_sharp), ())
        ORDER BY population, eligible_sharp NULLS LAST
    """)


def prepare(config):
    guards(config)
    out = Path(config["results_base"])
    target = Path(config["main"])
    if target.exists():
        raise FileExistsError(target)
    out.mkdir(parents=True, exist_ok=True)
    with duckdb.connect() as con:
        con.execute("SET threads=6; SET memory_limit='40GB'; SET max_temp_directory_size='150GB'")
        con.execute(f"SET temp_directory={sqlpath(Path(config['temp']) / 'spill')}")
        con.read_parquet(config["baseline_main"]).create_view("baseline")
        con.read_parquet(config["baseline_weights"]).create_view("baseline_weights")
        metadata = rows(con, """
            SELECT count(*) n, count(DISTINCT row_id) ids,
              count(*) FILTER(WHERE eligible_sharp IS NULL OR eligible_sharp NOT IN (0,1)
                OR country IS DISTINCT FROM 'United States' OR entry_month IS NULL
                OR year(entry_month) IS DISTINCT FROM entry_year OR entry_year NOT BETWEEN 2020 AND 2024
                OR treat_month IS NULL OR date_diff('month',treat_month,entry_month) NOT BETWEEN 0 AND 3) invalid
            FROM baseline
        """)[0]
        if metadata != {"n": 40658309, "ids": 40658309, "invalid": 0}:
            raise ValueError(f"Unexpected accepted Step 2 population or match window: {metadata}")
        prior_required = {*PREVIOUS_KEYS, "prev_country", "prev_eligible_sharp", "prev_remote_share_single"}
        stage(config, "trace December matches from Step 2 read-only cache")
        if prior_required <= columns(con, "baseline"):
            prior_status = december_match_cache(con, config.get("posting_nearest_cache"))
        else:
            prior_status = "unavailable: formal main lacks the exact predecessor key or classification"
        prior_available = prior_status.startswith("verified source:")
        if prior_available:
            duplicates = rows(con, """
                SELECT count(*) n FROM (
                    SELECT user_id,startdate,enddate,position_id FROM december_previous
                    GROUP BY ALL HAVING count(*) > 1
                )
            """)[0]["n"]
            if duplicates:
                raise ValueError(f"December selected posting keys not unique: {duplicates}")
        summary = exposure_counts(con, prior_available)
        expected = {"matched": (40658309, 1251940, 39406369),
                    "baseline_ipw": (32248653, 1043785, 31204868)}
        for item in summary:
            group = {None: 0, 1: 1, 0: 2}[item["eligible_sharp"]]
            if (item["baseline_n"] != expected[item["population"]][group]
                    or item["retained_n"] + item["excluded_n"] != item["baseline_n"]
                    or item["retained_december_current_n"] != 0
                    or item["prior_flag_mismatches"] not in (None, 0)):
                raise ValueError(f"Exposure join, cohort or flags failed reconciliation: {item}")
            item["excluded_fraction"] = item["excluded_n"] / item["baseline_n"]
            item["retained_fraction"] = item["retained_n"] / item["baseline_n"]
            item["december_current_fraction"] = item["december_current_n"] / item["baseline_n"]
            item["december_previous_fraction"] = (
                item["december_previous_n"] / item["baseline_n"] if prior_available else None
            )
            item["retained_december_previous_fraction"] = (
                item["retained_december_previous_n"] / item["retained_n"] if prior_available else None
            )
            if item["eligible_sharp"] is None:
                item["eligible_sharp"] = "all"
        write(out / "exposure_diagnostics.csv", summary)
        by_month = rows(con, """
            WITH populations AS (
                SELECT 'matched' AS population, * FROM exposure WHERE excluded_window
                UNION ALL SELECT 'baseline_ipw' AS population, * FROM exposure
                    WHERE excluded_window AND baseline_ipw
            )
            SELECT population, cast(entry_month AS VARCHAR) entry_month, eligible_sharp, count(*) n,
                   count(*) FILTER(WHERE december_current) december_current_n,
                   CASE WHEN count(december_previous)>0 THEN
                       count(*) FILTER(WHERE december_previous) END december_previous_n
            FROM populations GROUP BY ALL ORDER BY population,entry_month,eligible_sharp
        """)
        write(out / "exposure_by_entry_month.csv", by_month)
        stage(config, "export only original data columns for remaining entries")
        projection = ",".join(MODEL_COLUMNS)
        con.execute(f"""
            CREATE VIEW expected_input AS SELECT {projection} FROM baseline WHERE NOT ({WINDOW})
        """)
        partial = target.with_suffix(".partial.parquet")
        if partial.exists():
            raise FileExistsError(partial)
        con.execute(f"COPY expected_input TO {sqlpath(partial)} (FORMAT PARQUET, COMPRESSION ZSTD)")
        con.read_parquet(str(partial)).create_view("prepared")
        diffs = " OR ".join(f"b.{name} IS DISTINCT FROM p.{name}"
                           for name in MODEL_COLUMNS if name != "row_id")
        bad = rows(con, f"""
            SELECT count(*) n, count(DISTINCT p.row_id) unique_output_keys,
                   count(*) FILTER(WHERE b.row_id IS NULL OR p.row_id IS NULL OR {diffs}) mismatches
            FROM expected_input b FULL JOIN prepared p USING(row_id)
        """)[0]
        target_n = next(x["retained_n"] for x in summary
                        if x["population"] == "matched" and x["eligible_sharp"] == "all")
        if bad != {"n": target_n, "unique_output_keys": target_n, "mismatches": 0}:
            raise ValueError(f"Export mismatch: {bad}")
        partial.replace(target)
    guards(config)
    save(out / "prepare_validation.json", {
        "status": "PASS", "input_checks": bad, "previous_month": prior_status,
        "previous_flag_used_in_current_step3_or_step4_formulas": False,
        "previous_portion": "Only diagnostic: where the already-selected predecessor posting month was December 2020.",
        "definition": "Exclude destination entry months 2020-12 through 2021-03 inclusive.",
        "current_matching": "Unchanged. No posting cell removed or rematched.",
    })


def fixture():
    with duckdb.connect() as con:
        con.execute("""
            CREATE TABLE baseline AS SELECT * FROM (VALUES
              (1, 0, DATE '2020-11-01', DATE '2020-11-01', 1, NULL::DATE, NULL::DATE, NULL::INT, NULL::VARCHAR, NULL::DOUBLE, NULL::INT),
              (2, 1, DATE '2020-12-01', DATE '2020-12-01', 1, DATE '2020-11-01', NULL, 8, 'United States', NULL, 0),
              (3, 0, DATE '2021-03-01', DATE '2020-12-01', 1, DATE '2020-12-12', DATE '2021-02-12', 8, 'United States', NULL, 0),
              (4, 1, DATE '2021-04-01', DATE '2021-04-01', 1, DATE '2020-12-12', NULL, 8, 'United States', .7, 1),
              (5, 0, DATE '2021-04-01', DATE '2021-02-01', 1, DATE '2020-12-13', NULL, NULL, 'United States', .1, 0),
              (6, 0, DATE '2021-05-01', DATE '2021-03-01', 1, DATE '2020-12-15', NULL, 8, 'Canada', .2, 0)
            ) t(row_id,eligible_sharp,entry_month,treat_month,user_id,prev_startdate,prev_enddate,
               prev_position_id,prev_country,prev_remote_share_single,prev_eligible_sharp);
            CREATE TABLE baseline_weights AS SELECT row_id FROM baseline WHERE row_id IN (1,2,3,4,6);
            CREATE TEMP TABLE december_previous AS SELECT * FROM (VALUES
              (1,DATE '2020-12-12',NULL::DATE,8,DATE '2020-12-01',.7,10,'United States'),
              (1,DATE '2020-12-13',NULL::DATE,NULL::INT,DATE '2020-12-01',.1,20,'United States'),
              (1,DATE '2020-12-15',NULL::DATE,8,DATE '2020-12-01',.2,4,'Canada')
            ) t(user_id,startdate,enddate,position_id,ym,remote_share,total_posts,country);
        """)
        result = {(x["population"], x["eligible_sharp"]): x for x in exposure_counts(con, True)}
        a = result["matched", None]
        assert (a["baseline_n"], a["excluded_n"], a["retained_n"], a["december_current_n"],
                a["december_previous_n"], a["retained_december_previous_n"], a["prior_flag_mismatches"]) == (6, 2, 4, 2, 3, 3, 0), a
        assert result["baseline_ipw", None]["retained_december_previous_n"] == 2
        assert a["retained_december_previous_us_n"] == 2
        assert a["retained_december_current_n"] == 0
        con.execute("DROP TABLE exposure")
        result = exposure_counts(con, False)
        assert all(row["december_previous_n"] is None for row in result)
    print("PASS date boundaries, actual versus theoretical exposure, four-field NULL-safe predecessor, IPW membership, unavailable status")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, nargs="?")
    parser.add_argument("--fixture", action="store_true")
    args = parser.parse_args()
    if args.fixture:
        fixture()
    elif args.config:
        prepare(load(args.config))
    else:
        fixture()
