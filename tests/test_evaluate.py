"""验证城市低空航迹的时间匹配与三种评估口径。"""

from math import sqrt
import unittest

import numpy as np
from numpy.testing import assert_allclose, assert_array_equal

from gnss_track.evaluate import align_reference, compare
from gnss_track.track import Track


class CityEvaluateTests(unittest.TestCase):
    def test_align_interpolates_only_bounded_valid_reference_spans(self):
        """匹配微小时间偏差，保留跨度过大、参考缺失及越界处的空值。"""
        reference = Track(
            np.array([0.0, 2.0, 5.0, 6.0, 7.0, 8.0]),
            np.array([[0, 0, 30], [8, 4, 34], [20, 10, 40], [np.nan] * 3,
                      [28, 14, 44], [32, 16, 46]]),
        )
        targets = np.array([-1, 0.0000005, 1, 2, 3, 5.5, 6, 6.5, 7.25, 8, 9.0])

        aligned = align_reference(reference, targets, max_span_s=2)

        assert_array_equal(aligned.t, targets)
        assert_array_equal(np.flatnonzero(aligned.valid), [1, 2, 3, 8, 9])
        assert_array_equal(aligned.xyz[aligned.valid],
                           [[0, 0, 30], [4, 2, 32], [8, 4, 34], [29, 14.5, 44.5], [32, 16, 46]])
        self.assertTrue(np.isnan(aligned.xyz[~aligned.valid]).all())

    def test_scope_masks_and_metrics_match_hand_calculation(self):
        """检验样本交集、各自有效样本及原始丢星样本的指标与分母。"""
        t = np.arange(5.0)
        missing = [np.nan] * 3
        reference = Track(t, np.array([[0, 0, 0]] * 4 + [missing]))
        raw = Track(t, np.array([[3, 4, 12], [0, 8, 0], missing, [0, 0, 4], [20, 20, 20]]))
        recovered = Track(t, np.array([[0, 0, 3], [0, 6, 0], [0, 4, 0], missing, [20, 20, 20]]))

        rows = {(scope, stage): metrics for scope, stage, *metrics
                in compare(reference, {"raw": raw, "rts": recovered}, threshold_m=5)}

        # 覆盖率使用有参考值的历元作分母，5 米整计入重合。
        expected = {
            ("common", "raw"): (2, 4, 50, sqrt(233 / 2), 13, 6.5, 7.85, 50),
            ("common", "rts"): (2, 4, 50, sqrt(45 / 2), 6, 3, 5.7, 50),
            ("available", "raw"): (3, 4, 75, sqrt(249 / 3), 13, 5, 7.7, 200 / 3),
            ("available", "rts"): (3, 4, 75, sqrt(61 / 3), 6, 4, 5.8, 200 / 3),
            ("outage", "raw"): (0, 1, 0, np.nan, np.nan, np.nan, np.nan, np.nan),
            ("outage", "rts"): (1, 1, 100, 4, 4, 4, 4, 100),
        }
        self.assertEqual(rows.keys(), expected.keys())
        for key, metrics in expected.items():
            with self.subTest(scope=key[0], stage=key[1]):
                assert_allclose(rows[key], metrics, rtol=0, atol=1e-10, equal_nan=True)

    def test_zero_reference_epochs_has_undefined_coverage(self):
        """没有参考值时，三种口径的覆盖率和误差均为空。"""
        t = np.array([0.0, 1.0])
        reference = Track(t, np.full((2, 3), np.nan))
        observations = Track(t, np.array([[0, 0, 30], [np.nan] * 3]))

        rows = compare(reference, {"raw": observations}, threshold_m=5)

        self.assertEqual(len(rows), 3)
        for scope, _, count, total, *metrics in rows:
            with self.subTest(scope=scope):
                self.assertEqual((count, total), (0, 0))
                self.assertTrue(np.isnan(metrics).all())
