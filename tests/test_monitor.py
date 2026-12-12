"""验证航迹监管的串口组帧、实时滤波、告警和离线指标。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import numpy as np
from numpy.testing import assert_allclose, assert_array_equal

from gnss_track.cli import PARAMETERS, _parser
from gnss_track.monitor import MonitorSession
from gnss_track.monitor_sources import decode_serial_updates, replay_updates, serial_updates
from gnss_track.nmea import read_nmea
from gnss_track.track import WGS84_COLUMNS, read_track
from tests.test_nmea import _sentence, write_city_fixture


def _epoch(t, *, altitude=100.0, hdop=1.0, valid=True):
    position = (30.0, 120.0, altitude) if valid else (None, None, None)
    return (float(t), *position, int(valid), "A" if valid else "V", 8 if valid else 0,
            12, hdop, 1.8, 38.0)


def _session(**options):
    parameters = {flag.replace("-", "_"): default for flag, default, _ in PARAMETERS}
    return MonitorSession(parameters, **options)


class MonitorTests(unittest.TestCase):
    def test_replay_online_and_offline_use_same_filter(self):
        """日志回放、前向 Kalman 和整段 RTS 共用已验证的处理链路。"""
        with TemporaryDirectory() as scratch:
            log, truth = write_city_fixture(Path(scratch))
            reference = read_track(truth, WGS84_COLUMNS)
            session = _session()
            for update in replay_updates(log, 1e8, Event()):
                session.append_epoch(update.row)
            self.assertGreater(len(session.t) - len(session.online), 0)
            session.finish()
            result = session.reconstruct(reference, wgs84_reference=True)

        assert_array_equal(result.stages["kalman"].t, session.t)
        assert_allclose(result.stages["kalman"].xyz, session.online, rtol=0, atol=1e-10)
        self.assertEqual((len(session.t), session.missing_count, session.jump_count), (481, 82, 14))
        self.assertIn("失锁", {alert.kind for alert in session.alerts})
        self.assertIn("恢复定位", {alert.kind for alert in session.alerts})
        common = {stage: values for scope, stage, *values in result.metrics if scope == "common"}
        self.assertEqual(common["rts"][0], 399)
        self.assertLess(common["rts"][3], common["kalman"][3])

    def test_live_lookahead_quality_and_gap_repair(self):
        """经过前视验证的跳点和低质量点都退出实时测量更新。"""
        session = _session(max_hdop=2.5)
        for i in range(9):
            session.append_epoch(_epoch(i / 2, altitude=180 if i == 8 else 100))
        self.assertEqual(len(session.online), 5)
        self.assertEqual(session.jump_count, 0)
        for i in range(9, 24):
            session.append_epoch(_epoch(i / 2, altitude=160 if i == 16 else 100,
                                        hdop=4 if i == 16 else 1))
        session.finish()

        self.assertEqual((session.jump_count, session.quality_count), (1, 1))
        self.assertEqual([a.kind for a in session.alerts], ["跳点异常", "质量异常"])
        assert_allclose(session.online, 0, atol=1e-12)
        result = session.reconstruct()
        assert_allclose(result.stages["raw"].xyz[[8, 16], 2], [80, 60], atol=1e-6)
        assert_allclose(result.stages["preprocessed"].xyz[[8, 16]], 0, atol=1e-12)

    def test_serial_timeout_alerts_once_and_gap_is_predicted(self):
        """串口静默触发一次告警，恢复后按采样间隔补入原始缺测历元。"""
        session = _session(loss_timeout_s=3, grid_step_s=1)
        session.append_epoch(_epoch(0), now=10)
        session.check_link(now=13)
        session.check_link(now=14)
        session.append_epoch(_epoch(4), now=14.1)
        session.finish()

        self.assertFalse(session.link_lost)
        assert_array_equal(session.t, [0, 1, 2, 3, 4])
        self.assertEqual(session.missing_count, 3)
        self.assertEqual([a.kind for a in session.alerts],
                         ["接收超时", "接收恢复", "时间断档", "失锁", "恢复定位"])
        assert_allclose(session.online, 0, atol=1e-12)
        self.assertTrue(np.isnan(session.reconstruct().stages["preprocessed"].xyz[1:4]).all())

    def test_uninitialized_session_has_no_offline_route(self):
        session = _session()
        with self.assertRaisesRegex(ValueError, "接收或回放"):
            session.reconstruct()
        session.append_epoch(_epoch(0, valid=False))
        session.finish()
        with self.assertRaisesRegex(ValueError, "可信三维定位"):
            session.reconstruct()

    def test_monitor_command_accepts_an_exclusive_input_source(self):
        args = _parser().parse_args(["monitor", "--port", "COM12", "--baudrate", "115200"])
        self.assertEqual((args.command, args.port, args.baudrate), ("monitor", "COM12", 115200))
        self.assertIsNone(args.nmea)


class MonitorSourceTests(unittest.TestCase):
    def test_fragmented_stream_keeps_quality_and_reports_checksum_error(self):
        """分块串口兼容跨午夜，报文校验与文件解析保持一致。"""
        sentences = [
            _sentence("GNGGA,235959.75,3000.00,N,12000.00,E,1,08,1.1,75,M,25,M,,"),
            _sentence("GNRMC,235959.75,A,3000.00,N,12000.00,E,0,0,121226,,,"),
            _sentence("GPGSV,1,1,01,01,45,010,40"),
            _sentence("GPGGA,000000.25,,,,,0,0,99.99,,,,,,"),
            _sentence("GPRMC,000000.25,V,,,,,,,131226,,,"),
            _sentence("GNRMC,000001.25,V,,,,,,,131226,,,", corrupt=True),
        ]
        wire = ("\r\n".join(sentences) + "\r\n").encode("ascii")
        stop = Event()
        chunks = iter(wire[i:i + 13] for i in range(0, len(wire), 13))

        def read():
            chunk = next(chunks, b"")
            if not chunk:
                stop.set()
            return chunk

        packets = list(decode_serial_updates(read, stop))
        with TemporaryDirectory() as scratch:
            file = Path(scratch) / "city.nmea"
            file.write_bytes(wire)
            batch = read_nmea(file)

        self.assertEqual([packet.row for packet in packets if packet.row is not None], batch.rows)
        self.assertEqual(packets[-1].bad_checksum, 1)
        self.assertTrue(any(packet.row is None for packet in packets))
        self.assertEqual(batch.rows[0][-1], 40)
        self.assertEqual(batch.rows[1][0] - batch.rows[0][0], 0.5)

    def test_replay_stop_aborts_waiting(self):
        with TemporaryDirectory() as scratch:
            log, _ = write_city_fixture(Path(scratch))
            stop = Event()
            generator = replay_updates(log, 1, stop)
            self.assertIsNotNone(next(generator).row)
            stop.set()
            self.assertEqual(list(generator), [])

    def test_no_serial_open_for_invalid_port(self):
        with self.assertRaisesRegex(ValueError, "COM3"):
            list(serial_updates("not a COM port", 9600, Event()))

    @patch("gnss_track.monitor_sources._win32_serial_api")
    @patch("gnss_track.monitor_sources.sys.platform", "win32")
    def test_windows_serial_releases_port_on_stop(self, api_call):
        """替身验证 8N1 配置、读取超时与释放句柄。"""
        api = api_call.return_value
        api.CreateFileW.return_value = 123
        stop = Event()

        def mock_read(*_):
            stop.set()
            return 1

        api.ReadFile.side_effect = mock_read
        self.assertEqual(list(serial_updates("COM12", 115200, stop)), [])
        self.assertTrue(api.CreateFileW.call_args.args[0].endswith("COM12"))
        dcb = api.SetCommState.call_args.args[1]._obj
        self.assertEqual((dcb.baud_rate, dcb.byte_size, dcb.parity, dcb.stop_bits),
                         (115200, 8, 0, 0))
        self.assertEqual(api.SetCommTimeouts.call_args.args[1]._obj.read_constant, 100)
        api.CloseHandle.assert_called_once_with(123)
