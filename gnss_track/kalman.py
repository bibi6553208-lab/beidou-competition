
"""Constant-velocity Kalman filter and Rauch-Tung-Striebel smoother."""

import numpy as np

from .track import Track

POSITION = np.eye(6)[:3]
IDENTITY = np.eye(6)


def _motion(dt: float, acceleration_psd: float) -> tuple[np.ndarray, np.ndarray]:
    # State order is E, N, U, vE, vN, vU. Integrate continuous white acceleration.
    transition = IDENTITY.copy()
    transition[:3, 3:] = np.eye(3) * dt
    covariance = acceleration_psd * np.kron(
        [[dt**3 / 3, dt**2 / 2], [dt**2 / 2, dt]], np.eye(3)
    )
    return transition, covariance


def _symmetric(matrix: np.ndarray) -> np.ndarray:
    return (matrix + matrix.T) / 2


def filter_and_smooth(
    track: Track,
    trusted: np.ndarray,
    noise_h_m: float,
    noise_v_m: float,
    acceleration_psd: float,
    initial_velocity_sigma_mps: float,
) -> tuple[Track, Track]:
    """Update only with direct fixes and use RTS to revise predictions using later fixes."""
    anchors = np.flatnonzero(trusted)
    if not len(anchors):
        raise ValueError("No usable position fix is available after preprocessing.")
    first = anchors[0]
    count = len(track.t)
    updated = np.full((count, 6), np.nan)
    predicted = np.full_like(updated, np.nan)
    updated_cov = np.empty((count, 6, 6))
    predicted_cov = np.empty_like(updated_cov)
    transitions = np.empty_like(updated_cov)
    measurement_cov = np.diag(np.square([noise_h_m, noise_h_m, noise_v_m]))

    updated[first] = np.r_[track.xyz[first], np.zeros(3)]
    updated_cov[first] = np.diag(
        np.r_[np.diag(measurement_cov), np.full(3, initial_velocity_sigma_mps**2)]
    )
    for i in range(first + 1, count):
        dt = track.t[i] - track.t[i - 1]
        transition, process_cov = _motion(dt, acceleration_psd)
        transitions[i] = transition
        predicted[i] = transition @ updated[i - 1]
        predicted_cov[i] = _symmetric(transition @ updated_cov[i - 1] @ transition.T
                                      + process_cov)
        predicted_position = predicted[i, :3]
        p = predicted_cov[i]
        if trusted[i]:
            cross_cov = p @ POSITION.T
            innovation_cov = POSITION @ cross_cov + measurement_cov
            gain = np.linalg.solve(innovation_cov, cross_cov.T).T
            updated[i] = predicted[i] + gain @ (track.xyz[i] - predicted_position)
            # Joseph form preserves symmetry and positive semidefiniteness numerically.
            residual = IDENTITY - gain @ POSITION
            updated_cov[i] = _symmetric(
                residual @ p @ residual.T + gain @ measurement_cov @ gain.T
            )
        else:
            updated[i] = predicted[i]
            updated_cov[i] = p

    # The state recursion needs forward-pass covariances only.
    smoothed = updated.copy()
    for i in range(count - 2, first - 1, -1):
        cross_cov = updated_cov[i] @ transitions[i + 1].T
        gain = np.linalg.solve(predicted_cov[i + 1], cross_cov.T).T
        smoothed[i] = updated[i] + gain @ (smoothed[i + 1] - predicted[i + 1])

    return Track(track.t, updated[:, :3]), Track(track.t, smoothed[:, :3])
