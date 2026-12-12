"""锁定城市低空物流航迹仿真种子 42 的公开命令输出。"""

import csv
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


# 来自 a02c43c 的种子 42 基准，固定保留六位小数。
EXPECTED_METRICS = """comparison,stage,samples,reference_epochs,coverage_pct,rmse_3d_m,max_3d_m,cep50_m,cep95_m,overlap_pct
common,raw,399,481,82.952183,11.078192,67.451555,2.571932,6.636919,87.468672
common,preprocessed,399,481,82.952183,4.595480,11.204304,2.484835,5.561655,90.726817
common,kalman,399,481,82.952183,2.184272,8.924484,1.372301,2.849404,100.000000
common,rts,399,481,82.952183,0.987761,2.295233,0.601218,1.128570,100.000000
available,raw,399,481,82.952183,11.078192,67.451555,2.571932,6.636919,87.468672
available,preprocessed,405,481,84.199584,4.586419,11.204304,2.501774,5.544387,90.864198
available,kalman,481,481,100.000000,2.915484,8.924484,1.538119,4.388704,95.841996
available,rts,481,481,100.000000,1.353090,3.114227,0.668507,1.926008,100.000000
outage,raw,0,82,0.000000,,,,,
outage,preprocessed,6,82,7.317073,3.937363,4.829878,3.651574,4.381732,100.000000
outage,kalman,82,82,100.000000,5.161862,7.471787,2.861082,6.781617,75.609756
outage,rts,82,82,100.000000,2.447862,3.114227,1.696115,2.638536,100.000000
"""


class CitySeed42RegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.result_dir = Path(scratch.name) / "seed42"
        completed = subprocess.run(
            [sys.executable, "-m", "gnss_track", "simulate", "--seed", "42",
             "--out", str(cls.result_dir)],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, encoding="utf-8", errors="replace",
        )
        if completed.returncode:
            raise RuntimeError(f"种子 42 仿真失败（退出码 {completed.returncode}）\n"
                               f"{completed.stdout}\n{completed.stderr}")

    def test_seed42_metrics_for_all_stages_and_scopes(self):
        """锁定三种口径与四个阶段的计数、覆盖率和全部误差指标。"""
        expected_reader = csv.DictReader(EXPECTED_METRICS.splitlines())
        expected = list(expected_reader)
        with (self.result_dir / "metrics.csv").open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            actual = list(reader)
            self.assertEqual(reader.fieldnames, expected_reader.fieldnames)

        def index(row):
            return row["comparison"], row["stage"]

        by_stage = {index(row): row for row in actual}
        self.assertEqual(len(actual), len(expected))
        self.assertEqual(by_stage.keys(), {index(row) for row in expected})
        for baseline in expected:
            key = index(baseline)
            row = by_stage[key]
            for field, value in baseline.items():
                with self.subTest(scope=key[0], stage=key[1], metric=field):
                    if field in ("comparison", "stage", "samples", "reference_epochs") or not value:
                        self.assertEqual(row[field], value)
                    else:
                        # 容纳浮点末位差异，仍能检出远小于报告显示精度的变化。
                        self.assertAlmostEqual(float(row[field]), float(value), delta=1e-6)

    def test_seed42_missing_outliers_and_interpolation_counts(self):
        """锁定总历元、丢星、跳点和修复计数。"""
        metadata = json.loads((self.result_dir / "run.json").read_text(encoding="utf-8"))
        expected = {"seed": 42, "epochs": 481, "missing": 82,
                    "outliers_rejected": 14, "interpolated": 20}
        self.assertEqual({key: metadata[key] for key in expected}, expected)
