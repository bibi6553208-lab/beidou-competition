"""验证城市楼宇遮挡日志的 NMEA 转换与轨迹重建链路。"""

from calendar import timegm
import csv
from datetime import date, datetime, timezone
from math import cos, radians, sqrt
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from gnss_track.nmea import NMEA_COLUMNS, read_nmea
from gnss_track.simulate import simulate
from gnss_track.track import WGS84_COLUMNS, read_track, write_csv


def _sentence(body: str, corrupt: bool = False) -> str:
    checksum = 0
    for char in body:
        checksum ^= ord(char)
    return f"${body}*{checksum ^ int(corrupt):02X}"


def _write_log(path: Path, *sentences: str) -> Path:
    path.write_bytes(("\r\n".join(sentences) + "\r\n").encode("ascii"))
    return path


def _decode_rows(records):
    return [dict(zip(NMEA_COLUMNS, row)) for row in records.rows]


def _angle(value: float, digits: int) -> str:
    degrees = int(abs(value))
    minutes = (abs(value) - degrees) * 60
    return f"{degrees:0{digits}d}{minutes:09.6f}"


def write_city_fixture(directory: Path) -> tuple[Path, Path]:
    """生成含三段楼宇遮挡与一个坏校验报文的模拟日志，以及同时间基准的真值。"""
    directory.mkdir(parents=True, exist_ok=True)
    reference, observations, _ = simulate(42)
    start = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)

    def as_wgs84(xyz):
        # 本地近似只用于生成测试样例，观测与参考使用同一个变换。
        east, north, up = xyz.T
        latitude = 30 + north / 110_852.0
        longitude = 120 + east / (111_412.0 * cos(radians(30)))
        return np.column_stack((latitude, longitude, up + 100))

    truth = directory / "reference_wgs84.csv"
    write_csv(truth, ("time_s", *WGS84_COLUMNS),
              zip(start.timestamp() + reference.t, *as_wgs84(reference.xyz).T))

    sentences = []
    samples = zip(observations.t, as_wgs84(observations.xyz), observations.valid)
    for i, (elapsed, lla, valid) in enumerate(samples):
        stamp = datetime.fromtimestamp(start.timestamp() + elapsed, timezone.utc)
        clock = stamp.strftime("%H%M%S.%f")[:9]
        talker = "GN" if i % 2 == 0 else "GP"
        if valid:
            latitude, longitude, height = lla
            coords = f"{_angle(latitude, 2)},N,{_angle(longitude, 3)},E"
            gga = f"{talker}GGA,{clock},{coords},1,10,1.0,{height + 25:.3f},M,-25.000,M,,"
            status = "A"
        else:
            coords = ",,,"
            gga = f"{talker}GGA,{clock},{coords},0,00,99.99,,,,,,"
            status = "V"
        rmc = f"{talker}RMC,{clock},{status},{coords},,,{stamp:%d%m%y},,,"
        sentences.extend((_sentence(gga), _sentence(rmc)))
        if i == 0:
            sentences.append(_sentence("GNGSV,1,1,02,01,40,010,42,02,30,020,38,1"))
            sentences.append(_sentence(gga, corrupt=True))
    return _write_log(directory / "city_observations.nmea", *sentences), truth


class CityNmeaTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)

    def test_merge_midnight_quality_and_bad_checksum(self):
        """合并重复 UTC 历元，保留跨午夜丢星并统计坏校验。"""
        gsa = ",".join(["GNGSA", "A", "3", "01", "02", *([""] * 10),
                        "1.8", "0.9", "1.6", "1"])
        log = _write_log(
            self.folder / "quality.nmea",
            _sentence("GNGGA,235959.750,3456.0000,S,12300.0000,W,4,07,,43.2,M,-24.2,M,,"),
            _sentence("GNRMC,235959.75,A,3456.0000,S,12300.0000,W,0.0,,311226,,,"),
            _sentence(gsa),
            _sentence("GNGSV,2,1,06,01,40,010,30,02,40,020,,03,40,030,42,04,40,040,40,1"),
            _sentence("GNGSV,2,2,06,05,30,050,44,06,20,060,38,1"),
            _sentence("GNGSV,1,1,02,01,40,010,45,02,40,020,,5"),
            _sentence("GPGSV,1,1,01,01,40,010,90,1"),
            _sentence("GPGGA,000000.250,,,,,0,00,,,,,,,"),
            _sentence("GPRMC,000000.250,V,,,,,,,010127,,,"),
            _sentence("GPGGA,000000.500,3456.0000,S,12300.0000,W,1,05,1.2,35.2,M,,M,,"),
            _sentence("GPRMC,000000.750,A,,,,,,,010127,,,"),
            _sentence("GNGGA,000001.000,3456.0000,S,12300.0000,W,1,05,1.2,35.2,M,0,M,,",
                      corrupt=True),
            _sentence("GNRMC,246000,V,,,,,,,010127,,,"),
        )
        data = read_nmea(log)
        rows = _decode_rows(data)
        midnight = timegm(date(2027, 1, 1).timetuple())
        self.assertEqual([row["time_s"] for row in rows],
                         [midnight - 0.25, midnight + 0.25, midnight + 0.5, midnight + 0.75])
        self.assertEqual(data.bad_checksum, 1)
        self.assertEqual(data.malformed, 1)
        first = rows[0]
        self.assertAlmostEqual(first["lat_deg"], -34.93333333333333)
        self.assertEqual(first["lon_deg"], -123)
        self.assertAlmostEqual(first["alt_m"], 19)
        self.assertEqual(first["fix_quality"], 4)
        self.assertEqual(first["satellites_used"], 7)
        self.assertEqual(first["satellites_in_view"], 6)
        self.assertEqual(first["hdop"], 0.9)
        self.assertEqual(first["vdop"], 1.6)
        self.assertAlmostEqual(first["snr_mean_dbhz"], (45 + 42 + 40 + 44 + 38) / 5)
        self.assertEqual(rows[1]["fix_quality"], 0)
        self.assertEqual(rows[1]["rmc_status"], "V")
        for row in rows[1:]:
            self.assertTrue(all(row[key] is None for key in WGS84_COLUMNS))
            self.assertIsNone(row["snr_mean_dbhz"])

    def test_gga_without_rmc_and_satellite_group_across_talkers(self):
        """无 RMC 时支持相对时间及指定日期，并识别跨系统的完整 GSV。"""
        log = _write_log(
            self.folder / "gga_only.nmea",
            _sentence("GPGGA,235959.8,3000.0,N,12000.0,E,1,08,1.1,75,M,25,M,,"),
            _sentence("GPGSV,2,1,02,01,45,010,40"),
            _sentence("GBGSV,2,2,02,01,50,020,36"),
            _sentence("GPGGA,000000.2,3000.0,N,12000.0,E,1,08,1.1,75,M,25,M,,"),
            _sentence("GPGSV,2,1,05,01,45,010,40"),
        )
        records = read_nmea(log)
        rows = _decode_rows(records)
        self.assertEqual(records.time_basis, "首历元相对秒")
        self.assertEqual([row["time_s"] for row in rows], [0, 0.4])
        self.assertEqual(rows[0]["satellites_in_view"], 2)
        self.assertEqual(rows[0]["snr_mean_dbhz"], 38)
        self.assertIsNone(rows[1]["satellites_in_view"])
        explicit = read_nmea(log, date(2026, 12, 12))
        midnight = timegm(date(2026, 12, 13).timetuple())
        self.assertEqual([row[0] for row in explicit.rows], [midnight - 0.2, midnight + 0.2])

    def test_void_rmc_and_multiconstellation_priority(self):
        """同系统无效 RMC 触发缺测，多系统 GGA 优先于同历元单系统 GGA。"""
        log = _write_log(
            self.folder / "invalid.nmea",
            _sentence("GPGGA,120000.00,3000.0,N,12000.0,E,1,08,1.1,75,M,25,M,,"),
            _sentence("GPRMC,120000.00,V,,,,,,,121226,,,"),
            _sentence("GNGGA,120001.00,3100.0,N,12000.0,E,4,09,1.1,75,M,25,M,,"),
            _sentence("GPGGA,120001.00,3000.0,N,12000.0,E,1,08,1.1,75,M,25,M,,"),
        )
        rows = _decode_rows(read_nmea(log))
        self.assertTrue(all(rows[0][key] is None for key in WGS84_COLUMNS))
        self.assertEqual(rows[1]["lat_deg"], 31)
        self.assertEqual(rows[1]["fix_quality"], 4)

    def test_no_valid_timestamp(self):
        """没有可用 UTC 时刻的日志应给出可定位的错误。"""
        log = _write_log(self.folder / "bad.nmea", _sentence("GPGSV,1,1,00"),
                         _sentence("GNRMC,120000,V,,,,,,,121226,,,", corrupt=True))
        with self.assertRaisesRegex(ValueError, "有效 UTC"):
            read_nmea(log)

    def test_city_reconstruction_cli(self):
        """在公开命令入口跑通楼宇遮挡重建，并独立核算两种评估域的 RMSE。"""
        log, truth = write_city_fixture(self.folder)
        csv_path = self.folder / "observations_wgs84.csv"
        output = self.folder / "results"
        command = [sys.executable, "-m", "gnss_track"]
        environment = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        result = subprocess.run([*command, "convert-nmea", "--input", str(log),
                                 "--out", str(csv_path)], check=True,
                                capture_output=True, encoding="utf-8", env=environment)
        self.assertIn("校验失败的报文 1 条", result.stdout)
        self.assertEqual(int(read_track(csv_path, WGS84_COLUMNS).valid.sum()), 399)
        subprocess.run([*command, "process", "--observations", str(csv_path),
                        "--reference", str(truth), "--coordinates", "wgs84",
                        "--out", str(output)], check=True, capture_output=True,
                       encoding="utf-8", env=environment)
        self.assertTrue((output / "metrics.md").is_file())
        with (output / "comparison.png").open("rb") as image:
            self.assertEqual(image.read(8), b"\x89PNG\r\n\x1a\n")
        with (output / "metrics.csv").open(encoding="utf-8-sig", newline="") as file:
            metrics = {(row["comparison"], row["stage"]): row for row in csv.DictReader(file)}
        with (output / "trajectories.csv").open(encoding="utf-8-sig", newline="") as file:
            points = list(csv.DictReader(file))

        def rmse(rows, stage):
            squared = [
                sum((float(row[f"{stage}_{axis}_m"]) - float(row[f"reference_{axis}_m"])) ** 2
                    for axis in ("east", "north", "up"))
                for row in rows
            ]
            return sqrt(sum(squared) / len(squared))

        outage = [row for row in points if row["observation_status"] == "missing"]
        common = [row for row in points if row["observation_status"] != "missing"]
        self.assertEqual(len(outage), 82)
        self.assertEqual(len(common), 399)
        self.assertEqual(sum(row["interpolated"] == "1" for row in outage), 6)
        for scope, epochs, stages in (
            ("common", common, ("raw", "kalman", "rts")),
            ("outage", outage, ("kalman", "rts")),
        ):
            for stage in stages:
                metric = metrics[scope, stage]
                self.assertEqual(int(metric["samples"]), len(epochs))
                self.assertAlmostEqual(float(metric["rmse_3d_m"]), rmse(epochs, stage), places=9)
            error = [float(metrics[scope, stage]["rmse_3d_m"]) for stage in stages]
            self.assertEqual(error, sorted(error, reverse=True))
            self.assertLess(error[-1], error[-2])
        self.assertEqual(metrics["outage", "raw"]["rmse_3d_m"], "")


if __name__ == "__main__":
    unittest.main()
