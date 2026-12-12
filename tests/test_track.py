"""验证低空物流航迹的文件解析、局部坐标转换与楼宇断档补点。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from numpy.testing import assert_allclose, assert_array_equal

from gnss_track.track import (
    ENU_COLUMNS,
    WGS84_COLUMNS,
    Track,
    insert_missing_epochs,
    read_track,
    to_enu,
    write_track,
)


class CityTrackTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)

    def test_read_enu_sorts_samples_and_keeps_missing_epochs(self):
        """按时间排序，保留缺测行并忽略接收机质量扩展字段。"""
        path = self.folder / "city_enu.csv"
        path.write_text(
            "time_s,east_m,north_m,up_m,fix_quality\n"
            "3,10,-2,40,4\n"
            "1,0,0,30,1\n"
            "2,3, NA ,32,0\n"
            "4,,2,44,0\n"
            "5,12,3,nAn,0\n"
            "6,12,null,44,0\n",
            encoding="utf-8-sig",
        )

        track = read_track(path, ENU_COLUMNS)

        assert_array_equal(track.t, [1, 2, 3, 4, 5, 6])
        assert_array_equal(track.valid, [True, False, True, False, False, False])
        assert_array_equal(track.xyz[track.valid], [[0, 0, 30], [10, -2, 40]])
        self.assertTrue(np.isnan(track.xyz[~track.valid]).all())

    def test_enu_csv_roundtrip_preserves_fractional_timestamps(self):
        """写入并读取亚秒时间坐标和遮挡缺测值。"""
        track = Track(
            np.array([1_750_000_000.0, 1_750_000_000.0002, 1_750_000_000.0005]),
            np.array([[0.1, -2.5, 35.1], [np.nan] * 3, [1.5, 1.0, 35.6]]),
        )
        path = self.folder / "roundtrip.csv"

        write_track(path, track)
        restored = read_track(path, ENU_COLUMNS)

        assert_array_equal(restored.t, track.t)
        assert_array_equal(restored.xyz, track.xyz)

    def test_invalid_csv_is_rejected_with_context(self):
        """拒绝重复历元、无效数值、列缺失及截断的数据行。"""
        header = "time_s,east_m,north_m,up_m\n"
        cases = (
            ("重复时间", header + "1,0,0,0\n1,1,1,1\n", "timestamps.*unique"),
            ("无效时间", header + "NaN,0,0,0\n", "invalid numeric"),
            ("无效坐标", header + "1,0,inf,0\n", "invalid numeric"),
            ("残缺记录", header + "1,0,0\n", "incomplete CSV row"),
            ("重复列名", "time_s,east_m,north_m,up_m,time_s\n", "expected one of each"),
            ("缺坐标列", "time_s,east_m,north_m\n", "expected one of each"),
        )
        path = self.folder / "invalid.csv"
        for name, document, error in cases:
            with self.subTest(场景=name):
                path.write_text(document, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, error):
                    read_track(path, ENU_COLUMNS)

    def test_read_wgs84_and_convert_to_fixed_enu_axes(self):
        """以赤道原点校验东、北、天轴的方向、距离和缺失值传播。"""
        path = self.folder / "city_wgs84.csv"
        path.write_text(
            "time_s,lat_deg,lon_deg,alt_m,hdop\n"
            "0,0,90,100,1\n"
            "1,0,90.001,100,1\n"
            "2,0.001,90,100,1\n"
            "3,0,90,130,1\n"
            "4,,,,\n",
            encoding="utf-8",
        )
        track = read_track(path, WGS84_COLUMNS)
        assert_array_equal(track.xyz[:4], [
            [0, 90, 100], [0, 90.001, 100], [0.001, 90, 100], [0, 90, 130],
        ])

        local = to_enu(track, np.array([0.0, 90.0, 100.0]))

        assert_array_equal(local.t, [0, 1, 2, 3, 4])
        assert_array_equal(local.valid, [True, True, True, True, False])
        assert_allclose(local.xyz[:4], [
            [0, 0, 0],
            [111.321, 0, -0.001],
            [0, 110.576, -0.001],
            [0, 0, 30],
        ], rtol=0, atol=0.002)
        self.assertTrue(np.isnan(local.xyz[4]).all())

    def test_out_of_range_wgs84_coordinates_are_rejected(self):
        """经纬度越界时明确报告转换失败。"""
        for latitude, longitude in ((90.01, 120), (30, -180.01)):
            with self.subTest(latitude=latitude, longitude=longitude):
                track = Track(np.array([0.0]), np.array([[latitude, longitude, 100.0]]))
                with self.assertRaisesRegex(ValueError, "latitude/longitude"):
                    to_enu(track, np.array([30.0, 120.0, 100.0]))

    def test_insert_missing_epochs_preserves_irregular_observations(self):
        """仅对超过 1.5 倍采样间隔的断档补历元，并保留原观测。"""
        track = Track(np.array([0.0, 1.5, 5.25, 6.75]), np.arange(12.0).reshape(4, 3))

        restored = insert_missing_epochs(track, step_s=1.0)

        assert_array_equal(restored.t, [0, 1.5, 2.5, 3.5, 4.5, 5.25, 6.75])
        assert_array_equal(restored.valid, [True, True, False, False, False, True, True])
        assert_array_equal(restored.t[restored.valid], track.t)
        assert_array_equal(restored.xyz[restored.valid], track.xyz)
        self.assertTrue(np.isnan(restored.xyz[~restored.valid]).all())
