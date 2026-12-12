"""验证质量列读取、楼宇遮挡过滤和参数对比命令。"""

import csv
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from numpy.testing import assert_allclose, assert_array_equal

from gnss_track.calibration import read_profiles
from gnss_track.preprocess import preprocess
from gnss_track.quality import QualityGate
from gnss_track.track import ENU_COLUMNS, Track, read_track_with_quality


class CityQualityTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)

    def test_quality_columns_follow_sorted_coordinates(self):
        """排序后质量值仍对应原历元，异常数值按未知处理。"""
        source = self.folder / "quality.csv"
        source.write_text(
            "time_s,east_m,north_m,up_m,fix_quality,satellites_used,hdop,vdop,snr_mean_dbhz\n"
            "2,2,0,30,4,8,Infinity,2,32\n"
            "0,0,0,30,1,10,1.2,-1,38\n"
            "1,,,,1.5,4.5,bad,,\n", encoding="utf-8",
        )

        track, quality = read_track_with_quality(source, ENU_COLUMNS)

        assert_array_equal(track.t, [0, 1, 2])
        assert_array_equal(track.valid, [True, False, True])
        assert_allclose(quality["fix_quality"], [1, np.nan, 4], equal_nan=True)
        assert_allclose(quality["satellites_used"], [10, np.nan, 8], equal_nan=True)
        assert_allclose(quality["hdop"], [1.2, np.nan, np.nan], equal_nan=True)
        assert_allclose(quality["vdop"], [np.nan, np.nan, 2], equal_nan=True)
        assert_allclose(quality["snr_mean_dbhz"], [38, np.nan, 32], equal_nan=True)

    def test_each_enabled_threshold_respects_equality_and_missing_policy(self):
        """定位代码按枚举，数值门限含边界，未知质量由策略决定。"""
        observed = np.array([True] * 7 + [False])
        quality = {
            "fix_quality": np.array([4, 6, 4, 4, 4, 4, 4, 0], dtype=float),
            "satellites_used": np.array([6, 6, 5, 6, 6, 6, 6, 0], dtype=float),
            "hdop": np.array([2, 1, 1, 2.1, 1, 1, np.nan, 99], dtype=float),
            "vdop": np.array([3, 3, 3, 3, 3.1, 3, 3, 99], dtype=float),
            "snr_mean_dbhz": np.array([25, 25, 25, 25, 25, 24, 25, 0], dtype=float),
        }
        thresholds = dict(allowed_fix_quality=[1, 4], min_satellites_used=6,
                          max_hdop=2, max_vdop=3, min_snr_dbhz=25)

        kept, unknown = QualityGate(**thresholds).assess(observed, quality)
        strict, strict_unknown = QualityGate(**thresholds, missing_quality="reject").assess(
            observed, quality,
        )
        assert_array_equal(np.flatnonzero(kept), [1, 2, 3, 4, 5])
        assert_array_equal(np.flatnonzero(strict), [1, 2, 3, 4, 5, 6])
        assert_array_equal(np.flatnonzero(unknown), [6])
        assert_array_equal(unknown, strict_unknown)

    def test_missing_quality_column_is_reported(self):
        """只有显式启用的门限要求输入中有对应质量列。"""
        observed = np.array([True, False])
        rejected, unknown = QualityGate().assess(observed, {})
        self.assertFalse(rejected.any() or unknown.any())
        with self.assertRaisesRegex(ValueError, "hdop"):
            QualityGate(max_hdop=3).assess(observed, {})

    def test_quality_filter_preserves_jump_detection_and_interpolation(self):
        """受损观测退出邻点集合，短缺口仍可修复并保留独立跳点标记。"""
        t = np.arange(25) * 0.5
        reference = np.column_stack((2 * t, t, 30 + t))
        coordinates = reference.copy()
        poor = np.zeros(len(t), dtype=bool)
        poor[[2, 3, *range(8, 14)]] = True
        coordinates[poor] += [65, -30, 10]
        coordinates[20] += [0, 50, 0]

        raw = Track(t, coordinates)
        result = preprocess(raw, 18, 2, 5, 2, quality_rejected=poor)

        assert_array_equal(np.flatnonzero(result.rejected), [20])
        self.assertFalse(result.trusted[poor].any())
        self.assertTrue(result.trusted[[1, 4, 7, 14]].all())
        assert_allclose(result.track.xyz[[2, 3, 20]], reference[[2, 3, 20]])
        self.assertTrue(np.isnan(result.track.xyz[8:14]).all())
        assert_allclose(raw.xyz[2], reference[2] + [65, -30, 10])

    def test_profiles_reject_reserved_name_and_unsupported_settings(self):
        """配置验证覆盖保留名称、无效门限及不可调字段。"""
        path = self.folder / "profiles.json"
        for profile, reason in (
            ({"name": "baseline"}, "baseline"),
            ({"name": "invalid", "quality": {"allowed_fix_quality": [0]}}, "allowed_fix_quality"),
            ({"name": "wrong", "parameters": {"overlap_m": 4}}, "overlap_m"),
            ({"name": "wrong", "parameters": {"noise_h_m": False}}, "noise_h_m"),
        ):
            with self.subTest(profile=profile):
                path.write_text(json.dumps([profile]), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, reason):
                    read_profiles(path)


class QualityCalibrationCliTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)

    def _run(self, *args):
        result = subprocess.run(
            [sys.executable, "-m", "gnss_track", *map(str, args)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def _rows(self, path):
        with path.open(encoding="utf-8-sig", newline="") as file:
            return list(csv.DictReader(file))

    def test_process_quality_remains_aligned_after_gap_insertion(self):
        """质量剔除与原始缺测有独立标记，补入的时间点保留未知质量。"""
        source = self.folder / "receiver.csv"
        source.write_text(
            "time_s,east_m,north_m,up_m,hdop\n4,8,4,30,1.0\n0,0,0,30,1.0\n"
            "3,30,3,30,5.0\n1,2,1,30,1.0\n5,10,5,30,1.0\n", encoding="utf-8",
        )
        output = self.folder / "process"

        self._run("process", "--observations", source, "--max-hdop", 2.5,
                  "--grid-step-s", 1, "--out", output)

        rows = self._rows(output / "trajectories.csv")
        self.assertEqual([float(row["time_s"]) for row in rows], list(range(6)))
        self.assertEqual(rows[2]["hdop"], "")
        self.assertEqual(rows[2]["observation_status"], "missing")
        self.assertEqual(rows[3]["observation_status"], "quality_rejected")
        self.assertEqual(float(rows[3]["hdop"]), 5)
        self.assertEqual(float(rows[3]["raw_east_m"]), 30)
        self.assertEqual(rows[3]["preprocessed_east_m"], "")
        metadata = json.loads((output / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((metadata["missing"], metadata["quality_rejected"]), (1, 1))

    def test_calibration_compares_same_epochs_and_replays_csv_profiles(self):
        """合成实验固定受影响历元，再用导出的 CSV 和自定义配置复现统计。"""
        synthetic = self.folder / "synthetic"
        self._run("calibrate", "--seed", 42, "--out", synthetic)
        counts = self._rows(synthetic / "summary.csv")
        self.assertEqual([int(row["quality_rejected"]) for row in counts], [0, 20, 36, 36])
        rows = {(row["profile"], row["comparison"], row["stage"]): row
                for row in self._rows(synthetic / "metrics.csv")}
        self.assertEqual(len(rows), 64)
        before = rows["baseline", "quality_affected", "rts"]
        after = rows["hdop-2.5", "quality_affected", "rts"]
        self.assertEqual((before["samples"], after["samples"]), ("36", "36"))
        self.assertLess(float(after["rmse_3d_m"]), float(before["rmse_3d_m"]))
        self.assertEqual(rows["baseline", "outage", "rts"]["reference_epochs"], "82")

        profile_path = self.folder / "profiles.json"
        profile_path.write_text(json.dumps([{"name": "receiver", "quality": {"max_hdop": 2.5},
                                             "parameters": {"acceleration_psd": 1.4}}]),
                                encoding="utf-8")
        recorded = self.folder / "csv"
        self._run("calibrate", "--observations", synthetic / "observations.csv",
                  "--reference", synthetic / "reference.csv", "--profiles", profile_path,
                  "--out", recorded)
        metadata = json.loads((recorded / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["source"], "csv")
        self.assertEqual(metadata["profiles"]["receiver"]["parameters"]["acceleration_psd"], 1.4)
        self.assertEqual(self._rows(recorded / "summary.csv")[1]["quality_rejected"], "36")
