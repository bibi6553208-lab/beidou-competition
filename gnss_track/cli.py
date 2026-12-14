
"""Command-line entry points for simulated and recorded GNSS trajectories."""

import argparse
from dataclasses import asdict
from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .calibration import CalibrationProfile, demo_profiles, read_profiles, simulate_quality
from .evaluate import METRIC_COLUMNS, align_reference, compare, compare_modes
from .kalman import filter_and_smooth
from .nmea import NMEA_COLUMNS, read_nmea
from .preprocess import Preprocessed, preprocess
from .quality import QualityGate
from .report import plot_comparison, plot_modes, write_mode_table, write_table
from .simulate import ROUTES, SIMULATED_MODE_NOISE_M, simulate, simulate_modes
from .track import ENU_COLUMNS, WGS84_COLUMNS, Track, insert_missing_epochs, read_track, to_enu
from .track import read_track_with_quality, write_csv, write_track


PARAMETERS = (
    ("jump-threshold-m", 18.0, "largest expected jump residual after motion allowance"),
    ("neighbor-window-s", 2.0, "maximum distance in time to outlier detection neighbors"),
    ("max-accel-mps2", 5.0, "motion allowance used in outlier detection"),
    ("max-interp-span-s", 2.0, "largest anchor-to-anchor span eligible for interpolation"),
    ("noise-h-m", 2.2, "horizontal measurement standard deviation per axis"),
    ("noise-v-m", 3.5, "vertical measurement standard deviation"),
    ("acceleration-psd", 0.75, "white acceleration process noise intensity in m²/s³"),
    ("initial-velocity-sigma-mps", 12.0, "initial velocity standard deviation per axis"),
    ("overlap-m", 5.0, "horizontal distance threshold for overlap"),
    ("reference-max-span-s", 5.0, "largest reference interpolation span"),
)


def _finite(value: str) -> float:
    result = float(value)
    if not np.isfinite(result):
        raise argparse.ArgumentTypeError("expected a finite number")
    return result


def _positive(value: str) -> float:
    result = _finite(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("expected a positive number")
    return result


def _input_options(command: argparse.ArgumentParser, *, required: bool) -> None:
    command.add_argument("--observations", type=Path, required=required, help="定位观测 CSV")
    command.add_argument("--reference", type=Path, help="评估用参考 CSV")
    command.add_argument("--coordinates", choices=("enu", "wgs84"), default="enu",
                         help="输入坐标格式")
    command.add_argument("--origin", type=_finite, nargs=3, metavar=("LAT", "LON", "ALT"),
                         help="局部 ENU 原点的 WGS84 经纬度和椭球高")
    command.add_argument("--grid-step-s", type=_positive, help="用于补入缺失历元的名义采样间隔")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Offline GNSS trajectory reconstruction.")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("simulate", help="generate and evaluate a reproducible flight")
    demo.add_argument("--seed", type=int, default=42)
    demo.add_argument("--route", choices=ROUTES, default="default", help="航线预设")
    data = commands.add_parser("process", help="reconstruct observations from CSV files")
    _input_options(data, required=True)
    data.add_argument("--allowed-fix-quality", nargs="+", type=int, help="可接受的 GGA 定位质量代码")
    data.add_argument("--min-satellites-used", type=int, help="最少使用卫星数")
    data.add_argument("--max-hdop", type=_finite, help="HDOP 上限")
    data.add_argument("--max-vdop", type=_finite, help="VDOP 上限")
    data.add_argument("--min-snr-dbhz", type=_finite, help="平均 SNR 下限")
    data.add_argument("--missing-quality", choices=("keep", "reject"), default="keep",
                      help="启用门限的质量值未知时保留或剔除该观测")
    calibration = commands.add_parser("calibrate", help="在统一观测和真值上比较质量及滤波参数")
    _input_options(calibration, required=False)
    calibration.add_argument("--seed", type=int, default=42, help="合成遮挡场景的随机种子")
    calibration.add_argument("--profiles", type=Path, help="候选参数配置 JSON")
    monitor = commands.add_parser("monitor", help="打开低空物流航迹监管桌面原型")
    input_source = monitor.add_mutually_exclusive_group()
    input_source.add_argument("--nmea", type=Path, help="启动后回放指定 NMEA 日志")
    input_source.add_argument("--port", help="启动后打开指定 Windows COM 串口")
    monitor.add_argument("--baudrate", type=int, default=9600, help="串口波特率")
    monitor.add_argument("--replay-speed", type=_positive, default=1.0, help="日志回放倍速")
    monitor.add_argument("--reference", type=Path, help="用于离线精度评估的参考 CSV")
    monitor.add_argument("--reference-coordinates", choices=("enu", "wgs84"), default="wgs84",
                         help="参考 CSV 坐标格式")
    monitor.add_argument("--grid-step-s", type=_positive, help="用于补入缺失历元的名义采样间隔")
    monitor.add_argument("--loss-timeout-s", type=_positive, default=3.0, help="串口静默告警秒数")
    monitor.add_argument("--max-hdop", type=_positive, help="启用 HDOP 筛选门限")
    converter = commands.add_parser("convert-nmea", help="将 NMEA-0183 日志转换为 WGS84 CSV")
    converter.add_argument("--input", type=Path, required=True, help="接收机 NMEA 日志")
    converter.add_argument("--out", type=Path, required=True, help="输出 CSV 路径")
    converter.add_argument("--date", type=date.fromisoformat,
                           help="无 RMC 日期时，指定首历元 UTC 日期（YYYY-MM-DD）")
    modes = commands.add_parser("compare-modes", help="对比单系统和多模融合的轨迹精度")
    modes.add_argument("--seed", type=int, default=42, help="模拟随机种子")
    modes.add_argument("--route", choices=ROUTES, default="default", help="模拟航线预设")
    modes.add_argument("--single", type=Path, help="单系统定位 CSV")
    modes.add_argument("--multi", type=Path, help="多模融合定位 CSV")
    modes.add_argument("--reference", type=Path, help="两模式共用的参考 CSV")
    modes.add_argument("--coordinates", choices=("enu", "wgs84"), default="enu",
                       help="输入 CSV 坐标格式")
    field = commands.add_parser("fill-field-report", help="从 NMEA 生成现场指标并回填两份 Markdown")
    field.add_argument("--nmea", type=Path, required=True, help="现场接收机原始 NMEA 日志")
    field.add_argument("--run-id", required=True, help="唯一航段编号，仅用字母、数字、连字符和下划线")
    field.add_argument("--scene", required=True, choices=("开阔", "半遮挡", "重遮挡"))
    field.add_argument("--mode", required=True, choices=("单模", "多模"))
    field.add_argument("--reference", type=Path, help="同时间基准的独立参考轨迹 CSV")
    field.add_argument("--reference-coordinates", choices=("enu", "wgs84"), default="wgs84")
    field.add_argument("--origin", type=_finite, nargs=3, metavar=("LAT", "LON", "ALT"),
                       help="局部 ENU 原点经纬度和椭球高，参考使用 ENU 时必填")
    field.add_argument("--date", type=date.fromisoformat, help="无 RMC 日期时指定首历元 UTC 日期")
    field.add_argument("--grid-step-s", type=_positive, help="用于补入缺失历元的名义采样间隔")
    field.add_argument("--cpu-pct", type=_finite, help="现场测得的进程 CPU 占用百分比（0–100）")
    field.add_argument("--memory-mib", type=_finite, help="现场测得的进程工作集（MiB）")
    field.add_argument("--peak-memory-mib", type=_finite, help="现场测得的峰值工作集（MiB）")
    field.add_argument("--first-fix-s", type=_finite, help="现场计时的首定位耗时（s）")
    field.add_argument("--convergence-s", type=_finite, help="按现场判据测得的收敛耗时（s）")
    field.add_argument("--reacquisition-s", type=_finite, help="遮挡解除至有效三维定位的实测耗时（s）")
    field.add_argument("--measurement-notes", help="测量条件、方法、阈值和备注")
    field.add_argument("--docs-dir", type=Path, default=Path("docs/report"), help="两份 Markdown 所在目录")
    field.add_argument("--preview", action="store_true", help="仅在输出目录生成回填副本")
    for command in (demo, data, modes, calibration, field):
        command.add_argument("--out", type=Path, help="new folder for completed results")
        for flag, default, help_text in PARAMETERS:
            command.add_argument(f"--{flag}", type=_positive, default=default,
                                 help=f"{help_text} (default: %(default)g)")
    return parser


def _reconstruct(
    raw: Track, args: argparse.Namespace, *, allow_empty: bool = False,
    quality_rejected: np.ndarray | None = None,
) -> tuple[Preprocessed, dict[str, Track]]:
    """运行统一的预处理、线性常速度 Kalman 与离线 RTS 链路。"""
    clean = preprocess(raw, args.jump_threshold_m, args.neighbor_window_s,
                       args.max_accel_mps2, args.max_interp_span_s,
                       quality_rejected=quality_rejected)
    if allow_empty and not clean.trusted.any():
        filtered = smooth = clean.track
    else:
        filtered, smooth = filter_and_smooth(
            clean.track, clean.trusted, args.noise_h_m, args.noise_v_m,
            args.acceleration_psd, args.initial_velocity_sigma_mps,
        )
    return clean, {"raw": raw, "preprocessed": clean.track, "kalman": filtered, "rts": smooth}


def _write_trajectory(
    path: Path, clean: Preprocessed, stages: dict[str, Track], aligned: Track | None,
    *, quality: dict[str, np.ndarray] | None = None, quality_rejected: np.ndarray | None = None,
) -> None:
    raw = stages["raw"]
    source = np.where(clean.trusted, "measured", np.where(clean.rejected, "outlier", "missing"))
    if quality_rejected is not None:
        source = np.where(quality_rejected, "quality_rejected", source)
    repaired = clean.track.valid & ~clean.trusted
    names = ["time_s", "observation_status", "interpolated"]
    values = [raw.t, source, repaired.astype(int)]
    for stage, track in stages.items():
        names.extend(f"{stage}_{column}" for column in ENU_COLUMNS)
        values.extend(track.xyz.T)
    if aligned is not None:
        names.extend(f"reference_{column}" for column in ENU_COLUMNS)
        values.extend(aligned.xyz.T)
    if quality:
        names.extend(quality)
        values.extend(quality.values())
    write_csv(path, names, zip(*values))


def _settings(args: argparse.Namespace) -> dict[str, float]:
    names = [flag.replace("-", "_") for flag, _, _ in PARAMETERS]
    return {name: getattr(args, name) for name in names}


def _load_observations(
    args: argparse.Namespace, *, with_quality: bool, allow_empty: bool = False,
    reference_coordinates: str | None = None,
):
    """加载观测和参考，在补历元时保持质量值与原始时间戳一一对应。"""
    columns = WGS84_COLUMNS if args.coordinates == "wgs84" else ENU_COLUMNS
    ref_coordinates = reference_coordinates or args.coordinates
    ref_columns = WGS84_COLUMNS if ref_coordinates == "wgs84" else ENU_COLUMNS
    if with_quality:
        raw, quality = read_track_with_quality(args.observations, columns)
    else:
        raw, quality = read_track(args.observations, columns), {}
    reference = read_track(args.reference, ref_columns) if args.reference else None
    if not allow_empty and not raw.valid.any():
        raise ValueError("Observation CSV contains no valid position fixes.")
    origin = None
    if args.coordinates == "wgs84":
        if reference is not None and ref_coordinates == "enu" and args.origin is None:
            raise ValueError("使用 ENU 参考时须用 --origin 指定与参考一致的 WGS84 原点。")
        if args.origin is not None:
            origin = np.asarray(args.origin)
        elif raw.valid.any():
            origin = raw.xyz[raw.valid][0].copy()
        elif reference is not None and reference.valid.any():
            origin = reference.xyz[reference.valid][0].copy()
        if origin is not None:
            raw = to_enu(raw, origin)
            if reference is not None and ref_coordinates == "wgs84":
                reference = to_enu(reference, origin)
    elif args.origin:
        raise ValueError("--origin requires --coordinates wgs84.")
    if args.grid_step_s is not None:
        expanded = insert_missing_epochs(raw, args.grid_step_s)
        if quality and len(expanded.t) != len(raw.t):
            indices = np.searchsorted(expanded.t, raw.t)
            for field, samples in quality.items():
                padded = np.full(len(expanded.t), np.nan)
                padded[indices] = samples
                quality[field] = padded
        raw = expanded
    return raw, reference, origin, quality


def _write_results(args: argparse.Namespace, folder: Path) -> None:
    if args.command == "compare-modes":
        _write_mode_results(args, folder)
        return
    if args.command == "calibrate":
        _write_calibration(args, folder)
        return
    origin = None
    gate = QualityGate()
    quality = {}
    rejected = unknown = None
    if args.command == "simulate":
        reference, raw, labels = simulate(args.seed, args.route)
        write_track(folder / "reference.csv", reference)
        write_track(folder / "observations.csv", raw)
        write_csv(folder / "simulation_flags.csv", ("time_s", "condition"), zip(raw.t, labels))
    else:
        gate = QualityGate(args.allowed_fix_quality, args.min_satellites_used,
                           args.max_hdop, args.max_vdop, args.min_snr_dbhz, args.missing_quality)
        raw, reference, origin, quality = _load_observations(args, with_quality=gate.enabled)
        if gate.enabled:
            rejected, unknown = gate.assess(raw.valid, quality)

    clean, stages = _reconstruct(raw, args, allow_empty=gate.enabled, quality_rejected=rejected)
    repaired = clean.track.valid & ~clean.trusted
    aligned = None
    if reference is not None:
        aligned = align_reference(reference, raw.t, args.reference_max_span_s)
        rows = compare(aligned, stages, args.overlap_m)
        write_csv(folder / "metrics.csv", METRIC_COLUMNS, rows)
        write_table(folder / "metrics.md", rows, args.overlap_m)
        if not aligned.valid.any():
            print("No references align with observation epochs. Check time base and reference gaps.")

    _write_trajectory(folder / "trajectories.csv", clean, stages, aligned,
                      quality=quality, quality_rejected=rejected)
    plot_comparison(folder / "comparison.png", stages, reference, aligned, args.overlap_m)

    source_info = {"seed": args.seed} if args.command == "simulate" else {
        "observations": str(args.observations.resolve()),
        "reference": str(args.reference.resolve()) if args.reference else None,
        "grid_step_s": args.grid_step_s,
        "input_coordinates": args.coordinates,
    }
    if args.command == "simulate" and args.route != "default":
        source_info["route"] = args.route
    metadata = {
        "mode": args.command, **source_info, "parameters": _settings(args),
        "output_coordinates": "ENU metres",
        "origin_lat_lon_alt_wgs84": origin.tolist() if origin is not None else None,
        "epochs": len(raw.t), "missing": int(np.count_nonzero(~raw.valid)),
        "outliers_rejected": int(np.count_nonzero(clean.rejected)),
        "interpolated": int(np.count_nonzero(repaired)),
    }
    if gate.enabled:
        metadata["quality_gate"] = asdict(gate)
        metadata["quality_rejected"] = int(np.count_nonzero(rejected))
        metadata["quality_unknown"] = int(np.count_nonzero(unknown))
    (folder / "run.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


def _write_mode_results(args: argparse.Namespace, folder: Path) -> None:
    """在共用参考、时间轴和处理参数上比较两种接收模式。"""
    inputs = {"single": args.single, "multi": args.multi, "reference": args.reference}
    simulated = not any(inputs.values())
    origin = None
    if simulated:
        if args.coordinates != "enu":
            raise ValueError("模拟对比使用局部 ENU 坐标。")
        reference, observations = simulate_modes(args.seed, args.route)
        source = {"source": "simulation", "seed": args.seed, "route": args.route,
                  "simulated_noise_h_v_m": SIMULATED_MODE_NOISE_M}
    else:
        if not all(inputs.values()):
            raise ValueError("CSV 对比须同时指定 --single、--multi 和 --reference。")
        if args.route != "default":
            raise ValueError("--route 适用于模拟航线。")
        columns = WGS84_COLUMNS if args.coordinates == "wgs84" else ENU_COLUMNS
        reference = read_track(args.reference, columns)
        single = read_track(args.single, columns)
        multi = read_track(args.multi, columns)
        if single.t.shape != multi.t.shape or not np.allclose(single.t, multi.t, rtol=0, atol=1e-6):
            raise ValueError("两种模式须使用同一采样历元。请保留缺测行并统一 time_s。")
        if not reference.valid.any():
            raise ValueError("参考 CSV 没有有效的三维定位。")
        observations = {"single": single, "multi": Track(single.t, multi.xyz)}
        if args.coordinates == "wgs84":
            origin = reference.xyz[np.flatnonzero(reference.valid)[0]]
            reference = to_enu(reference, origin)
            observations = {mode: to_enu(track, origin) for mode, track in observations.items()}
        source = {"source": "csv", "input_coordinates": args.coordinates,
                  "inputs": {name: str(path.resolve()) for name, path in inputs.items()}}

    reference = align_reference(reference, observations["single"].t, args.reference_max_span_s)
    if not reference.valid.any():
        raise ValueError("参考轨迹与观测没有可评估的重叠历元，请检查时间基准。")
    modes = {}
    counts = {}
    write_track(folder / "reference.csv", reference)
    for mode, raw in observations.items():
        clean, stages = _reconstruct(raw, args, allow_empty=True)
        modes[mode] = stages
        counts[mode] = {
            "raw_fixes": int(np.count_nonzero(raw.valid)),
            "raw_missing": int(np.count_nonzero(~raw.valid)),
        }
        write_track(folder / f"{mode}_observations.csv", raw)
        _write_trajectory(folder / f"{mode}_trajectories.csv", clean, stages, reference)

    rows = compare_modes(reference, modes, args.overlap_m)
    write_csv(folder / "metrics.csv", ("mode", *METRIC_COLUMNS), rows)
    write_mode_table(folder / "metrics.md", rows, args.overlap_m, simulated)
    plot_modes(folder / "comparison.png", modes, reference, rows, simulated)
    metadata = {
        "mode": args.command, **source, "parameters": _settings(args),
        "origin_lat_lon_alt_wgs84": origin.tolist() if origin is not None else None,
        "epochs": len(reference.t), "reference_epochs": int(np.count_nonzero(reference.valid)),
        "observations": counts,
    }
    (folder / "run.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


def _write_calibration(args: argparse.Namespace, folder: Path) -> None:
    simulated = args.observations is None and args.reference is None
    origin = None
    if simulated:
        if args.coordinates != "enu" or args.origin is not None or args.grid_step_s is not None:
            raise ValueError("合成标定使用固定 ENU 和 4 Hz 时间轴。")
        reference, raw, quality = simulate_quality(args.seed)
        source = {"source": "simulation", "seed": args.seed, "route": "figure-eight"}
        write_track(folder / "reference.csv", reference)
        write_csv(folder / "observations.csv", ("time_s", *ENU_COLUMNS, *quality),
                  zip(raw.t, *raw.xyz.T, *quality.values()))
    else:
        if not (args.observations and args.reference and args.profiles):
            raise ValueError("CSV 标定须同时指定 --observations、--reference 和 --profiles。")
        raw, reference, origin, quality = _load_observations(args, with_quality=True)
        source = {"source": "csv", "input_coordinates": args.coordinates,
                  "grid_step_s": args.grid_step_s, "observations": str(args.observations.resolve()),
                  "reference": str(args.reference.resolve())}
    candidates = read_profiles(args.profiles) if args.profiles else demo_profiles()
    aligned = align_reference(reference, raw.t, args.reference_max_span_s)
    if not aligned.valid.any():
        raise ValueError("参考轨迹与观测没有可评估的共同历元，请检查时间基准。")

    affected = np.zeros(len(raw.t), dtype=bool)
    modes = {}
    settings = {}
    counts = []
    observed = raw.valid
    profiles = [CalibrationProfile("baseline", QualityGate(), {}), *candidates]
    for profile in profiles:
        params = {**_settings(args), **profile.parameters}
        rejected, unknown = profile.quality.assess(observed, quality)
        affected |= rejected
        clean, stages = _reconstruct(raw, argparse.Namespace(**params), allow_empty=True,
                                     quality_rejected=rejected)
        modes[profile.name] = stages
        settings[profile.name] = {"parameters": params, "quality": asdict(profile.quality)}
        counts.append((profile.name, np.count_nonzero(rejected), np.count_nonzero(unknown),
                       np.count_nonzero(clean.rejected),
                       np.count_nonzero(clean.track.valid & ~clean.trusted),
                       np.count_nonzero(clean.trusted)))

    rows = compare_modes(aligned, modes, args.overlap_m, quality_affected=affected)
    write_csv(folder / "metrics.csv", ("profile", *METRIC_COLUMNS), rows)
    write_csv(folder / "summary.csv", ("profile", "quality_rejected", "quality_unknown",
                                      "outliers_rejected", "interpolated", "trusted_fixes"), counts)
    metadata = {
        **source, "epochs": len(raw.t), "reference_epochs": int(np.count_nonzero(aligned.valid)),
        "quality_affected_reference_epochs": int(np.count_nonzero(affected & aligned.valid)),
        "origin_lat_lon_alt_wgs84": origin.tolist() if origin is not None else None,
        "profiles": settings,
    }
    (folder / "run.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n",
                                     encoding="utf-8")


def _convert_nmea(args: argparse.Namespace) -> None:
    records = read_nmea(args.input, args.date)
    output = args.out.resolve()
    if output.exists():
        raise ValueError(f"输出文件已存在，请指定新的 --out 路径：{output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".nmea-", dir=output.parent) as scratch:
        csv_file = Path(scratch) / "converted.csv"
        write_csv(csv_file, NMEA_COLUMNS, records.rows)
        csv_file.rename(output)
    print(f"输出 {len(records.rows)} 个历元（{records.time_basis}）：{output}")
    print(f"跳过校验失败的报文 {records.bad_checksum} 条，字段异常的报文 {records.malformed} 条。")


def main() -> None:
    parser = _parser()
    args = parser.parse_args()
    if args.command == "monitor":
        try:
            from .monitor_ui import launch_monitor

            parameters = {flag.replace("-", "_"): default for flag, default, _ in PARAMETERS}
            launch_monitor(args, parameters)
        except (ImportError, RuntimeError) as error:
            parser.exit(status=2, message=f"启动监管窗口失败。{error}\n")
        return
    if args.command == "convert-nmea":
        try:
            _convert_nmea(args)
        except (OSError, ValueError) as error:
            parser.exit(status=2, message=f"转换失败：{error}\n")
        return
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    output = (args.out or Path("outputs") / f"{args.command}-{timestamp}").resolve()
    try:
        if output.exists():
            raise ValueError(f"Output path already exists: {output}. Choose a new --out path.")
        output.parent.mkdir(parents=True, exist_ok=True)
        if args.command == "fill-field-report":
            from .field_report import fill_field_report

            fill_field_report(args, output)
            print(f"输出目录：{output}")
            return
        # Publish the whole result only after all exports succeed.
        with TemporaryDirectory(prefix=".gnss-", dir=output.parent) as scratch:
            folder = Path(scratch) / "result"
            folder.mkdir()
            _write_results(args, folder)
            folder.rename(output)
    except (OSError, ValueError, np.linalg.LinAlgError) as error:
        parser.exit(status=2, message=f"error: {error}\n")
    print(f"Results: {output}")
