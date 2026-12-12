"""验证城市低空航线预设与单系统、多模融合对照。"""

import csv
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from numpy.testing import assert_allclose, assert_array_equal

from gnss_track.evaluate import compare_modes
from gnss_track.simulate import simulate, simulate_modes
from gnss_track.track import Track, write_track


class CityModeTests(unittest.TestCase):
    def test_circle_and_figure_eight_geometry(self):
        """检查圆周闭合、“8”字交点以及默认的爬升、下降和遮挡。"""
        circle, _, _ = simulate(42, "circle")
        loop, observed, labels = simulate(42, "figure-eight")

        shifted = circle.xyz[:, :2] - [0, 130]
        assert_allclose(np.linalg.norm(shifted, axis=1), 130, rtol=0, atol=1e-9)
        assert_allclose(circle.xyz[-1, :2], circle.xyz[0, :2], rtol=0, atol=1e-9)
        self.assertGreater(np.linalg.norm(shifted[0] - shifted[240]), 259)
        assert_allclose(loop.xyz[[0, 240, 480], :2], 0, rtol=0, atol=1e-9)
        self.assertGreater(loop.xyz[120, 0], 100)
        self.assertLess(loop.xyz[360, 0], -100)
        self.assertGreater(loop.xyz[:, 2].max(), loop.xyz[0, 2])
        self.assertLess(loop.xyz[-1, 2], loop.xyz[:, 2].max())
        assert_array_equal(loop.t, np.arange(481) * 0.25)
        assert_array_equal(~observed.valid, labels == "missing")
        self.assertEqual(int((labels == "missing").sum()), 82)

    def test_simulated_modes_use_shared_reference_noise_and_outliers(self):
        """固定随机种子时，可用观测和配对噪声可以复现。"""
        reference, modes = simulate_modes(42, "circle")
        _, repeated = simulate_modes(42, "circle")
        _, single, labels = simulate(42, "circle")

        for mode in ("single", "multi"):
            assert_array_equal(modes[mode].t, reference.t)
            assert_array_equal(modes[mode].xyz, repeated[mode].xyz)
        assert_array_equal(modes["single"].xyz, single.xyz)
        self.assertEqual(int((~modes["multi"].valid).sum()), 38)
        normal = labels == "normal"
        assert_allclose(
            modes["multi"].xyz[normal] - reference.xyz[normal],
            (single.xyz[normal] - reference.xyz[normal]) * [1.3 / 2.2, 1.3 / 2.2, 2.0 / 3.5],
            rtol=0, atol=1e-12,
        )

    def test_modes_share_common_and_outage_epochs(self):
        """同口径分母在两模式一致，遮挡采用任一模式缺测的并集。"""
        t = np.arange(5.0)
        missing = [np.nan] * 3
        reference = Track(t, np.array([[0, 0, 0]] * 4 + [missing]))
        single = Track(t, np.array([[3, 4, 0], missing, [0, 0, 1], missing, [0, 0, 0]]))
        multi = Track(t, np.array([[0, 0, 2], [0, 6, 0], missing, missing, [0, 0, 0]]))
        single_rts = Track(t, np.array([[0, 0, 1]] * 5))
        multi_rts = Track(t, np.array([[0, 0, 2]] * 5))
        rows = {(mode, scope, stage): metrics for mode, scope, stage, *metrics in compare_modes(
            reference, {"single": {"raw": single, "rts": single_rts},
                        "multi": {"raw": multi, "rts": multi_rts}}, threshold_m=5,
        )}

        assert_allclose(rows["single", "common", "raw"], [1, 4, 25, 5, 5, 5, 5, 100])
        assert_allclose(rows["multi", "common", "raw"], [1, 4, 25, 2, 2, 0, 0, 100])
        assert_allclose(rows["multi", "available", "raw"], [2, 4, 50, np.sqrt(20), 6, 3, 5.7, 50])
        assert_allclose(rows["single", "outage", "rts"], [3, 3, 100, 1, 1, 0, 0, 100])
        assert_allclose(rows["multi", "outage", "raw"], [1, 3, 100 / 3, 6, 6, 6, 6, 0])

    def test_compare_modes_rejects_unpaired_epochs(self):
        """长度一致的错位数据也必须先统一时间轴。"""
        reference = Track(np.array([0.0, 1.0]), np.zeros((2, 3)))
        shifted = Track(np.array([0.0, 1.5]), np.zeros((2, 3)))
        with self.assertRaisesRegex(ValueError, "时间轴"):
            compare_modes(reference, {"single": {"raw": reference}, "multi": {"raw": shifted}}, 5)


class CityModeCliTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)

    def _run(self, *args):
        result = subprocess.run(
            [sys.executable, "-m", "gnss_track", *map(str, args)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True,
            encoding="utf-8", errors="replace",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def _reports(self, output):
        with (output / "metrics.csv").open(encoding="utf-8-sig", newline="") as file:
            rows = list(csv.DictReader(file))
        self.assertEqual(len(rows), 24)
        self.assertIn("CEP95", (output / "metrics.md").read_text(encoding="utf-8"))
        with (output / "comparison.png").open("rb") as file:
            self.assertEqual(file.read(8), b"\x89PNG\r\n\x1a\n")
        return {(row["mode"], row["comparison"], row["stage"]): row for row in rows}

    def test_simulated_comparison_exports_metrics_and_figure(self):
        """模拟对照输出双模式、三口径、四阶段的 24 行指标和图。"""
        output = self.folder / "city"
        self._run("compare-modes", "--route", "figure-eight", "--seed", 42, "--out", output)
        rows = self._reports(output)

        for mode in ("single", "multi"):
            self.assertEqual(rows[mode, "common", "rts"]["samples"], "399")
            self.assertEqual(rows[mode, "outage", "rts"]["reference_epochs"], "82")
            self.assertTrue((output / f"{mode}_trajectories.csv").is_file())
        self.assertEqual(rows["single", "outage", "raw"]["rmse_3d_m"], "")
        self.assertEqual(rows["multi", "outage", "raw"]["samples"], "44")
        summary = json.loads((output / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["source"], "simulation")
        self.assertEqual(summary["observations"]["multi"]["raw_missing"], 38)

    def test_input_csv_comparison_preserves_a_fully_blocked_mode(self):
        """全程遮挡的模式保留零覆盖率，另一个模式仍可完成评估。"""
        t = np.arange(5.0)
        reference = Track(t, np.column_stack((2 * t, t, 30 + t)))
        paths = {name: self.folder / f"{name}.csv" for name in ("single", "multi", "reference")}
        write_track(paths["reference"], reference)
        write_track(paths["single"], Track(t, np.full((5, 3), np.nan)))
        write_track(paths["multi"], reference)
        output = self.folder / "results"

        self._run("compare-modes", "--single", paths["single"], "--multi", paths["multi"],
                  "--reference", paths["reference"], "--out", output)
        rows = self._reports(output)

        self.assertEqual(rows["single", "outage", "rts"]["coverage_pct"], "0.0")
        self.assertEqual(rows["multi", "outage", "rts"]["coverage_pct"], "100.0")
        self.assertEqual(rows["multi", "common", "rts"]["samples"], "0")
