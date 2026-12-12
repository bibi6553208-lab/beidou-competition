"""按接收机质量字段筛选可用于轨迹重建的三维定位。"""

from dataclasses import dataclass
import numpy as np


@dataclass(frozen=True)
class QualityGate:
    allowed_fix_quality: list[int] | None = None
    min_satellites_used: int | None = None
    max_hdop: float | None = None
    max_vdop: float | None = None
    min_snr_dbhz: float | None = None
    missing_quality: str = "keep"

    def __post_init__(self):
        if self.missing_quality not in ("keep", "reject"):
            raise ValueError("missing_quality 须为 keep 或 reject。")
        allowed = self.allowed_fix_quality
        if allowed is not None and (
            not isinstance(allowed, list) or not allowed
            or any(type(value) is not int or value <= 0 for value in allowed)
        ):
            raise ValueError("allowed_fix_quality 须为非空的正整数列表。")
        count = self.min_satellites_used
        if count is not None and (type(count) is not int or count < 0):
            raise ValueError("min_satellites_used 须为非负整数。")
        for name in ("max_hdop", "max_vdop", "min_snr_dbhz"):
            value = getattr(self, name)
            if value is not None and (
                type(value) not in (float, int) or not 0 <= value < float("inf")
            ):
                raise ValueError(f"{name} 须为有限的非负数。")

    @property
    def enabled(self) -> bool:
        return any(limit is not None for _, limit, _ in self._rules())

    def _rules(self):
        return (
            ("fix_quality", self.allowed_fix_quality, np.isin),
            ("satellites_used", self.min_satellites_used, np.greater_equal),
            ("hdop", self.max_hdop, np.less_equal),
            ("vdop", self.max_vdop, np.less_equal),
            ("snr_mean_dbhz", self.min_snr_dbhz, np.greater_equal),
        )

    def assess(
        self, observed: np.ndarray, quality: dict[str, np.ndarray],
    ) -> tuple[np.ndarray, np.ndarray]:
        """返回质量剔除掩码和至少一个启用质量字段未知的观测掩码。"""
        rejected = np.zeros_like(observed)
        unknown = np.zeros_like(observed)
        for field, limit, accepts in self._rules():
            if limit is None:
                continue
            if field not in quality:
                raise ValueError(f"观测 CSV 缺少启用门限所需的质量列 {field}。")
            values = quality[field]
            known = np.isfinite(values)
            rejected |= observed & known & ~accepts(values, limit)
            unknown |= observed & ~known
        if self.missing_quality == "reject":
            rejected |= unknown
        return rejected, unknown
