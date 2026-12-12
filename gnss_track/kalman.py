"""线性常速度 Kalman 滤波与 Rauch-Tung-Striebel 平滑。"""

import numpy as np

from .track import Track

POSITION = np.eye(6)[:3]
IDENTITY = np.eye(6)


def _motion(dt: float, acceleration_psd: float) -> tuple[np.ndarray, np.ndarray]:
    # 状态依次为 E、N、U 和三轴速度，过程噪声由白噪声加速度积分得到。
    transition = IDENTITY.copy()
    transition[:3, 3:] = np.eye(3) * dt
    covariance = acceleration_psd * np.kron(
        [[dt**3 / 3, dt**2 / 2], [dt**2 / 2, dt]], np.eye(3)
    )
    return transition, covariance


def _symmetric(matrix: np.ndarray) -> np.ndarray:
    return (matrix + matrix.T) / 2


class KalmanCV:
    """串流与批处理共用的线性常速度滤波器。"""

    def __init__(self, noise_h_m: float, noise_v_m: float, acceleration_psd: float,
                 initial_velocity_sigma_mps: float):
        self.measurement_cov = np.diag(np.square([noise_h_m, noise_h_m, noise_v_m]))
        self.acceleration_psd = acceleration_psd
        self.initial_velocity_sigma_mps = initial_velocity_sigma_mps
        self.state = None
        self.covariance = None
        self.time_s = None

    def initialize(self, time_s: float, observation: np.ndarray) -> None:
        self.time_s = time_s
        self.state = np.r_[observation, np.zeros(3)]
        self.covariance = np.diag(
            np.r_[np.diag(self.measurement_cov),
                  np.full(3, self.initial_velocity_sigma_mps**2)]
        )

    def advance(self, time_s: float, observation: np.ndarray | None):
        """更新位置和协方差，并返回离线回推需要的一步预测。"""
        if self.state is None or self.time_s is None:
            raise ValueError("Kalman 滤波需要首个可信观测来初始化。")
        dt = time_s - self.time_s
        if not dt > 0:
            raise ValueError("Kalman 历元须按时间递增。")
        transition, process_cov = _motion(dt, self.acceleration_psd)
        predicted = transition @ self.state
        prior = _symmetric(transition @ self.covariance @ transition.T + process_cov)
        self.time_s = time_s
        if observation is None:
            self.state, self.covariance = predicted, prior
        else:
            cross_cov = prior @ POSITION.T
            innovation_cov = POSITION @ cross_cov + self.measurement_cov
            gain = np.linalg.solve(innovation_cov, cross_cov.T).T
            self.state = predicted + gain @ (observation - predicted[:3])
            # Joseph 形式缓解数值误差对协方差的影响。
            residual = IDENTITY - gain @ POSITION
            self.covariance = _symmetric(
                residual @ prior @ residual.T + gain @ self.measurement_cov @ gain.T
            )
        return predicted, prior, transition

    def observe(self, time_s: float, observation: np.ndarray | None) -> np.ndarray:
        """推进在线滤波，首个可信定位前保持缺测。"""
        if self.state is None:
            if observation is None:
                return np.full(3, np.nan)
            self.initialize(time_s, observation)
        else:
            self.advance(time_s, observation)
        return self.state[:3]


def filter_and_smooth(
    track: Track,
    trusted: np.ndarray,
    noise_h_m: float,
    noise_v_m: float,
    acceleration_psd: float,
    initial_velocity_sigma_mps: float,
) -> tuple[Track, Track]:
    """仅用可信实测更新滤波，再通过 RTS 利用后续观测修正历史轨迹。"""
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
    forward = KalmanCV(noise_h_m, noise_v_m, acceleration_psd, initial_velocity_sigma_mps)
    forward.initialize(track.t[first], track.xyz[first])
    updated[first], updated_cov[first] = forward.state, forward.covariance
    for i in range(first + 1, count):
        observation = track.xyz[i] if trusted[i] else None
        predicted[i], predicted_cov[i], transitions[i] = forward.advance(track.t[i], observation)
        updated[i], updated_cov[i] = forward.state, forward.covariance

    smoothed = updated.copy()
    for i in range(count - 2, first - 1, -1):
        cross_cov = updated_cov[i] @ transitions[i + 1].T
        gain = np.linalg.solve(predicted_cov[i + 1], cross_cov.T).T
        smoothed[i] = updated[i] + gain @ (smoothed[i + 1] - predicted[i + 1])

    return Track(track.t, updated[:, :3]), Track(track.t, smoothed[:, :3])
