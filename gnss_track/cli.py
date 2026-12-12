
"""Command-line entry points for simulated and recorded GNSS trajectories."""

import argparse
from datetime import date, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .evaluate import METRIC_COLUMNS, align_reference, compare
from .kalman import filter_and_smooth
from .nmea import NMEA_COLUMNS, read_nmea
from .preprocess import preprocess
from .report import plot_comparison, write_table
from .simulate import simulate
from .track import ENU_COLUMNS, WGS84_COLUMNS, insert_missing_epochs, read_track, to_enu
from .track import write_csv, write_track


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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Offline GNSS trajectory reconstruction.")
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("simulate", help="generate and evaluate a reproducible flight")
    demo.add_argument("--seed", type=int, default=42)
    data = commands.add_parser("process", help="reconstruct observations from CSV files")
    data.add_argument("--observations", type=Path, required=True)
    data.add_argument("--reference", type=Path, help="reference CSV for evaluation")
    data.add_argument("--coordinates", choices=("enu", "wgs84"), default="enu")
    data.add_argument("--origin", type=_finite, nargs=3, metavar=("LAT", "LON", "ALT"),
                      help="fixed WGS84 ENU origin, defaulting to the first valid observation")
    data.add_argument("--grid-step-s", type=_positive,
                      help="nominal sample interval for adding absent epochs inside long gaps")
    converter = commands.add_parser("convert-nmea", help="将 NMEA-0183 日志转换为 WGS84 CSV")
    converter.add_argument("--input", type=Path, required=True, help="接收机 NMEA 日志")
    converter.add_argument("--out", type=Path, required=True, help="输出 CSV 路径")
    converter.add_argument("--date", type=date.fromisoformat,
                           help="无 RMC 日期时，指定首历元 UTC 日期（YYYY-MM-DD）")
    for command in (demo, data):
        command.add_argument("--out", type=Path, help="new folder for completed results")
        for flag, default, help_text in PARAMETERS:
            command.add_argument(f"--{flag}", type=_positive, default=default,
                                 help=f"{help_text} (default: %(default)g)")
    return parser


def _write_results(args: argparse.Namespace, folder: Path) -> None:
    origin = None
    reference = None
    if args.command == "simulate":
        reference, raw, labels = simulate(args.seed)
        write_track(folder / "reference.csv", reference)
        write_track(folder / "observations.csv", raw)
        write_csv(folder / "simulation_flags.csv", ("time_s", "condition"), zip(raw.t, labels))
    else:
        columns = WGS84_COLUMNS if args.coordinates == "wgs84" else ENU_COLUMNS
        raw = read_track(args.observations, columns)
        if args.reference:
            reference = read_track(args.reference, columns)
        if not raw.valid.any():
            raise ValueError("Observation CSV contains no valid position fixes.")
        if args.coordinates == "wgs84":
            origin = np.asarray(args.origin) if args.origin else raw.xyz[raw.valid][0].copy()
            raw = to_enu(raw, origin)
            if reference is not None:
                reference = to_enu(reference, origin)
        elif args.origin:
            raise ValueError("--origin requires --coordinates wgs84.")
        if args.grid_step_s is not None:
            raw = insert_missing_epochs(raw, args.grid_step_s)

    clean = preprocess(raw, args.jump_threshold_m, args.neighbor_window_s,
                       args.max_accel_mps2, args.max_interp_span_s)
    filtered, smooth = filter_and_smooth(
        clean.track, clean.trusted, args.noise_h_m, args.noise_v_m,
        args.acceleration_psd, args.initial_velocity_sigma_mps,
    )
    stages = {"raw": raw, "preprocessed": clean.track, "kalman": filtered, "rts": smooth}
    source = np.where(clean.trusted, "measured", np.where(clean.rejected, "outlier", "missing"))
    repaired = clean.track.valid & ~clean.trusted
    aligned = None
    if reference is not None:
        aligned = align_reference(reference, raw.t, args.reference_max_span_s)
        rows = compare(aligned, stages, args.overlap_m)
        write_csv(folder / "metrics.csv", METRIC_COLUMNS, rows)
        write_table(folder / "metrics.md", rows, args.overlap_m)
        if not aligned.valid.any():
            print("No references align with observation epochs. Check time base and reference gaps.")

    names = ["time_s", "observation_status", "interpolated"]
    values = [raw.t, source, repaired.astype(int)]
    for stage, track in stages.items():
        names.extend(f"{stage}_{column}" for column in ENU_COLUMNS)
        values.extend(track.xyz.T)
    if aligned is not None:
        names.extend(f"reference_{column}" for column in ENU_COLUMNS)
        values.extend(aligned.xyz.T)
    write_csv(folder / "trajectories.csv", names, zip(*values))
    plot_comparison(folder / "comparison.png", stages, reference, aligned, args.overlap_m)

    settings = {flag.replace("-", "_"): getattr(args, flag.replace("-", "_"))
                for flag, _, _ in PARAMETERS}
    source_info = {"seed": args.seed} if args.command == "simulate" else {
        "observations": str(args.observations.resolve()),
        "reference": str(args.reference.resolve()) if args.reference else None,
        "grid_step_s": args.grid_step_s,
        "input_coordinates": args.coordinates,
    }
    metadata = {
        "mode": args.command, **source_info, "parameters": settings,
        "output_coordinates": "ENU metres",
        "origin_lat_lon_alt_wgs84": origin.tolist() if origin is not None else None,
        "epochs": len(raw.t), "missing": int(np.count_nonzero(~raw.valid)),
        "outliers_rejected": int(np.count_nonzero(clean.rejected)),
        "interpolated": int(np.count_nonzero(repaired)),
    }
    (folder / "run.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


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
        # Publish the whole result only after all exports succeed.
        with TemporaryDirectory(prefix=".gnss-", dir=output.parent) as scratch:
            folder = Path(scratch) / "result"
            folder.mkdir()
            _write_results(args, folder)
            folder.rename(output)
    except (OSError, ValueError, np.linalg.LinAlgError) as error:
        parser.exit(status=2, message=f"error: {error}\n")
    print(f"Results: {output}")
