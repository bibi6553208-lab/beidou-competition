
"""Write a human-readable metrics table and a four-panel comparison figure."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator
import numpy as np

from .track import Track

STYLES = {
    "reference": ("Reference", "#182538", "-", 2.3),
    "raw": ("Raw observations", "#8a95a3", "", 1),
    "kalman": ("Kalman filter", "#d16a2f", "--", 1.7),
    "rts": ("RTS smoother", "#008878", "-", 1.9),
}
SCOPE_NAMES = {
    "common": "相同时间点",
    "available": "各阶段可用时间点",
    "outage": "原始无观测时间点",
}
STAGE_NAMES = {
    "raw": "原始观测",
    "preprocessed": "预处理",
    "kalman": "Kalman 滤波",
    "rts": "RTS 平滑",
}


def write_table(path: Path, rows: list[tuple], threshold_m: float) -> None:
    lines = [
        "# 轨迹评估", "",
        f"重合度为水平误差 ≤ {threshold_m:g} m 的样本比例。"
        "RMSE 与最大误差为三维距离，CEP 为水平径向误差百分位。"
        "空值用 — 显示。", "",
    ]
    headers = (
        "| 处理阶段 | 样本数 | 有参考值的历元数 | 覆盖率 (%) | "
        "RMSE (m) | 最大误差 (m) | CEP50 (m) | CEP95 (m) | 重合度 (%) |"
    )
    for scope, name in SCOPE_NAMES.items():
        lines.extend((f"## {name}", "", headers, "|" + " --- |" * 9))
        for _, stage, count, total, *values in (row for row in rows if row[0] == scope):
            cells = [STAGE_NAMES[stage], str(count), str(total)]
            cells.extend(f"{value:.2f}" if np.isfinite(value) else "—" for value in values)
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def _shade_gaps(axis, t: np.ndarray, valid: np.ndarray) -> None:
    missing = np.flatnonzero(~valid)
    for gap in np.split(missing, np.where(np.diff(missing) > 1)[0] + 1):
        if len(gap):
            left, right = gap[[0, -1]]
            start = (t[max(left - 1, 0)] + t[left]) / 2
            end = (t[min(right + 1, len(t) - 1)] + t[right]) / 2
            axis.axvspan(start, end, color="#e4e9ef", alpha=0.8, zorder=0)


def plot_comparison(
    path: Path,
    stages: dict[str, Track],
    reference: Track | None,
    aligned_reference: Track | None,
    threshold_m: float,
) -> None:
    raw = stages["raw"]
    t0 = raw.t[0]
    series = {name: stages[name] for name in ("raw", "kalman", "rts")}
    if reference is not None:
        series = {"reference": reference, **series}

    figure = plt.figure(figsize=(13, 9), layout="constrained")
    grid = figure.add_gridspec(2, 2)
    plan = figure.add_subplot(grid[0, 0])
    spatial = figure.add_subplot(grid[0, 1], projection="3d")
    altitude = figure.add_subplot(grid[1, 0])
    detail = figure.add_subplot(grid[1, 1], sharex=altitude)
    handles = []
    for key, track in series.items():
        label, color, line, width = STYLES[key]
        east, north, up = track.xyz.T
        style = dict(color=color, linestyle=line, linewidth=width, label=label)
        if key == "raw":
            style.update(marker=".", markersize=3, alpha=0.55)
        handles.extend(plan.plot(east, north, **style))
        spatial.plot(east, north, up, **style)
        altitude.plot(track.t - t0, up, **style)
        if aligned_reference is not None and key != "reference":
            error = np.linalg.norm((track.xyz - aligned_reference.xyz)[:, :2], axis=1)
            detail.plot(track.t - t0, error, **style)

    plan.set(title="Horizontal trajectory", xlabel="East (m)", ylabel="North (m)")
    plan.set_aspect("equal", adjustable="datalim")
    spatial.set(title="Three-dimensional trajectory",
                xlabel="East (m)", ylabel="North (m)", zlabel="Up (m)")
    limits = np.concatenate([track.xyz[track.valid] for track in series.values()])
    span = np.ptp(limits, axis=0)
    spatial.set_box_aspect(np.maximum(span, np.max(span) / 4 + 1e-6))
    spatial.xaxis.set_major_locator(MaxNLocator(5))
    spatial.yaxis.set_major_locator(MaxNLocator(5))
    spatial.zaxis.set_major_locator(MaxNLocator(4))
    altitude.set(title="Vertical profile", xlabel="Elapsed time (s)", ylabel="Up (m)")
    if aligned_reference is not None:
        detail.axhline(threshold_m, color="#465b71", linestyle=":", linewidth=1.2)
        detail.set_yscale("symlog", linthresh=threshold_m, linscale=1.5)
        detail.set(title=f"Horizontal error · overlap limit {threshold_m:g} m",
                   xlabel="Elapsed time (s)", ylabel="Error (m, symmetric log scale)",
                   ylim=(0, None))
    else:
        detail.step(raw.t - t0, raw.valid.astype(int), where="mid", color="#465b71")
        detail.set(title="Observation availability", xlabel="Elapsed time (s)",
                   yticks=[0, 1], yticklabels=["Missing", "Observed"], ylim=(-0.2, 1.2))
    for axis in (altitude, detail):
        _shade_gaps(axis, raw.t - t0, raw.valid)
    for axis in (plan, altitude, detail):
        axis.grid(alpha=0.23)
        axis.set_axisbelow(True)

    figure.legend(handles=handles, loc="outside upper center", ncols=len(handles), frameon=False)
    figure.savefig(path, dpi=160)
    plt.close(figure)
