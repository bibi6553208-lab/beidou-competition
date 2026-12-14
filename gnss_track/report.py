
"""Write a human-readable metrics table and a four-panel comparison figure."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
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
    if len(limits):
        span = np.ptp(limits, axis=0)
        spatial.set_box_aspect(np.maximum(span, np.max(span) / 4 + 1e-6))
    else:
        plan.text(0.5, 0.5, "No position fixes", ha="center", va="center",
                  transform=plan.transAxes)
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


MODE_NAMES = {"single": "单系统", "multi": "多模融合"}
MODE_COLORS = {"single": "#b66228", "multi": "#008878"}
MODE_SCOPES = {"common": "两模式共同有效", "available": "各阶段可用", "outage": "任一模式原始缺测"}


def write_mode_table(path: Path, rows: list[tuple], threshold_m: float, simulated: bool) -> None:
    """输出两种接收模式的同口径对照表。"""
    source = "仿真定位观测" if simulated else "输入定位 CSV"
    lines = [
        f"# 单系统与多模融合对比 · {source}", "",
        "共同有效组使用两模式所有阶段都有坐标的参考历元。各阶段可用组按各行有效坐标统计。"
        "缺测组使用任一模式原始坐标缺失的参考历元，两模式共用同一分母。", "",
        f"RMSE 和最大误差均使用三维距离，CEP 使用水平径向误差。"
        f"重合度使用水平误差不超过 {threshold_m:g} m 的样本比例。", "",
    ]
    header = ("| 模式 | 处理阶段 | 样本数 | 参考历元数 | 覆盖率 (%) | 三维 RMSE (m) | "
              "最大误差 (m) | CEP50 (m) | CEP95 (m) | 重合度 (%) |")
    for scope, label in MODE_SCOPES.items():
        lines.extend([f"## {label}（{scope}）", "", header, "|" + " --- |" * 10])
        for mode, group, stage, count, total, *metrics in rows:
            if group == scope:
                cells = [MODE_NAMES[mode], STAGE_NAMES[stage], str(count), str(total)]
                cells.extend(f"{value:.2f}" if np.isfinite(value) else "—" for value in metrics)
                lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def plot_modes(
    path: Path, modes: dict[str, dict[str, Track]], reference: Track,
    rows: list[tuple], simulated: bool,
) -> None:
    """绘制共享坐标尺度的轨迹、RTS 误差及三口径 RMSE。"""
    source = "仿真定位观测" if simulated else "输入定位 CSV"
    installed = {font.name for font in font_manager.fontManager.ttflist}
    candidates = ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "PingFang SC")
    family = next((name for name in candidates if name in installed), "DejaVu Sans")
    with matplotlib.rc_context({"font.family": family}):
        figure, axes = plt.subplots(2, 3, figsize=(16, 9), layout="constrained")
        figure.suptitle(f"城市低空物流航迹 · {source}", fontsize=16)
        axes[0, 1].sharex(axes[0, 0])
        axes[0, 1].sharey(axes[0, 0])
        error_axis = axes[0, 2]
        elapsed = reference.t - reference.t[0]
        common_raw = np.logical_and.reduce([stages["raw"].valid for stages in modes.values()])
        _shade_gaps(error_axis, elapsed, common_raw)

        for axis, (mode, stages) in zip(axes[0, :2], modes.items()):
            plotted = {"reference": reference, **stages}
            for stage in ("reference", "raw", "kalman", "rts"):
                _, color, line, width = STYLES[stage]
                east, north = plotted[stage].xyz[:, :2].T
                label = "参考" if stage == "reference" else STAGE_NAMES[stage]
                axis.plot(east, north, color=color, linestyle=line, linewidth=width,
                          marker="." if stage == "raw" else None, markersize=3, label=label)
            axis.set(title=MODE_NAMES[mode], xlabel="东向 (m)", ylabel="北向 (m)",
                     aspect="equal", adjustable="box")
            error = np.linalg.norm(stages["rts"].xyz - reference.xyz, axis=1)
            error_axis.plot(elapsed, error, color=MODE_COLORS[mode], label=MODE_NAMES[mode])

        axes[0, 0].legend(frameon=True, fontsize=9)
        error_axis.set(title="RTS 三维误差 · 灰色为任一模式缺测",
                       xlabel="相对时间 (s)", ylabel="三维误差 (m)")
        error_axis.legend(frameon=False, fontsize=9)

        stages_to_plot = ("raw", "preprocessed", "kalman", "rts")
        rmse = {(mode, scope, stage): row_rmse
                for mode, scope, stage, _, _, _, row_rmse, *_ in rows}
        positions = np.arange(len(stages_to_plot))
        for axis, (scope, label) in zip(axes[1], MODE_SCOPES.items()):
            for offset, mode in zip((-0.19, 0.19), modes):
                values = [rmse[mode, scope, stage] for stage in stages_to_plot]
                axis.bar(positions + offset, values, width=0.35,
                         color=MODE_COLORS[mode], label=MODE_NAMES[mode])
                for x, value in zip(positions + offset, values):
                    if not np.isfinite(value):
                        axis.annotate("—", (x, 0), xytext=(0, 3), textcoords="offset points",
                                      ha="center", color="#526077")
            axis.set_xticks(positions, labels=[STAGE_NAMES[stage] for stage in stages_to_plot])
            axis.set(title=label, ylabel="三维 RMSE (m)")
            axis.set_ylim(bottom=0)
        axes[1, 0].legend(frameon=False, fontsize=9)
        for axis in axes.flat:
            axis.set_axisbelow(True)
            axis.grid(alpha=0.22)
        figure.savefig(path, dpi=150)
        plt.close(figure)
