"""验证楼宇遮挡轨迹的跳点识别与短缺口修复。"""

import unittest

import numpy as np
from numpy.testing import assert_allclose, assert_array_equal

from gnss_track.preprocess import preprocess
from gnss_track.track import Track


class CityPreprocessTests(unittest.TestCase):
    def test_reject_isolated_jump_and_repair_at_its_epoch(self):
        """双侧观测识别孤立跳点，插值坐标保留缺测标记。"""
        t = np.arange(9.0) / 2
        truth = np.column_stack((6 * t, 2 * t, 30 + t))
        observed = truth.copy()
        observed[4] += [30, -45, 12]

        cleaned = preprocess(Track(t, observed), 18.0, 2.0, 5.0, 2.0)

        assert_array_equal(np.flatnonzero(cleaned.rejected), [4])
        assert_array_equal(np.flatnonzero(~cleaned.trusted), [4])
        self.assertTrue(cleaned.track.valid.all())
        assert_allclose(cleaned.track.xyz, truth)
        assert_allclose(observed[4], truth[4] + [30, -45, 12])

    def test_interpolation_is_inclusive_at_two_seconds(self):
        """按实际时间比例填充 2 秒内间隙，保留长缺口和首尾缺测。"""
        t = np.array([0, 1, 1.25, 2.5, 3, 4, 5.25, 5.5])
        truth = np.column_stack((8 * t, -4 * t, 30 + 2 * t))
        present = np.array([False, True, False, False, True, False, True, False])
        observed = np.where(present[:, None], truth, np.nan)

        cleaned = preprocess(Track(t, observed), 18.0, 2.0, 5.0, 2.0)

        assert_array_equal(cleaned.track.t, t)
        assert_array_equal(cleaned.trusted, present)
        self.assertFalse(cleaned.rejected.any())
        assert_array_equal(np.flatnonzero(cleaned.track.valid & ~present), [2, 3])
        assert_allclose(cleaned.track.xyz[2:4], truth[2:4])
        self.assertTrue(np.isnan(cleaned.track.xyz[[0, 5, 7]]).all())

    def test_supported_acceleration_preserves_legitimate_maneuver(self):
        """爬升机动处的恒定加速度在模型容许范围内。"""
        t = np.arange(7.0)
        track = Track(t, np.column_stack((4 * t, 2 * t, 30 + 2 * t**2)))

        cleaned = preprocess(track, 0.25, 2.0, 4.0, 2.0)

        self.assertTrue(cleaned.trusted.all())
        self.assertFalse(cleaned.rejected.any())
        assert_array_equal(cleaned.track.xyz, track.xyz)

    def test_full_signal_loss_remains_missing(self):
        """全程遮挡时预处理保持空轨迹。"""
        t = np.arange(3.0)
        cleaned = preprocess(Track(t, np.full((3, 3), np.nan)), 18.0, 2.0, 5.0, 2.0)

        self.assertFalse(cleaned.trusted.any())
        self.assertFalse(cleaned.rejected.any())
        self.assertTrue(np.isnan(cleaned.track.xyz).all())
