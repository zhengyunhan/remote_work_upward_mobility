"""Exercise the release interfaces on small synthetic inputs in temporary directories."""
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "code/08_figures"))
from render import rows


def config(name):
    return json.loads((ROOT / "config" / (name + ".json")).read_text())


def invoke(stage, cfg, folder, *args, success=True):
    path = folder / (stage + ".json")
    path.write_text(json.dumps(cfg))
    run = subprocess.run(
        [sys.executable, str(ROOT / "run.py"), stage, "--config", str(path), *args],
        cwd=ROOT, capture_output=True, text=True
    )
    if (run.returncode == 0) != success:
        raise AssertionError(run.stdout + run.stderr)
    return run.stderr


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)

    def test_panel_dependencies_and_missing_growth(self):
        a, b = config("access_deciles"), config("gelbach")
        self.assertEqual(a["base_out"], b["out"])
        self.assertEqual(a["main"], b["main"])
        x = np.arange(200)
        df = pd.DataFrame({
            "eligible_sharp": x % 2, "prev_wage": 20.0 + (x // 2),
            "country": "United States", "entry_year": 2021,
            "log_wage_growth": np.where(x < 20, np.nan, x / 1000.0)
        })
        df.to_parquet(self.tmp / "data.parquet", index=False)
        for cfg in (a, b):
            cfg["main"] = str(self.tmp / "data.parquet")
            cfg["root"] = str(ROOT)
            for key in ("out", "base_out", "logs", "temp_dir"):
                if key in cfg:
                    cfg[key] = str(self.tmp / cfg[key])
        error = invoke("access-deciles", a, self.tmp, success=False)
        self.assertIn("Run wage-deciles first", error)
        invoke("wage-deciles", b, self.tmp)
        invoke("access-deciles", a, self.tmp)
        out = Path(a["out"])
        sa = json.loads((out / "figure5A_validation.json").read_text())
        sb = json.loads((Path(b["out"]) / "figure5B_validation.json").read_text())
        self.assertEqual((sa["N"], sa["treated"], sb["N"]), (200, 100, 180))
        self.assertEqual(sa["missing_wage_growth_retained"], 20)
        self.assertNotEqual(sa["cutpoints"], sb["cutpoints"])
        self.assertFalse(sa["original_reproduction_claimed"])
        tab = pd.read_csv(out / "figure5A_access_by_decile.csv")
        np.testing.assert_allclose(tab.access, 0.5)
        self.assertTrue(((tab.ci_low_wilson95 <= tab.access) &
                         (tab.access <= tab.ci_high_wilson95)).all())
        sb["N"] -= 1
        (Path(b["out"]) / "figure5B_validation.json").write_text(json.dumps(sb))
        a["out"] = str(self.tmp / "inconsistent")
        error = invoke("access-deciles", a, self.tmp, success=False)
        self.assertIn("must equal the Panel B count", error)
        self.assertFalse((Path(a["out"]) / "figure5A_validation.json").exists())

    def test_significance_marks(self):
        path = self.tmp / "plot.csv"
        def check(record):
            with path.open("w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=record)
                writer.writeheader()
                writer.writerow(record)
            return rows(path)[0]["plot_stars"]
        for p, expected in [(0.0, "***"), (0.001, "**"), (0.01, "*"),
                            (0.049999, "*"), (0.05, ""), (1.0, "")]:
            self.assertEqual(check({"p_value": p}), expected)
            self.assertEqual(check({"p_value": p, "plot_stars": expected}), expected)
        self.assertEqual(check({"status": "N/A_ceiling", "p_value": "NA"}), "")
        for case in ({"p_value": 0.60, "plot_stars": "***"},
                     {"p_value": 0.001, "plot_stars": ""},
                     {"p_value": 0.2, "p_stars": "*"},
                     {"p_value": "nan"}, {"p_value": 2}, {"p_value": -0.1},
                     {"p_value": ""}, {"status": "N/A_ceiling", "plot_stars": "*"}):
            with self.assertRaises(ValueError):
                check(case)

    def test_within_worker_sequence(self):
        cfg = config("within_worker")
        for key in ("main", "weights", "pair_cache", "pairs_all", "pairs_same", "run_dir",
                    "pair_input", "ipw_input", "temp_dir"):
            cfg[key] = str(self.tmp / cfg[key])
        cfg["expected_ipw_n"] = 3
        df = pd.DataFrame({
            "row_id": [1, 2, 3, 4], "user_id": [1, 1, 1, 2],
            "entry_year": 2022,
            "entry_month": pd.to_datetime(["2022-01-01", "2022-02-01", "2022-03-01", "2022-01-01"]),
            "role_k50": ["X", "Y", "Y", "X"], "eligible_sharp": [0, 1, 0, 1],
            "f_prob": 0.5, "prev_wage": 1.0, "prev_seniority": 2, "job_category": "A",
            "log_wage_growth": [0.1, np.nan, 0.2, 0.3], "promotion_at_entry": 0,
            "cross_metro_move": 0, "curr_parent_headcount": 10, "curr_pagerank_z": 0.2,
            "seniority": 2, "entry_wage": 1.0, "metro_area": "M", "curr_size_bucket": "1-10",
            "prev_size_bucket": "1-10", "ethnicity_predicted": "E", "prev_role_k50": "X",
            "prev_naics2": 21, "prev_metro_area": "M", "prev_pagerank_z": 0.1,
            "prev_parent_headcount": 8, "country": "United States"
        })
        Path(cfg["main"]).parent.mkdir(parents=True)
        df.to_parquet(cfg["main"], index=False)
        pd.DataFrame({"row_id": [1, 2, 3], "w": 1.0}).to_parquet(cfg["weights"], index=False)
        for action in ("pairs_all", "pairs_same", "pair_inputs", "ipw_input"):
            invoke("within-inputs", cfg, self.tmp, "--action", action)
        for key, expected in (("pairs_all", 1), ("pairs_same", 3)):
            result = pd.read_parquet(cfg[key]).set_index("row_id_remote")
            self.assertEqual(result.loc[2, "row_id_onsite"], expected)
            self.assertTrue(pd.isna(result.loc[4, "row_id_onsite"]))
        self.assertEqual(len(pd.read_parquet(cfg["pair_input"])), 4)
        self.assertEqual(len(pd.read_parquet(cfg["ipw_input"])), 3)


if __name__ == "__main__":
    unittest.main()
