
"""Seeded simulation of a turning, climbing and descending flight."""

import numpy as np

from .track import Track


def simulate(seed: int) -> tuple[Track, Track, np.ndarray]:
    """Return reference, noisy observations, and labels used to verify the simulation."""
    rng = np.random.default_rng(seed)
    t = np.arange(481) * 0.25
    midpoint = (t[:-1] + t[1:]) / 2

    # A straight leg, one left turn, a second straight leg, then a right turn.
    heading = np.deg2rad(
        95 * np.clip((midpoint - 20) / 16, 0, 1)
        - 125 * np.clip((midpoint - 64) / 22, 0, 1)
    )
    speed = 8 + 0.8 * np.sin(midpoint / 13)
    horizontal = np.column_stack((np.cos(heading), np.sin(heading))) * speed[:, None]
    en = np.vstack(([0, 0], np.cumsum(horizontal * np.diff(t)[:, None], axis=0)))
    up = (
        25
        + 45 * _ramp(t, start=7, end=42)
        - 34 * _ramp(t, start=73, end=108)
    )
    reference = Track(t, np.column_stack((en, up)))
    xyz = reference.xyz + rng.normal(scale=[2.2, 2.2, 3.5], size=reference.xyz.shape)

    # Both short and long gaps, including one on a turn and one while descending.
    missing = ((t >= 29) & (t <= 30.25)) | ((t >= 54) & (t < 66))
    missing |= (t >= 90) & (t < 97)
    usable = np.flatnonzero(~missing & (t > 3) & (t < 117))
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
    return reference, Track(t, xyz), labels


def _ramp(t: np.ndarray, start: float, end: float) -> np.ndarray:
    fraction = np.clip((t - start) / (end - start), 0, 1)
    return fraction**2 * (3 - 2 * fraction)
