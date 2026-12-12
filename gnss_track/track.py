
"""Trajectory representation, CSV adapter, and WGS84 conversion."""

import csv
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ENU_COLUMNS = ("east_m", "north_m", "up_m")
WGS84_COLUMNS = ("lat_deg", "lon_deg", "alt_m")
MISSING = {"", "na", "nan", "null"}
QUALITY_COLUMNS = ("fix_quality", "satellites_used", "hdop", "vdop", "snr_mean_dbhz")


@dataclass(frozen=True)
class Track:
    t: np.ndarray
    xyz: np.ndarray

    def __post_init__(self):
        if self.t.ndim != 1 or self.xyz.shape != (len(self.t), 3):
            raise ValueError("A track requires one timestamp and three coordinates per row.")
        if not len(self.t) or not np.isfinite(self.t).all() or np.any(np.diff(self.t) <= 0):
            raise ValueError("Track timestamps must be finite, unique, and strictly increasing.")

    @property
    def valid(self) -> np.ndarray:
        return np.isfinite(self.xyz).all(axis=1)


def read_track(path: Path, columns: tuple[str, ...]) -> Track:
    """Read canonical columns; blanks or NA in any coordinate mark the whole fix missing."""
    track, _ = _read_track(path, columns, with_quality=False)
    return track


def read_track_with_quality(
    path: Path, columns: tuple[str, ...],
) -> tuple[Track, dict[str, np.ndarray]]:
    """读取轨迹及可用质量列，按同一顺序排列历元。"""
    return _read_track(path, columns, with_quality=True)


def _quality_value(field: str, value: str | None) -> float:
    try:
        number = float(value) if value else np.nan
    except (ValueError, OverflowError):
        return np.nan
    if not np.isfinite(number) or number < 0:
        return np.nan
    if field in ("fix_quality", "satellites_used") and not number.is_integer():
        return np.nan
    return number


def _read_track(
    path: Path, columns: tuple[str, ...], *, with_quality: bool,
) -> tuple[Track, dict[str, np.ndarray]]:
    times, points = [], []
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        required = ("time_s", *columns)
        if reader.fieldnames is None or any(
            reader.fieldnames.count(key) != 1 for key in required
        ):
            raise ValueError(f"{path}: expected one of each column {', '.join(required)}")
        quality = {field: [] for field in QUALITY_COLUMNS
                   if with_quality and field in reader.fieldnames}
        if any(reader.fieldnames.count(field) != 1 for field in quality):
            raise ValueError(f"{path} 含重复的质量列。")
        for row in reader:
            if any(row[key] is None for key in required):
                raise ValueError(f"{path}:{reader.line_num}: incomplete CSV row.")
            try:
                t = float(row["time_s"])
                fields = [row[key].strip() for key in columns]
                values = [np.nan if value.lower() in MISSING else float(value)
                          for value in fields]
                if not np.isfinite(t) or np.isinf(values).any():
                    raise ValueError
            except ValueError as error:
                raise ValueError(f"{path}:{reader.line_num}: invalid numeric field.") from error
            times.append(t)
            points.append(values if np.isfinite(values).all() else [np.nan] * 3)
            for field, samples in quality.items():
                samples.append(_quality_value(field, row[field]))
    order = np.argsort(times, kind="stable")
    try:
        track = Track(np.asarray(times, dtype=float)[order],
                      np.asarray(points, dtype=float).reshape(-1, 3)[order])
        return track, {field: np.asarray(samples, dtype=float)[order]
                       for field, samples in quality.items()}
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error


def write_csv(path: Path, headers, rows) -> None:
    """Use UTF-8 with BOM for spreadsheet readers and empty cells for missing values."""
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(headers)
        for row in rows:
            writer.writerow(
                (str(float(value)) if np.isfinite(value) else "")
                if isinstance(value, (float, np.floating)) else value
                for value in row
            )


def write_track(path: Path, track: Track) -> None:
    write_csv(path, ("time_s", *ENU_COLUMNS), zip(track.t, *track.xyz.T))


def insert_missing_epochs(track: Track, step_s: float) -> Track:
    """Insert empty rows in timestamp gaps while preserving every original timestamp."""
    largest_gap = np.max(np.diff(track.t), initial=0)
    if largest_gap <= step_s * 1.5:
        return track
    if np.sum(np.diff(track.t) / step_s) > 1_000_000:
        raise ValueError("Requested grid is too large. Check time_s units and --grid-step-s.")
    times, points = [track.t[0]], [track.xyz[0]]
    for i, (left, right) in enumerate(zip(track.t[:-1], track.t[1:]), start=1):
        if right - left > step_s * 1.5:
            # Leave at least half a sample interval before the original right-hand fix.
            count = int(np.floor((right - left) / step_s - 0.5))
            times.extend(left + step_s * np.arange(1, count + 1))
            points.extend([[np.nan] * 3] * count)
        times.append(right)
        points.append(track.xyz[i])
    return Track(np.array(times), np.array(points))


def _ecef(lla: np.ndarray) -> np.ndarray:
    """Convert WGS84 latitude, longitude and ellipsoidal height to ECEF metres."""
    lat_deg, lon_deg, height = lla.T
    if np.any(np.abs(lat_deg) > 90) or np.any(np.abs(lon_deg) > 180):
        raise ValueError("WGS84 latitude/longitude must be within ±90°/±180°.")
    latitude, longitude = np.deg2rad(lla[:, :2]).T
    a = 6_378_137.0
    flattening = 1 / 298.257223563
    eccentricity_squared = flattening * (2 - flattening)
    radius = a / np.sqrt(1 - eccentricity_squared * np.sin(latitude) ** 2)
    return np.column_stack((
        (radius + height) * np.cos(latitude) * np.cos(longitude),
        (radius + height) * np.cos(latitude) * np.sin(longitude),
        (radius * (1 - eccentricity_squared) + height) * np.sin(latitude),
    ))


def to_enu(track: Track, origin: np.ndarray) -> Track:
    """Rotate ECEF offsets into the fixed east/north/up frame used by all stages."""
    latitude, longitude = np.deg2rad(origin[:2])
    sin_lat, cos_lat = np.sin(latitude), np.cos(latitude)
    sin_lon, cos_lon = np.sin(longitude), np.cos(longitude)
    rotation = np.array([
        [-sin_lon, cos_lon, 0],
        [-sin_lat * cos_lon, -sin_lat * sin_lon, cos_lat],
        [cos_lat * cos_lon, cos_lat * sin_lon, sin_lat],
    ])
    xyz = (_ecef(track.xyz) - _ecef(origin[None, :])) @ rotation.T
    return Track(track.t, xyz)
