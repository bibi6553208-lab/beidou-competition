"""将接收机 NMEA-0183 日志转换为轨迹处理所用的 WGS84 历元。"""

from calendar import timegm
from dataclasses import dataclass, field
from datetime import date, timedelta
from math import isfinite
from pathlib import Path
import re

from .track import WGS84_COLUMNS

NMEA_COLUMNS = (
    "time_s", *WGS84_COLUMNS, "fix_quality", "rmc_status", "satellites_used",
    "satellites_in_view", "hdop", "vdop", "snr_mean_dbhz",
)
_HEADER = re.compile(r"^\$([A-Z]{2})(GGA|RMC|GSA|GSV),")
_CLOCK = re.compile(r"([0-9]{2})([0-9]{2})([0-9]{2})(?:\.([0-9]+))?")
_DAY_US = 86_400_000_000
_NO_POSITION = (None, None, None)


@dataclass(frozen=True)
class _Gga:
    position: tuple[float | None, float | None, float | None]
    quality: int | None
    satellites_used: int | None
    hdop: float | None


@dataclass
class _Epoch:
    gga: _Gga | None = None
    gga_talker: str = ""
    rmc_status: str | None = None
    rmc_talker: str = ""
    gsa: tuple[int, float | None, float | None] | None = None
    gsa_talker: str = ""
    gsv: dict[tuple[str, str], tuple[int, dict[tuple[str, str], float | None]]] = field(
        default_factory=dict
    )


@dataclass
class _GsvCycle:
    epoch: _Epoch
    length: int
    visible: int
    next_message: int = 1
    satellites: dict[tuple[str, str], float | None] = field(default_factory=dict)


@dataclass(frozen=True)
class NmeaRecords:
    rows: list[tuple]
    time_basis: str
    bad_checksum: int
    malformed: int


def _checksum_fields(line: str) -> list[str] | None:
    body, _, checksum = line[1:].partition("*")
    if not body.isascii() or not re.fullmatch(r"[0-9a-fA-F]{2}", checksum):
        return None
    value = 0
    for char in body:
        value ^= ord(char)
    return body.split(",") if value == int(checksum, 16) else None


def _clock_us(value: str) -> int:
    match = _CLOCK.fullmatch(value)
    if not match:
        raise ValueError("无效的 UTC 时刻")
    hours, minutes, seconds = map(int, match.groups()[:3])
    if hours >= 24 or minutes >= 60 or seconds >= 60:
        raise ValueError("超出范围的 UTC 时刻")
    fraction = (match[4] or "")[:6].ljust(6, "0")
    return ((hours * 60 + minutes) * 60 + seconds) * 1_000_000 + int(fraction)


def _rmc_date(value: str) -> date | None:
    if not value:
        return None
    if not re.fullmatch(r"[0-9]{6}", value):
        raise ValueError("无效的 RMC 日期")
    day, month, year = (int(value[i:i + 2]) for i in (0, 2, 4))
    return date((1900 if year >= 80 else 2000) + year, month, day)


def _angle(value: str, direction: str, positive: str, negative: str, limit: int) -> float:
    digits = len(str(limit))
    if direction not in (positive, negative) or not re.fullmatch(
        rf"[0-9]{{{digits + 2}}}(?:\.[0-9]+)?", value
    ):
        raise ValueError("无效的经纬度字段")
    degrees = int(value[:digits])
    minutes = float(value[digits:])
    result = degrees + minutes / 60
    if minutes >= 60 or result > limit:
        raise ValueError("经纬度超出范围")
    return -result if direction == negative else result


def _number(value: str, nonnegative: bool = False) -> float | None:
    if not value:
        return None
    number = float(value)
    if not isfinite(number) or (nonnegative and number < 0):
        raise ValueError("无效的数值字段")
    return number


def _count(value: str) -> int | None:
    if not value:
        return None
    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError("无效的计数字段")
    return int(value)


def _parse_gga(fields: list[str]) -> _Gga:
    if len(fields) < 7:
        raise ValueError("GGA 缺少定位质量字段")
    fields = fields + [""] * max(0, 13 - len(fields))
    latitude, ns, longitude, ew, quality, used, hdop = fields[2:9]
    height, unit, geoid, geoid_unit = fields[9:13]
    quality = _count(quality)
    position = _NO_POSITION
    if quality and all((latitude, longitude, height, geoid)):
        if unit != "M" or geoid_unit != "M":
            raise ValueError("GGA 高度及大地水准面分离量须为米")
        # WGS84 椭球高等于 GGA 正高加大地水准面分离量，后者可为负。
        altitude = _number(height) + _number(geoid)
        if not isfinite(altitude):
            raise ValueError("无效的椭球高")
        position = (_angle(latitude, ns, "N", "S", 90),
                    _angle(longitude, ew, "E", "W", 180), altitude)
    return _Gga(position, quality, _count(used), _number(hdop, nonnegative=True))


def _keep_gsv(
    fields: list[str], talker: str, epoch: _Epoch, cycles: dict[tuple[str, str], _GsvCycle]
) -> None:
    total, index, visible = (_count(value) for value in fields[1:4])
    if total is None or index is None or visible is None or not 1 <= index <= total:
        raise ValueError("无效的 GSV 分包序号")
    payload = fields[4:]
    signal = payload.pop() if len(payload) % 4 == 1 else ""
    if len(payload) % 4 or len(payload) > 16:
        raise ValueError("无效的 GSV 卫星字段")
    satellites = {
        (talker, satellite[0]): _number(satellite[3], nonnegative=True)
        for satellite in (payload[i:i + 4] for i in range(0, len(payload), 4))
        if satellite[0]
    }

    key = (talker, signal)
    if index == 1:
        cycles[key] = _GsvCycle(epoch, total, visible)
    cycle = cycles.get(key)
    # 部分设备在同一轮 GSV 内切换系统标识，只有续包归属唯一时才接续。
    if cycle is None:
        candidates = [
            (candidate_key, candidate) for candidate_key, candidate in cycles.items()
            if candidate_key[1] == signal and candidate.epoch is epoch
            and candidate.next_message == index and candidate.length == total
            and candidate.visible == visible
        ]
        if len(candidates) == 1:
            key, cycle = candidates[0]
    if (cycle is None or cycle.epoch is not epoch or cycle.next_message != index
            or cycle.length != total or cycle.visible != visible):
        return
    cycle.satellites.update(satellites)
    cycle.next_message += 1
    if index == total:
        talkers = {source for source, _ in cycle.satellites}
        summary_key = ("GN", signal) if len(talkers) > 1 else key
        epoch.gsv[summary_key] = (visible, cycle.satellites)
        del cycles[key]


def _gsv_summary(epoch: _Epoch) -> tuple[int | None, float | None]:
    if not epoch.gsv:
        return None, None
    has_combined = any(talker == "GN" for talker, _ in epoch.gsv)
    reported: dict[str, int] = {}
    satellites: dict[str, dict[tuple[str, str], float | None]] = {}
    for (talker, _), (count, measurements) in epoch.gsv.items():
        if has_combined and talker != "GN":
            continue
        if talker == "BD":
            talker = "GB"
        reported[talker] = max(count, reported.get(talker, 0))
        group = satellites.setdefault(talker, {})
        for (source, prn), snr in measurements.items():
            satellite = ("GB" if source == "BD" else source, prn)
            previous = group.setdefault(satellite, snr)
            if snr is not None and (previous is None or snr > previous):
                group[satellite] = snr

    # 同一系统内，同颗卫星的多个信号只使用最强的有效 SNR。
    visible = sum(max(count, len(satellites[talker])) for talker, count in reported.items())
    snrs = [snr for group in satellites.values() for snr in group.values() if snr is not None]
    return visible, sum(snrs) / len(snrs) if snrs else None


def _epoch_row(time_s: float, epoch: _Epoch) -> tuple:
    position = epoch.gga.position if epoch.gga else _NO_POSITION
    if epoch.rmc_status == "V" and epoch.rmc_talker in ("GN", epoch.gga_talker):
        position = _NO_POSITION
    quality = epoch.gga.quality if epoch.gga else None
    gsa_used, gsa_hdop, vdop = epoch.gsa or (None, None, None)
    used = epoch.gga.satellites_used if epoch.gga else None
    hdop = epoch.gga.hdop if epoch.gga else None
    visible, snr = _gsv_summary(epoch)
    return (time_s, *position, quality, epoch.rmc_status,
            used if used is not None else gsa_used, visible,
            hdop if hdop is not None else gsa_hdop, vdop, snr)


class NmeaParser:
    """共用的逐行解析器，串口可取出已完成的历元。"""

    def __init__(self):
        self.epochs: dict[int, _Epoch] = {}
        self.cycles: dict[tuple[str, str], _GsvCycle] = {}
        self.latest: int | None = None
        self.current: _Epoch | None = None
        self.origin_date: date | None = None
        self.last_emitted: int | None = None
        self.offset_us: int | None = None
        self.time_basis = "首历元相对秒"
        self.bad_checksum = 0
        self.malformed = 0
        self.late = 0

    def feed(self, entry: str) -> None:
        line = entry.strip()
        match = _HEADER.match(line)
        if not match:
            return
        talker, kind = match.groups()
        fields = _checksum_fields(line)
        if fields is None:
            self.bad_checksum += 1
            return
        try:
            if kind in ("GGA", "RMC"):
                clock = _clock_us(fields[1])
                if kind == "GGA":
                    gga = _parse_gga(fields)
                    day = None
                else:
                    status = fields[2]
                    if status not in ("A", "V"):
                        raise ValueError("无效的 RMC 定位状态")
                    day = _rmc_date(fields[9]) if len(fields) > 9 else None
                    if len(fields) > 12 and fields[12] == "N":
                        status = "V"

                instant = clock
                if self.latest is not None:
                    instant += (self.latest - clock + _DAY_US // 2) // _DAY_US * _DAY_US
                if day is not None:
                    if self.origin_date is None:
                        self.origin_date = day - timedelta(days=instant // _DAY_US)
                    instant = (day - self.origin_date).days * _DAY_US + clock
                if self.last_emitted is not None and instant <= self.last_emitted:
                    self.late += 1
                    self.current = None
                    self.cycles.clear()
                    return
                self.latest = instant if self.latest is None else max(self.latest, instant)
                epoch = self.epochs.setdefault(instant, _Epoch())
                if epoch is not self.current:
                    self.cycles.clear()
                    self.current = epoch
                if kind == "GGA" and (epoch.gga_talker != "GN" or talker == "GN"):
                    epoch.gga, epoch.gga_talker = gga, talker
                if kind == "RMC" and (epoch.rmc_talker != "GN" or talker == "GN"):
                    epoch.rmc_status, epoch.rmc_talker = status, talker
            elif self.current is not None and kind == "GSA":
                _keep_gsa(fields, talker, self.current)
            elif self.current is not None:
                _keep_gsv(fields, talker, self.current, self.cycles)
        except (ValueError, IndexError, OverflowError):
            self.malformed += 1

    def drain(self, *, final: bool = False, start_date: date | None = None) -> list[tuple]:
        """保留最新历元接收同历元质量字段，停止接收时交付剩余历元。"""
        ready = sorted(instant for instant in self.epochs if final or instant < self.latest)
        if not ready:
            return []
        if self.offset_us is None:
            origin = self.origin_date
            if origin is None and start_date is not None:
                origin = start_date - timedelta(days=ready[0] // _DAY_US)
            if origin is not None:
                self.offset_us = timegm(origin.timetuple()) * 1_000_000
                self.time_basis = "UTC Unix 秒"
            else:
                self.offset_us = -ready[0]
        rows = []
        for instant in ready:
            epoch = self.epochs.pop(instant)
            rows.append(_epoch_row((instant + self.offset_us) / 1_000_000, epoch))
            if epoch is self.current:
                self.current = None
                self.cycles.clear()
        self.last_emitted = ready[-1]
        return rows


def _keep_gsa(fields: list[str], talker: str, epoch: _Epoch) -> None:
    fix_type = _count(fields[2])
    if fix_type not in (1, 2, 3):
        raise ValueError("无效的 GSA 定位类型")
    used = sum(bool(value) for value in fields[3:15]) if fix_type > 1 else 0
    hdop = _number(fields[16], nonnegative=True)
    vdop = _number(fields[17], nonnegative=True)
    if epoch.gsa_talker != "GN" or talker == "GN":
        epoch.gsa = (used, hdop, vdop)
        epoch.gsa_talker = talker


def read_nmea(path: Path, start_date: date | None = None) -> NmeaRecords:
    """按 UTC 时刻合并 GGA/RMC，并将紧随其后的 GSA/GSV 质量数据附至该历元。"""
    parser = NmeaParser()
    with path.open(encoding="utf-8-sig", errors="replace") as log:
        for entry in log:
            parser.feed(entry)
    rows = parser.drain(final=True, start_date=start_date)
    if not rows:
        raise ValueError(f"{path} 中没有通过校验且含有效 UTC 时刻的 GGA/RMC 报文。")
    return NmeaRecords(rows, parser.time_basis, parser.bad_checksum, parser.malformed)
