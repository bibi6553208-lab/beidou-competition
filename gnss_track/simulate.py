"""模拟城市低空物流航线、楼宇遮挡及不同接收模式的定位观测。"""

import numpy as np

from .track import Track

ROUTES = ("default", "circle", "figure-eight")
SIMULATED_MODE_NOISE_M = {"single": (2.2, 3.5), "multi": (1.3, 2.0)}


def _reference(route: str) -> Track:
    t = np.arange(481) * 0.25
    if route == "default":
        midpoint = (t[:-1] + t[1:]) / 2
        # 保留原基准航线的直飞、左右转弯及采样顺序。
        heading = np.deg2rad(
            95 * np.clip((midpoint - 20) / 16, 0, 1)
            - 125 * np.clip((midpoint - 64) / 22, 0, 1)
        )
        speed = 8 + 0.8 * np.sin(midpoint / 13)
        horizontal = np.column_stack((np.cos(heading), np.sin(heading))) * speed[:, None]
        en = np.vstack(([0, 0], np.cumsum(horizontal * np.diff(t)[:, None], axis=0)))
    elif route == "circle":
        angle = 2 * np.pi * t / t[-1]
        en = np.column_stack((130 * np.sin(angle), 130 * (1 - np.cos(angle))))
    elif route == "figure-eight":
        angle = 2 * np.pi * t / t[-1]
        en = np.column_stack((115 * np.sin(angle), 57.5 * np.sin(2 * angle)))
    else:
        raise ValueError(f"未知航线预设 {route!r}。可选值为 {', '.join(ROUTES)}。")
    up = 25 + 45 * _ramp(t, start=7, end=42) - 34 * _ramp(t, start=73, end=108)
    return Track(t, np.column_stack((en, up)))


def _single_outages(t: np.ndarray) -> np.ndarray:
    # 一段可插值的短遮挡和两段需要预测的长遮挡。
    return (((t >= 29) & (t <= 30.25)) | ((t >= 54) & (t < 66))
            | ((t >= 90) & (t < 97)))


def _observations(
    reference: Track, seed: int, noise_m: tuple[float, float],
    missing: np.ndarray, jump_excluded: np.ndarray,
) -> tuple[Track, np.ndarray]:
    rng = np.random.default_rng(seed)
    noise_h, noise_v = noise_m
    xyz = reference.xyz + rng.normal(scale=[noise_h, noise_h, noise_v], size=reference.xyz.shape)
    t = reference.t
    usable = np.flatnonzero(~jump_excluded & (t > 3) & (t < 117))
    jumps = []
    for index in rng.permutation(usable):
        if all(abs(index - previous) > 5 for previous in jumps):
            jumps.append(index)
        if len(jumps) == 14:
            break
    directions = rng.normal(size=(len(jumps), 3))
    directions /= np.linalg.norm(directions, axis=1)[:, None]
    xyz[jumps] += directions * rng.uniform(32, 72, size=(len(jumps), 1))
    xyz[missing] = np.nan
    labels = np.full(len(t), "normal", dtype="<U8")
    labels[jumps] = "outlier"
    labels[missing] = "missing"
    return Track(t, xyz), labels


def simulate(seed: int, route: str = "default") -> tuple[Track, Track, np.ndarray]:
    """生成参考、带噪声的定位轨迹和遮挡、跳点标签。"""
    reference = _reference(route)
    missing = _single_outages(reference.t)
    raw, labels = _observations(reference, seed, SIMULATED_MODE_NOISE_M["single"], missing, missing)
    return reference, raw, labels


def simulate_modes(seed: int, route: str = "default") -> tuple[Track, dict[str, Track]]:
    """在同一航线上模拟不同定位噪声和遮挡恢复时长的两种接收模式。"""
    reference = _reference(route)
    t = reference.t
    single = _single_outages(t)
    multi = (((t >= 30) & (t <= 30.25)) | ((t >= 57) & (t < 63))
             | ((t >= 92) & (t < 95)))
    # 两种模式共享随机样本和跳点，变化来自噪声幅度和失锁区间。
    modes = {}
    for mode, missing in (("single", single), ("multi", multi)):
        raw, _ = _observations(reference, seed, SIMULATED_MODE_NOISE_M[mode], missing, single)
        modes[mode] = raw
    return reference, modes


def _ramp(t: np.ndarray, start: float, end: float) -> np.ndarray:
    fraction = np.clip((t - start) / (end - start), 0, 1)
    return fraction**2 * (3 - 2 * fraction)
