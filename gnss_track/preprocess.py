
"""Identify isolated jumps and repair bounded internal gaps."""

from dataclasses import dataclass

import numpy as np

from .track import Track


@dataclass(frozen=True)
class Preprocessed:
    track: Track
    trusted: np.ndarray
    rejected: np.ndarray


def preprocess(
    observations: Track,
    jump_threshold_m: float,
    neighbor_window_s: float,
    max_accel_mps2: float,
    max_interp_span_s: float,
    *, quality_rejected: np.ndarray | None = None,
) -> Preprocessed:
    t, xyz = observations.t, observations.xyz
    usable = observations.valid
    if quality_rejected is not None:
        usable &= ~quality_rejected
    observed = np.flatnonzero(usable)
    rejected = np.zeros(len(t), dtype=bool)

    for j, index in enumerate(observed):
        left = observed[max(0, j - 3):j]
        right = observed[j + 1:j + 4]
        left = left[t[index] - t[left] <= neighbor_window_s]
        right = right[t[right] - t[index] <= neighbor_window_s]
        if len(left) < 2 or len(right) < 2:
            continue
        dl = t[index] - t[left, None]
        dr = t[right] - t[index]
        fraction = (dl / (dl + dr))[..., None]
        bridge = xyz[left, None] + fraction * (xyz[right] - xyz[left, None])
        # The interpolation bias for bounded acceleration is at most a*dl*dr/2.
        allowance = max_accel_mps2 * dl * dr / 2
        deviation = np.linalg.norm(xyz[index] - bridge, axis=2)
        rejected[index] = np.median(deviation - allowance) > jump_threshold_m

    trusted = usable & ~rejected
    repaired = np.full_like(xyz, np.nan)
    repaired[trusted] = xyz[trusted]
    anchors = np.flatnonzero(trusted)
    for left, right in zip(anchors[:-1], anchors[1:]):
        span = t[right] - t[left]
        if right > left + 1 and span <= max_interp_span_s:
            missing = slice(left + 1, right)
            fraction = ((t[missing] - t[left]) / span)[:, None]
            repaired[missing] = xyz[left] + fraction * (xyz[right] - xyz[left])

    return Preprocessed(Track(t, repaired), trusted, rejected)
