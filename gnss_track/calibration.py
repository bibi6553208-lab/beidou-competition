"""为城市楼宇遮挡轨迹准备可复现的参数标定配置和合成观测。"""

from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np

from .quality import QualityGate
from .simulate import simulate
from .track import Track

TUNABLE_PARAMETERS = {
    "noise_h_m", "noise_v_m", "acceleration_psd", "jump_threshold_m", "max_interp_span_s",
}


@dataclass(frozen=True)
class CalibrationProfile:
    name: str
    quality: QualityGate
    parameters: dict[str, float]


def read_profiles(path: Path) -> list[CalibrationProfile]:
    """读取用户指定的候选配置，在执行滤波之前验证每个字段。"""
    records = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(records, list) or not records:
        raise ValueError("配置文件须包含非空的候选配置数组。")
    profiles = []
    names = {"baseline"}
    for record in records:
        if not isinstance(record, dict) or set(record) - {"name", "quality", "parameters"}:
            raise ValueError("每组候选只能包含 name、quality 和 parameters。")
        name = record.get("name")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError("候选名称须非空且唯一，baseline 由标定命令保留。")
        quality = record.get("quality", {})
        parameters = record.get("parameters", {})
        if not isinstance(quality, dict) or not isinstance(parameters, dict):
            raise ValueError(f"候选 {name} 的 quality 与 parameters 须为对象。")
        try:
            gate = QualityGate(**quality)
        except (TypeError, ValueError) as error:
            raise ValueError(f"候选 {name} 的质量门限无效。{error}") from error
        for field, value in parameters.items():
            if (field not in TUNABLE_PARAMETERS or type(value) not in (int, float)
                    or not 0 < value < float("inf")):
                raise ValueError(f"候选 {name} 的参数不受支持或取值无效。{field}")
        names.add(name)
        profiles.append(CalibrationProfile(name, gate, parameters))
    return profiles


def demo_profiles() -> list[CalibrationProfile]:
    """比较两档 HDOP 阈值，并在严格阈值下单独检验滤波参数。"""
    strict = QualityGate(max_hdop=2.5)
    return [
        CalibrationProfile("hdop-4", QualityGate(max_hdop=4), {}),
        CalibrationProfile("hdop-2.5", strict, {}),
        CalibrationProfile("hdop-2.5-tuned", strict,
                           {"noise_h_m": 2.6, "noise_v_m": 4.1, "acceleration_psd": 1.4}),
    ]


def simulate_quality(seed: int) -> tuple[Track, Track, dict[str, np.ndarray]]:
    """生成含丢星和成簇定位漂移的“8”字形合成轨迹。"""
    reference, raw, _ = simulate(seed, "figure-eight")
    t = raw.t
    xyz = raw.xyz.copy()
    quality = {
        "fix_quality": np.full(len(t), 4.0),
        "satellites_used": np.full(len(t), 12.0),
        "hdop": np.full(len(t), 1.2),
        "vdop": np.full(len(t), 1.8),
        "snr_mean_dbhz": np.full(len(t), 39.0),
    }
    for start, end, bias, fields in (
        (45, 50, [8, -10, 8], (1, 4, 5.0, 7.0, 19.0)),
        (77, 81, [-6, 7, 5], (1, 5, 3.2, 4.5, 25.0)),
    ):
        affected = (t >= start) & (t < end)
        xyz[affected] += bias
        for column, value in zip(quality.values(), fields):
            column[affected] = value
    for column in quality.values():
        column[~raw.valid] = np.nan
    return reference, Track(t, xyz), quality
