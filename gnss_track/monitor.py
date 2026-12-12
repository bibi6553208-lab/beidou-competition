"""城市低空航迹监管会话，供串口和日志回放使用。"""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from time import monotonic

import numpy as np

from .evaluate import align_reference, compare
from .kalman import KalmanCV, filter_and_smooth
from .nmea import NMEA_COLUMNS
from .preprocess import preprocess
from .quality import QualityGate
from .track import QUALITY_COLUMNS, Track, insert_missing_epochs, to_enu


@dataclass(frozen=True)
class Alert:
    time_s: float | None
    kind: str
    message: str


@dataclass(frozen=True)
class OfflineResult:
    stages: dict[str, Track]
    reference: Track | None
    metrics: list[tuple]


class MonitorSession:
    """用有限前视确认孤立跳点，在线滤波状态逐历元推进。"""

    def __init__(self, parameters: dict[str, float], *, max_hdop: float | None = None,
                 grid_step_s: float | None = None, loss_timeout_s: float = 3.0):
        self.parameters = parameters.copy()
        self.gate = QualityGate(max_hdop=max_hdop)
        self.grid_step_s = grid_step_s
        self.loss_timeout_s = loss_timeout_s
        self.t: list[float] = []
        self.raw: list[np.ndarray] = []
        self.online: list[np.ndarray] = []
        self.quality_rejected: list[bool] = []
        self.latest_quality: dict[str, float | None] = {}
        self.origin: np.ndarray | None = None
        self.alerts: list[Alert] = []
        self.locked: bool | None = None
        self.link_lost = False
        self.last_wall = monotonic()
        self.missing_count = 0
        self.quality_count = 0
        self.jump_count = 0
        self.forward = KalmanCV(**self._kf_params())

    def _kf_params(self) -> dict[str, float]:
        fields = ("noise_h_m", "noise_v_m", "acceleration_psd", "initial_velocity_sigma_mps")
        return {name: self.parameters[name] for name in fields}

    def _preprocess(self, raw: Track, rejected: np.ndarray):
        fields = ("jump_threshold_m", "neighbor_window_s", "max_accel_mps2", "max_interp_span_s")
        params = {name: self.parameters[name] for name in fields}
        return preprocess(raw, **params, quality_rejected=rejected)

    def _alert(self, kind: str, message: str, time_s: float | None = None) -> None:
        self.alerts.append(Alert(time_s if time_s is not None else (self.t[-1] if self.t else None),
                                 kind, message))

    def check_link(self, now: float | None = None) -> None:
        """在串口有效历元停止到达时发出一次告警。"""
        now = monotonic() if now is None else now
        if not self.link_lost and now - self.last_wall >= self.loss_timeout_s:
            self.link_lost = True
            self._alert("接收超时", "串口未收到新的定位历元。")

    def _set_lock(self, valid: bool, time_s: float) -> None:
        if valid != self.locked:
            if not valid:
                self._alert("失锁", "接收机当前没有有效三维定位。", time_s)
            elif self.locked is False:
                self._alert("恢复定位", "接收机重新输出有效三维定位。", time_s)
            self.locked = valid

    def _append(self, time_s: float, position: np.ndarray, rejected: bool) -> None:
        self.t.append(time_s)
        self.raw.append(position)
        self.quality_rejected.append(rejected)
        self.missing_count += int(not np.isfinite(position).all())

    def _insert_gap(self, time_s: float) -> None:
        if not self.t:
            return
        previous = self.t[-1]
        gap = time_s - previous
        if gap > self.loss_timeout_s:
            self._alert("时间断档", f"相邻接收历元相隔 {gap:.2f} 秒。", time_s)
        step = self.grid_step_s
        if step is None or gap <= 1.5 * step:
            return
        if gap / step > 1000:
            self._alert("时间断档", "跨度超过 1000 个采样间隔，保留原始断档。", time_s)
            return
        ends = Track(np.array([previous, time_s]), np.zeros((2, 3)))
        for instant in insert_missing_epochs(ends, step).t[1:-1]:
            self._set_lock(False, instant)
            self._append(instant, np.full(3, np.nan), False)

    def append_epoch(self, row: tuple, now: float | None = None) -> None:
        """接收一个完整 NMEA 历元并处理可确认的在线轨迹点。"""
        values = dict(zip(NMEA_COLUMNS, row))
        time_s = float(values["time_s"])
        if self.t and time_s <= self.t[-1]:
            self._alert("时间异常", "收到重复或滞后的定位历元。", time_s)
            return
        self.last_wall = monotonic() if now is None else now
        if self.link_lost:
            self.link_lost = False
            self._alert("接收恢复", "串口重新收到定位历元。", time_s)
        self._insert_gap(time_s)
        lla = np.array(row[1:4], dtype=float)
        valid = bool(np.isfinite(lla).all())
        self._set_lock(valid, time_s)
        self.latest_quality = {key: values[key] for key in QUALITY_COLUMNS}
        self.latest_quality["satellites_in_view"] = values["satellites_in_view"]
        quality = {key: np.array([value], dtype=float) for key, value in self.latest_quality.items()}
        rejected, _ = self.gate.assess(np.array([valid]), quality)
        if rejected[0]:
            self.quality_count += 1
            limit = self.gate.max_hdop
            self._alert("质量异常", f"HDOP 超过门限 {limit:g}，该点不参与测量更新。", time_s)
        if valid:
            if self.origin is None:
                self.origin = lla.copy()
            position = to_enu(Track(np.array([time_s]), lla[None, :]), self.origin).xyz[0]
        else:
            position = np.full(3, np.nan)
        self._append(time_s, position, bool(rejected[0]))
        self._advance_ready()

    def _advance_ready(self, *, final: bool = False) -> None:
        if not self.t:
            return
        first = len(self.online)
        window = self.parameters["neighbor_window_s"]
        end = len(self.t) if final else bisect_right(self.t, self.t[-1] - window)
        if first >= end:
            return
        start = bisect_left(self.t, self.t[first] - window)
        history = Track(np.asarray(self.t[start:]), np.asarray(self.raw[start:]))
        clean = self._preprocess(history, np.asarray(self.quality_rejected[start:]))
        for index in range(first, end):
            inner = index - start
            if clean.rejected[inner]:
                self.jump_count += 1
                self._alert("跳点异常", "孤立跳点已剔除，使用模型预测。", self.t[index])
            observation = self.raw[index] if clean.trusted[inner] else None
            self.online.append(self.forward.observe(self.t[index], observation))

    def finish(self) -> None:
        """停止接收后，用会话尾部已有的邻点处理待确认历元。"""
        self._advance_ready(final=True)

    def reconstruct(self, reference: Track | None = None, *, wgs84_reference: bool = False
                    ) -> OfflineResult:
        """按整段原始观测执行预处理、前向 Kalman 与离线 RTS。"""
        if not self.t:
            raise ValueError("请先接收或回放一段航迹。")
        raw = Track(np.asarray(self.t), np.asarray(self.raw))
        clean = self._preprocess(raw, np.asarray(self.quality_rejected))
        if not clean.trusted.any():
            raise ValueError("没有可供 RTS 还原的可信三维定位。")
        filtered, smooth = filter_and_smooth(clean.track, clean.trusted, **self._kf_params())
        stages = {"raw": raw, "preprocessed": clean.track, "kalman": filtered, "rts": smooth}
        if reference is None:
            return OfflineResult(stages, None, [])
        if wgs84_reference:
            reference = to_enu(reference, self.origin)
        aligned = align_reference(reference, raw.t, self.parameters["reference_max_span_s"])
        return OfflineResult(stages, aligned, compare(aligned, stages, self.parameters["overlap_m"]))
