"""从既有评估 CSV 生成用于技术报告与答辩的高清图表。"""

import argparse
import csv
import json
from io import BytesIO
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
import numpy as np

HERE = Path(__file__).resolve().parent
INK = "#17283d"
MUTED = "#455871"
GRID = "#dde5ed"
GAP = "#e8edf4"
RAW = "#7a889a"
REF = "#26364b"
KF = "#a94f15"
RTS = "#05756a"
REPAIR = "#2f66ae"
SINGLE = "#4866a3"
MULTI = "#05756a"
SCOPES = ("common", "available", "outage")
SCOPE_LABELS = ("共同有效\ncommon", "各阶段可用\navailable", "原始缺测\noutage")
PROFILES = ("baseline", "hdop-4", "hdop-2.5", "hdop-2.5-tuned")
PROFILE_COLORS = ("#586780", "#496ba4", "#05756a", "#a94f15")


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def numbers(rows: list[dict[str, str]], column: str) -> np.ndarray:
    return np.array([float(row[column] or "nan") for row in rows])


def points(rows, stage):
    return np.column_stack([numbers(rows, f"{stage}_{axis}_m")
                            for axis in ("east", "north", "up")])


def matching(rows, **keys):
    return next(row for row in rows if all(row[key] == value for key, value in keys.items()))


def font_name():
    names = {font.name for font in font_manager.fontManager.ttflist}
    for name in ("Microsoft YaHei", "Microsoft YaHei UI", "Noto Sans CJK SC", "SimHei"):
        if name in names:
            return name
    raise ValueError("生成中文图表需要本机具有微软雅黑、思源黑体或黑体。")


def heading(figure, title, context, note, *, tall=False):
    title_y, context_y = (0.96, 0.916) if tall else (0.953, 0.893)
    figure.text(0.075, title_y, title, color=INK, fontsize=19, weight="bold", va="top")
    figure.text(0.075, context_y, context, color=MUTED, fontsize=10.5, va="top")
    figure.text(0.075, 0.032, note, color=MUTED, fontsize=9, va="bottom")


def style(axis, *, full_grid=False):
    axis.set_axisbelow(True)
    axis.grid(axis="both" if full_grid else "y", color=GRID, linewidth=0.7)
    axis.tick_params(length=3, color="#8798af")
    for name, spine in axis.spines.items():
        spine.set_visible(name in ("left", "bottom"))
        spine.set_color("#a1b2c3")


def shade_outages(axis, times, raw):
    missing = np.flatnonzero(~np.isfinite(raw).all(axis=1))
    if not len(missing):
        return
    for group in np.split(missing, np.flatnonzero(np.diff(missing) > 1) + 1):
        left, right = group[0], group[-1]
        start = (times[left - 1] + times[left]) / 2 if left else times[0]
        stop = (times[right] + times[right + 1]) / 2 if right + 1 < len(times) else times[-1]
        axis.axvspan(start, stop, color=GAP, linewidth=0, zorder=0)


def save(figure, out, name):
    figure.savefig(out / f"{name}.png", dpi=300, facecolor="white")
    svg = BytesIO()
    figure.savefig(svg, format="svg", facecolor="white", metadata={"Date": None})
    # Matplotlib 给 SVG 路径行添加尾空格，统一去除以便版本审查。
    lines = svg.getvalue().split(b"\n")
    (out / f"{name}.svg").write_bytes(b"\n".join(line.rstrip(b" \t") for line in lines))
    plt.close(figure)


def trajectory_figure(out, times, tracks, repaired):
    figure, (plan, elevation) = plt.subplots(1, 2, figsize=(12.4, 5.8))
    figure.subplots_adjust(left=0.075, right=0.98, top=0.795, bottom=0.238, wspace=0.28)
    shade_outages(elevation, times, tracks["raw"])
    for stage, label, color, line in (
        ("raw", "原始观测", RAW, None),
        ("reference", "参考轨迹", REF, "--"),
        ("kalman", "Kalman 滤波", KF, "-"),
        ("rts", "RTS 平滑", RTS, "-"),
    ):
        xyz = tracks[stage]
        for axis, x, y in ((plan, xyz[:, 0], xyz[:, 1]), (elevation, times, xyz[:, 2])):
            if line is None:
                axis.scatter(x, y, s=9, color=color, alpha=0.52, linewidths=0, label=label)
            else:
                dash = (0, (2, 3)) if line == "--" else line
                axis.plot(x, y, linestyle=dash, color=color, linewidth=1.65,
                          label=label, zorder=5 if stage == "reference" else 4)
    fills = tracks["preprocessed"][repaired]
    plan.scatter(fills[:, 0], fills[:, 1], c="none", edgecolors=REPAIR, s=20,
                 linewidths=0.9, label="预处理插值点", zorder=6)
    elevation.scatter(times[repaired], fills[:, 2], c="none", edgecolors=REPAIR, s=20,
                      linewidths=0.9, zorder=6)
    plan.set(title="平面航迹", xlabel="东向 E (m)", ylabel="北向 N (m)")
    plan.set_aspect("equal", adjustable="box")
    elevation.set(title="高程时序", xlabel="相对时间 (s)", ylabel="天向 U (m)",
                  xlim=(times[0], times[-1]))
    for axis in (plan, elevation):
        style(axis, full_grid=True)
    handles, labels = plan.get_legend_handles_labels()
    figure.legend(handles + [Patch(facecolor=GAP)], labels + ["原始无观测"],
                  loc="lower center", bbox_to_anchor=(0.52, 0.079), ncol=6,
                  frameon=False, fontsize=9.5)
    heading(figure, "城市楼宇遮挡场景的轨迹还原",
            "默认合成航线 · seed 42 · 481 历元 · 4 Hz",
            f"圆圈标出 {np.count_nonzero(repaired)} 个插值修复历元。平面图东、北方向采用等比例坐标。")
    save(figure, out, "01-core-trajectory")


def bars(axis, groups, series, labels, colors, *, ylabel, decimals=2):
    x = np.arange(len(groups))
    width = 0.72 / len(series)
    for i, (values, label, color) in enumerate(zip(series, labels, colors)):
        offset = (i - (len(series) - 1) / 2) * width
        rects = axis.bar(x + offset, values, width=width * 0.92, color=color, label=label)
        axis.bar_label(rects, labels=[f"{v:.{decimals}f}" for v in values],
                       padding=3, fontsize=9.5, color=INK)
    axis.set_xticks(x, labels=groups)
    axis.set_ylabel(ylabel)
    axis.set_ylim(0, max(max(values) for values in series) * 1.25)
    style(axis)


def error_figure(out, times, tracks, metrics):
    figure = plt.figure(figsize=(12.4, 7.9))
    layout = figure.add_gridspec(2, 2, height_ratios=[1.05, 1])
    figure.subplots_adjust(left=0.075, right=0.98, top=0.843, bottom=0.182, hspace=0.71, wspace=0.26)
    timeline = figure.add_subplot(layout[0, :])
    summary = [figure.add_subplot(layout[1, i]) for i in range(2)]
    shade_outages(timeline, times, tracks["raw"])
    for stage, label, color in (("kalman", "Kalman 滤波", KF), ("rts", "RTS 平滑", RTS)):
        error = np.linalg.norm(tracks[stage] - tracks["reference"], axis=1)
        timeline.plot(times, error, color=color, linewidth=1.8, label=label)
    timeline.set(title="三维误差随时间变化", xlabel="相对时间 (s)", ylabel="三维误差 (m)",
                 xlim=(times[0], times[-1]), ylim=(0, None))
    style(timeline, full_grid=True)
    for axis, key, label in zip(summary, ("rmse_3d_m", "cep95_m"), ("三维 RMSE", "水平 CEP95")):
        estimates = [[float(matching(metrics, comparison=scope, stage=stage)[key])
                      for scope in SCOPES] for stage in ("kalman", "rts")]
        bars(axis, SCOPE_LABELS, estimates, ("Kalman 滤波", "RTS 平滑"), (KF, RTS),
             ylabel="误差 (m)")
        axis.set_title(label)
    handles, labels = timeline.get_legend_handles_labels()
    figure.legend(handles + [Patch(facecolor=GAP)], labels + ["原始无观测"], frameon=False,
                  loc="lower center", bbox_to_anchor=(0.52, 0.064), ncol=3)
    heading(figure, "Kalman 滤波与 RTS 平滑的误差对比",
            "默认合成航线 · seed 42 · 统一参考轨迹",
            "共同有效 399 历元，各阶段可用 481 历元，原始缺测 82 历元。", tall=True)
    save(figure, out, "02-kalman-rts-errors")


def mode_figure(out, circle, eight):
    figure, axes = plt.subplots(1, 2, figsize=(12.4, 5.8), sharey=True)
    figure.subplots_adjust(left=0.075, right=0.98, top=0.785, bottom=0.232, wspace=0.22)
    maximum = 0.0
    for axis, rows, title in zip(axes, (circle, eight), ("圆周航线", "“8”字形航线")):
        estimates = [[float(matching(rows, comparison=scope, mode=mode, stage="rts")["rmse_3d_m"])
                      for scope in SCOPES] for mode in ("single", "multi")]
        bars(axis, SCOPE_LABELS, estimates, ("单系统场景", "多模融合场景"), (SINGLE, MULTI),
             ylabel="RTS 三维 RMSE (m)", decimals=3)
        axis.set_title(title)
        maximum = max(maximum, *(max(values) for values in estimates))
    axes[0].set_ylim(0, maximum * 1.24)
    handles, labels = axes[0].get_legend_handles_labels()
    figure.legend(handles, labels, frameon=False, loc="lower center",
                  bbox_to_anchor=(0.52, 0.075), ncol=2)
    heading(figure, "单系统与多模融合的场景对比",
            "配对合成观测 · seed 42 · 相同参考、滤波参数和比较口径",
            "原始有效定位为单系统 399/481、多模 443/481。原始缺测组使用任一模式缺测的并集（82 历元）。")
    save(figure, out, "03-single-vs-multi")


def quality_figure(out, metrics, counts):
    figure, axes = plt.subplots(1, 3, figsize=(12.8, 5.7), sharey=True)
    figure.subplots_adjust(left=0.075, right=0.985, top=0.784, bottom=0.226, wspace=0.24)
    labels = ("基线", "HDOP≤4", "HDOP≤2.5", "HDOP≤2.5\n另调噪声")
    max_error = 0.0
    for axis, scope, title in zip(
        axes, ("available", "outage", "quality_affected"), ("全程可用", "原始缺测", "质量受影响"),
    ):
        errors = [float(matching(metrics, comparison=scope, profile=profile, stage="rts")["rmse_3d_m"])
                  for profile in PROFILES]
        rects = axis.bar(np.arange(len(errors)), errors, color=PROFILE_COLORS, width=0.65)
        axis.bar_label(rects, labels=[f"{error:.3f}" for error in errors],
                       color=INK, fontsize=9, padding=3)
        axis.set_xticks(np.arange(len(labels)), labels=labels)
        axis.tick_params(axis="x", labelsize=9)
        axis.set_title(title)
        style(axis)
        max_error = max(max_error, *errors)
    axes[0].set_ylabel("RTS 三维 RMSE (m)")
    axes[0].set_ylim(0, max_error * 1.21)
    rejected = " / ".join(matching(counts, profile=name)["quality_rejected"] for name in PROFILES)
    figure.text(0.075, 0.087, f"各候选质量剔除数（从左至右）   {rejected} · 单位为历元",
                color=INK, fontsize=10, va="bottom")
    heading(figure, "质量门限与滤波噪声标定",
            "“8”字形合成遮挡实验 · seed 42 · 四组候选共用观测与参考",
            "全程可用 481 历元，原始缺测 82 历元，质量受影响组使用各候选质量剔除历元的并集（36 历元）。")
    save(figure, out, "04-quality-calibration")


def main():
    parser = argparse.ArgumentParser(description="由既有评估输出归档四幅高清图表")
    parser.add_argument("--data-dir", type=Path, default=HERE.parents[2] / "outputs",
                        help="包含四组已生成评估目录的父目录")
    parser.add_argument("--out", type=Path, default=HERE, help="PNG 和 SVG 输出目录")
    args = parser.parse_args()
    expected = {"demo-seed42": ("simulate", None), "p1-circle-seed42": ("compare-modes", "circle"),
                "p1-figure-eight-seed42": ("compare-modes", "figure-eight"),
                "p1-quality-seed42": (None, "figure-eight")}
    for directory, (mode, route) in expected.items():
        record = json.loads((args.data_dir / directory / "run.json").read_text(encoding="utf-8"))
        if record.get("seed") != 42 or record.get("mode") != mode or record.get("route") != route:
            raise ValueError(f"图表标签要求 seed 42 的匹配运行配置。请检查 {directory}。")

    baseline, circle, eight, cal = [args.data_dir / directory for directory in expected]
    records = read_csv(baseline / "trajectories.csv")
    times = numbers(records, "time_s")
    tracks = {stage: points(records, stage)
              for stage in ("raw", "preprocessed", "kalman", "rts", "reference")}
    repaired = numbers(records, "interpolated") == 1
    base_metrics, circle_metrics, eight_metrics, cal_metrics = (
        read_csv(path / "metrics.csv") for path in (baseline, circle, eight, cal)
    )
    counts = read_csv(cal / "summary.csv")
    plt.rcParams.update({
        "font.family": font_name(), "font.size": 10.5, "text.color": INK,
        "axes.titlecolor": INK, "axes.labelcolor": MUTED, "xtick.color": MUTED,
        "ytick.color": MUTED, "axes.titlesize": 12, "axes.titleweight": "bold",
        "axes.unicode_minus": False, "svg.fonttype": "path", "svg.hashsalt": "beidou-report",
    })
    args.out.mkdir(parents=True, exist_ok=True)
    trajectory_figure(args.out, times, tracks, repaired)
    error_figure(args.out, times, tracks, base_metrics)
    mode_figure(args.out, circle_metrics, eight_metrics)
    quality_figure(args.out, cal_metrics, counts)
    print(f"已输出 4 幅 PNG 和 SVG 图表。{args.out.resolve()}")


if __name__ == "__main__":
    main()
