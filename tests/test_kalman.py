"""验证楼宇遮挡下的线性常速度 Kalman 滤波与离线 RTS 平滑。"""

import unittest

import numpy as np
from numpy.testing import assert_allclose, assert_array_equal

from gnss_track.kalman import filter_and_smooth
from gnss_track.track import Track


class CityKalmanTests(unittest.TestCase):
    def test_process_noise_and_axis_specific_measurement_weights(self):
        """手算含过程噪声的测量增益和遮挡后的速度外推。"""
        first = np.array([50, 20, 40])
        displacement = np.array([13, -26, 19])
        track = Track(
            np.array([0.0, 2.0, 2.5]),
            np.array([first, first + displacement, [np.nan] * 3]),
        )

        filtered, smoothed = filter_and_smooth(
            track, np.array([True, True, False]),
            noise_h_m=2.0, noise_v_m=4.0,
            acceleration_psd=3.0, initial_velocity_sigma_mps=3.0,
        )

        # 两秒预测后，位置方差比测量方差大 44，位置与速度的协方差为 24。
        updated_position = first + [12, -24, 15]
        updated_velocity = displacement * np.array([24 / 52, 24 / 52, 24 / 76])
        assert_allclose(filtered.xyz, [first, updated_position,
                                       updated_position + 0.5 * updated_velocity],
                        rtol=0, atol=1e-10)
        assert_allclose(smoothed.xyz[1:], filtered.xyz[1:], rtol=0, atol=1e-10)

    def test_forward_and_rts_match_independent_batch_estimates(self):
        """用加权最小二乘独立核对逐历元后验及遮挡期 RTS 解。"""
        times = np.array([0.0, 1.0, 2.75, 4.0, 5.0, 7.0])
        initial = np.array([50.0, 20.0, 40.0])
        truth = initial + times[:, None] * [2.0, -1.0, 0.5]
        trusted = np.array([True, False, True, False, True, False])
        positions = truth.copy()
        positions[~trusted] = [1000, -900, 400]
        measurement_std = [2.0, 2.0, 4.0]
        velocity_std = 3.0

        # 零过程噪声下，同一轴所有观测约束同一个初始位置与速度。
        def batch_estimate(epoch_time, included):
            design = np.column_stack((np.ones(included.sum()), times[included]))
            design = np.vstack(([0, 1], design))
            expected = []
            for axis, std in enumerate(measurement_std):
                sigmas = np.r_[velocity_std, np.full(included.sum(), std)]
                observations = np.r_[0, positions[included, axis]]
                state = np.linalg.lstsq(design / sigmas[:, None],
                                        observations / sigmas, rcond=None)[0]
                expected.append(state @ [1, epoch_time])
            return expected

        filtered, smoothed = filter_and_smooth(
            Track(times, positions), trusted, noise_h_m=2.0, noise_v_m=4.0,
            acceleration_psd=0.0, initial_velocity_sigma_mps=velocity_std,
        )

        expected_filter = [batch_estimate(t, trusted & (times <= t)) for t in times]
        expected_smoother = [batch_estimate(t, trusted) for t in times]
        assert_array_equal(filtered.t, times)
        assert_array_equal(smoothed.t, times)
        assert_allclose(filtered.xyz, expected_filter, rtol=0, atol=1e-10)
        assert_allclose(smoothed.xyz, expected_smoother, rtol=0, atol=1e-10)
        self.assertLess(np.linalg.norm(smoothed.xyz[~trusted] - truth[~trusted]),
                        np.linalg.norm(filtered.xyz[~trusted] - truth[~trusted]))

    def test_joseph_update_retains_small_measurement_variance(self):
        """定位噪声远小于预测不确定度时，保留方差供下一历元使用。"""
        track = Track(
            np.array([0.0, 1.0, 1.0 + 5e-9]),
            np.array([[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [3.0, -3.0, 6.0]]),
        )

        filtered, smoothed = filter_and_smooth(
            track, track.valid, noise_h_m=1e-8, noise_v_m=1e-8,
            acceleration_psd=12.0, initial_velocity_sigma_mps=1e4,
        )

        # 第二次更新保留约 10⁻¹⁶ 的位置方差，随后预测增加约 10⁻¹⁶。
        # 最后一次测量的增益约为 2/3。若方差归零，增益会偏向 1/2。
        assert_allclose(filtered.xyz[-1], [2, -2, 4], rtol=0, atol=1e-6)
        self.assertTrue(np.isfinite(smoothed.xyz).all())

    def test_missing_prefix_and_single_trusted_fix(self):
        """首个定位之前保留缺测，单次定位之后按零初速度预测。"""
        track = Track(
            np.array([0.0, 0.5, 1.5, 4.0]),
            np.array([[np.nan] * 3, [np.nan] * 3, [5, 9, 25], [np.nan] * 3]),
        )

        filtered, smoothed = filter_and_smooth(
            track, track.valid, noise_h_m=2.0, noise_v_m=4.0,
            acceleration_psd=1.0, initial_velocity_sigma_mps=3.0,
        )

        for result in (filtered, smoothed):
            assert_array_equal(result.valid, [False, False, True, True])
            assert_array_equal(result.xyz[2:], [[5, 9, 25], [5, 9, 25]])

    def test_no_trusted_fixes_is_rejected(self):
        """无可用定位时，滤波器明示初始化失败。"""
        track = Track(np.array([0.0, 1.0]), np.full((2, 3), np.nan))

        with self.assertRaisesRegex(ValueError, "No usable position fix"):
            filter_and_smooth(track, track.valid, 2.0, 4.0, 1.0, 3.0)
