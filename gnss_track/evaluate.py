
"""Timestamp alignment and error metrics for equal and stage-specific sample sets."""

import numpy as np

from .track import Track

METRIC_COLUMNS = (
    "comparison", "stage", "samples", "reference_epochs", "coverage_pct",
    "rmse_3d_m", "max_3d_m", "cep50_m", "cep95_m", "overlap_pct",
)


def align_reference(reference: Track, t: np.ndarray, max_span_s: float) -> Track:
    """Interpolate within adjacent valid reference fixes on the comparison timeline."""
    target = np.full((len(t), 3), np.nan)
    right = np.searchsorted(reference.t, t)
    # The tolerance absorbs floating-point rounding near exact timestamp matches.
    nearest_right = np.minimum(right, len(reference.t) - 1)
    nearest_left = np.maximum(right - 1, 0)
    right_distance = np.abs(reference.t[nearest_right] - t)
    left_distance = np.abs(reference.t[nearest_left] - t)
    nearest = np.where(right_distance <= left_distance, nearest_right, nearest_left)
    exact = np.abs(reference.t[nearest] - t) <= 1e-6
    target[exact] = reference.xyz[nearest[exact]]

    rows = np.flatnonzero(~exact & (right > 0) & (right < len(reference.t)))
    after = right[rows]
    before = after - 1
    span = reference.t[after] - reference.t[before]
    keep = (span <= max_span_s) & reference.valid[before] & reference.valid[after]
    weight = ((t[rows[keep]] - reference.t[before[keep]]) / span[keep])[:, None]
    target[rows[keep]] = reference.xyz[before[keep]] + weight * (
        reference.xyz[after[keep]] - reference.xyz[before[keep]]
    )
    return Track(t, target)


def _scope_masks(
    known: np.ndarray, common: np.ndarray, outage: np.ndarray,
) -> tuple[tuple[str, np.ndarray, np.ndarray], ...]:
    return (
        ("common", known & common, known),
        ("available", known, known),
        ("outage", known & outage, known & outage),
    )


def compare(
    reference: Track, stages: dict[str, Track], threshold_m: float
) -> list[tuple]:
    """在同一接收模式下统计各阶段的精度与覆盖率。"""
    common = np.logical_and.reduce([track.valid for track in stages.values()])
    scopes = _scope_masks(reference.valid, common, ~stages["raw"].valid)
    return _score(reference, stages, threshold_m, scopes)


def compare_modes(
    reference: Track, modes: dict[str, dict[str, Track]], threshold_m: float,
    *, quality_affected: np.ndarray | None = None,
) -> list[tuple]:
    """用统一参考历元评估各模式，遮挡口径使用所有原始缺测的并集。"""
    tracks = [track for stages in modes.values() for track in stages.values()]
    if any(not np.array_equal(track.t, reference.t) for track in tracks):
        raise ValueError("接收模式和参考轨迹必须使用同一评估时间轴。")
    common = np.logical_and.reduce([track.valid for track in tracks])
    outage = np.logical_or.reduce([~stages["raw"].valid for stages in modes.values()])
    scopes = _scope_masks(reference.valid, common, outage)
    if quality_affected is not None:
        affected = reference.valid & quality_affected
        scopes += (("quality_affected", affected, affected),)
    return [(mode, *row) for mode, stages in modes.items()
            for row in _score(reference, stages, threshold_m, scopes)]


def _score(
    reference: Track, stages: dict[str, Track], threshold_m: float,
    scopes: tuple[tuple[str, np.ndarray, np.ndarray], ...],
) -> list[tuple]:
    rows = []
    for label, candidates, scope in scopes:
        total = np.count_nonzero(scope)
        for stage, track in stages.items():
            selected = candidates & track.valid
            count = np.count_nonzero(selected)
            coverage = 100 * count / total if total else np.nan
            values = (np.nan,) * 5
            if count:
                error = track.xyz[selected] - reference.xyz[selected]
                radial_3d = np.linalg.norm(error, axis=1)
                horizontal = np.linalg.norm(error[:, :2], axis=1)
                cep50, cep95 = np.percentile(horizontal, [50, 95])
                values = (
                    np.sqrt(np.mean(radial_3d**2)), np.max(radial_3d), cep50, cep95,
                    100 * np.mean(horizontal <= threshold_m),
                )
            rows.append((label, stage, count, total, coverage, *values))
    return rows
