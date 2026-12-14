"""现场 NMEA 评估、证据导出与两份 Markdown 的分航段回填。"""

from argparse import Namespace
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
from os.path import relpath
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import numpy as np

from .cli import _load_observations, _reconstruct, _settings, _write_trajectory
from .evaluate import METRIC_COLUMNS, align_reference, compare
from .nmea import NMEA_COLUMNS, read_nmea
from .report import SCOPE_NAMES, STAGE_NAMES, plot_comparison, write_table
from .track import write_csv


REPORT = "测试与性能评估报告.md"
CHECKLIST = "12.27现场实测与快速演练清单.md"
PENDING = "【待实测】"
MISSING = "—"
INLINE_LINK = re.compile(
    r"(?P<lead>(?<!\\)\[[^\[\]\r\n]+\]\([ \t]*)"
    r"""(?P<target><[^<>\r\n]+>|[^\s<>()]+)(?=[ \t]*[)"'])"""
)
MEASUREMENTS = (
    ("first_fix_s", "首定位", "s"),
    ("convergence_s", "收敛", "s"),
    ("reacquisition_s", "重获", "s"),
    ("cpu_pct", "CPU", "%"),
    ("memory_mib", "工作集", "MiB"),
    ("peak_memory_mib", "峰值工作集", "MiB"),
)


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        digest = sha256()
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _table(headers, rows) -> str:
    def line(cells):
        escaped = [str(cell).replace("\\", "\\\\").replace("|", "\\|")
                   .replace("<", "&lt;").replace(">", "&gt;").replace("\r", " ").replace("\n", " ")
                   for cell in cells]
        return "| " + " | ".join(escaped) + " |"

    return "\n".join([line(headers), line(["---"] * len(headers)), *(line(row) for row in rows)])


def _fmt(value) -> str:
    return f"{value:.2f}" if value is not None and np.isfinite(value) else MISSING


def _quality_summary(quality, valid) -> dict:
    summary = {}
    for name in ("satellites_used", "hdop", "vdop", "snr_mean_dbhz"):
        values = quality[name]
        selected = values[valid & np.isfinite(values)]
        summary[name] = {
            "samples": len(selected),
            "mean": float(np.mean(selected)) if len(selected) else None,
        }
        if name == "satellites_used":
            summary[name]["min"] = int(np.min(selected)) if len(selected) else None
    return summary


def _outages(raw) -> list[dict]:
    missing = np.flatnonzero(~raw.valid)
    elapsed = raw.t - raw.t[0]
    return [
        {"start_offset_s": float(elapsed[group[0]]), "end_offset_s": float(elapsed[group[-1]]),
         "epochs": len(group)}
        for group in np.split(missing, np.flatnonzero(np.diff(missing) > 1) + 1) if len(group)
    ]


def _time_range(run: dict) -> str:
    if run["time_basis"] == "UTC Unix 秒":
        start, end = (datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds")
                      for t in run["time_range_s"])
        return f"{start} 至 {end}"
    return "首历元起 " + " 至 ".join(f"{t:.3f} s" for t in run["time_range_s"])


def _blocks(run: dict, rows: list[tuple], output: Path) -> dict[str, str]:
    """按现有两份文档的表格分组生成同一航段的内容。"""
    ref = run["reference"]
    source_info = run["nmea"]
    context = f'{run["scene"]} / {run["mode"]}'
    quality = run["quality_on_valid_fixes"]
    satellites = quality["satellites_used"]

    def quality_value(name):
        metric = quality[name]
        return f'{_fmt(metric["mean"])}（n={metric["samples"]}）'

    def measured(names):
        return "；".join(f"{label} {PENDING}" if run["measurements"][key] is None
                         else f'{label} {_fmt(run["measurements"][key])} {unit}'
                         for key, label, unit in MEASUREMENTS if key in names)

    quality_text = (
        f'使用卫星均值 {_fmt(satellites["mean"])}、最小值 '
        f'{satellites["min"] if satellites["min"] is not None else MISSING}'
        f'（n={satellites["samples"]}）；HDOP {quality_value("hdop")}；'
        f'VDOP {quality_value("vdop")}；SNR {quality_value("snr_mean_dbhz")} dB-Hz'
    )
    timing = measured(("first_fix_s", "convergence_s", "reacquisition_s"))
    resources = measured(("cpu_pct", "memory_mib", "peak_memory_mib"))
    raw_count = f'{run["raw_fixes"]}/{run["epochs"]}（{run["raw_coverage_pct"]:.2f}%）'
    timing_note = run["measurement_notes"] or PENDING
    time_range = _time_range(run)
    outages = run["raw_outages"]
    outage_summary = f'{len(outages)} 段 / {run["missing"]} 历元（逐段区间见 run.json）'
    anomalies = (f'坏校验报文 {run["bad_checksum"]} 条、异常报文 {run["malformed"]} 条；'
                 f'剔除跳点 {run["outliers_rejected"]}、插值 {run["interpolated"]} 历元；'
                 f'按采样间隔补入 {run["inserted_epochs"]} 个缺测历元')
    evidence = f'{source_info["path"]}；SHA-256 {source_info["sha256"]}'
    origin = run["origin_lat_lon_alt_wgs84"]
    origin_text = f"；ENU 原点 {origin}" if origin is not None else ""
    reference = (
        f'{ref["path"]}（{ref["coordinates"]}，对齐 {run["reference_epochs"]} 历元）；'
        f'SHA-256 {ref["sha256"]}{origin_text}'
        if ref else f"精度 {PENDING}（未提供独立参考）"
    )
    duration = f'{run["duration_s"]:.2f} s（日志首末历元跨度）'
    processing = (f'{run["processing_s"]:.3f} s（预处理、Kalman、RTS 合计）；'
                  f'{run["export_s"]:.3f} s（指标、轨迹与出图）')
    metric_output = "；metrics.csv、metrics.md" if rows else ""
    available = (
        f'原始覆盖率 {run["raw_coverage_pct"]:.2f}%；{PENDING}（未提供独立参考）'
        if not rows else
        f'三口径四阶段详见报告第 5.3 节；RTS 三维 RMSE（common）'
        f' {_fmt(next(row[5] for row in rows if row[:2] == ("common", "rts")))} m'
    )
    if rows:
        accuracy = _table(
            ("口径", "阶段", "样本 / 参考历元", "覆盖率 (%)", "三维 RMSE (m)",
             "最大误差 (m)", "CEP50 / CEP95 (m)", "重合度 (%)"),
            [(f"{SCOPE_NAMES[scope]} ({scope})", STAGE_NAMES[stage], f"{count}/{total}",
              _fmt(coverage), _fmt(rmse), _fmt(maximum), f"{_fmt(cep50)} / {_fmt(cep95)}",
              _fmt(overlap))
             for scope, stage, count, total, coverage, rmse, maximum, cep50, cep95, overlap in rows],
        )
    else:
        accuracy = f"精度指标 {PENDING}（未提供独立参考）。原始定位覆盖率 {raw_count}。"

    return {
        "environment": _table(("类别", "本航段记录"), (
            ("会话与版本", f'航段 {run["run_id"]}；{context}；操作者、代码提交 {PENDING}'),
            ("接收端与星座证据", f"模式由现场标记；接收机、固件、天线、串口、星座配置证据 {PENDING}"),
            ("环境与重复条件", f'{run["scene"]}；遮挡物、物理遮挡时刻、路线/重复条件 {PENDING}'),
            ("参考链路", f"{reference}；参考设备、精度等级、高度与时间基准依据 {PENDING}"),
            ("证据与产物", f"{evidence}；{output.as_posix()} 下的 run.json、comparison.png{metric_output}"),
        )),
        "reception": _table(("航段 / 模式", "接收区间 / 缺测", "有效定位 / 总数",
                             "有效定位历元质量统计", "人工计时", "异常与修复"), (
            (context, f"{time_range}；原始缺测 {outage_summary}", raw_count, quality_text, timing, anomalies),
        )),
        "performance": _table(("指标项", "本航段记录"), (
            ("连续运行稳定性", f"{duration}；串口重连、界面可用性 {PENDING}"),
            ("接收到在线显示延迟", PENDING),
            ("离线处理耗时", processing),
            ("资源占用", resources),
            ("测量办法与备注", timing_note),
        )),
        "accuracy": accuracy,
        "checklist": _table(("记录项", "本航段记录"), (
            ("会话与配置", f'{run["run_id"]}；{context}；{time_range}；人员与版本 {PENDING}'),
            ("自主收星证据", f"{evidence}；设备及星座状态截图 {PENDING}"),
            ("独立参考", f"{reference}；参考设备、对时与高度基准 {PENDING}"),
            ("定位质量", f"{raw_count}；{quality_text}；{anomalies}"),
            ("首定位与收敛", f'{measured(("first_fix_s", "convergence_s"))}；启动方式和判据 {PENDING}'),
            ("遮挡与重获", f'原始缺测 {outage_summary}；{measured(("reacquisition_s",))}；物理遮挡时刻 {PENDING}'),
            ("稳定性与资源", f"{duration}；{processing}；{resources}；测量办法 {timing_note}"),
            ("精度", available),
        )),
    }


def _replace_region(text: str, key: str, run_id: str, body: str, newline: str) -> str:
    start = f"<!-- field-report:{key}:start -->"
    end = f"<!-- field-report:{key}:end -->"
    if text.count(start) != 1 or text.count(end) != 1 or text.index(start) > text.index(end):
        raise ValueError(f"文档缺少唯一且完整的回填标记：{key}。请使用当前模板。")
    prefix, _, tail = text.partition(start)
    existing, _, suffix = tail.partition(end)
    marker = f"<!-- field-report:run:{run_id} -->"
    if marker in existing:
        raise ValueError(f"航段编号 {run_id} 已回填，请为下一次采集指定新的 --run-id。")
    prior = existing.strip("\r\n")
    template = re.match(r"<!-- field-report:template:([0-9a-f]{64}) -->", prior)
    if template:
        # 团队提前手填过的表格随航段记录一同保留。
        prior = prior[template.end():].strip("\r\n")
        if sha256(prior.replace("\r\n", "\n").encode("utf-8")).hexdigest() == template[1]:
            prior = ""
    new = newline.join((marker, "", f"**航段 {run_id}**", "", body.replace("\n", newline)))
    joined = (prior + newline * 2 if prior else "") + new
    return prefix + start + newline * 2 + joined + newline * 2 + end + suffix


def _render_documents(docs: Path, run_id: str, blocks: dict[str, str]) -> dict[Path, tuple[bytes, bytes]]:
    drafts = {}
    for name, keys in ((REPORT, ("environment", "reception", "performance", "accuracy")),
                       (CHECKLIST, ("checklist",))):
        path = docs / name
        before = path.read_bytes()
        text = before.decode("utf-8")
        newline = "\r\n" if "\r\n" in text else "\n"
        for key in keys:
            text = _replace_region(text, key, run_id, blocks[key], newline)
        drafts[path] = (before, text.encode("utf-8"))
    return drafts


@contextmanager
def _document_lock(docs: Path):
    lock = docs / ".field-report.lock"
    try:
        lock.mkdir()
    except FileExistsError as error:
        raise ValueError(f"文档目录正在回填或保留上次中断的锁：{lock}") from error
    try:
        yield lock
    finally:
        lock.rmdir()


def _preview_links(text: str, source: Path, preview_dir: Path, drafts) -> str:
    """按发布后的副本位置重算相对链接，互链继续指向本次副本。"""
    def replace(match: re.Match) -> str:
        raw = match["target"]
        link = urlsplit(raw[1:-1] if raw.startswith("<") else raw)
        if not link.path or link.scheme or link.netloc or link.path.startswith(("/", "\\")):
            return match[0]

        original = (source.parent / unquote(link.path)).resolve()
        target = preview_dir / original.name if original in drafts else original
        try:
            location = quote(Path(relpath(target, preview_dir)).as_posix())
        except ValueError:
            # Windows 的输出目录和源材料可以位于不同盘符。
            location = target.as_uri()
        new = urlunsplit(("", "", location, link.query, link.fragment))
        if raw.startswith("<"):
            new = f"<{new}>"
        return match["lead"] + new

    return INLINE_LINK.sub(replace, text)


def _publish(folder: Path, output: Path, drafts, lock: Path | None) -> None:
    snapshot = folder / "reports"
    snapshot.mkdir()
    for path, (_, after) in drafts.items():
        if lock is None:
            after = _preview_links(after.decode("utf-8"), path, output / "reports", drafts).encode("utf-8")
        (snapshot / path.name).write_bytes(after)
    if lock is None:
        folder.rename(output)
        return

    # 两个原文件都先校验并暂存，再原子替换单个文件。失败时还原已写入的文件。
    with TemporaryDirectory(prefix=".field-docs-", dir=lock) as scratch:
        pending = Path(scratch)
        for path, (before, after) in drafts.items():
            if path.read_bytes() != before:
                raise ValueError(f"回填期间文档发生编辑，请重新运行：{path}")
            (pending / path.name).write_bytes(after)
            (pending / (path.name + ".bak")).write_bytes(before)
        updated = []
        try:
            for path in drafts:
                (pending / path.name).replace(path)
                updated.append(path)
            folder.rename(output)
        except OSError:
            for path in reversed(updated):
                (pending / (path.name + ".bak")).replace(path)
            raise


def fill_field_report(args: Namespace, output: Path) -> None:
    """复用标准处理链路，记录一条实测航段并保留历史记录。"""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.run_id):
        raise ValueError("--run-id 须为 1–64 位字母、数字、连字符或下划线，并以字母或数字开头。")
    measurements = {key: getattr(args, key) for key, _, _ in MEASUREMENTS}
    if any(value is not None and value < 0 for value in measurements.values()):
        raise ValueError("实测耗时和资源占用须为非负数。")
    if args.cpu_pct is not None and args.cpu_pct > 100:
        raise ValueError("--cpu-pct 须为归一化到整机的百分比（0–100）。")
    if args.reference and args.reference_coordinates == "enu" and args.origin is None:
        raise ValueError("ENU 参考须指定 --origin LAT LON ALT，且与参考原点一致。")

    docs = args.docs_dir.resolve()
    with TemporaryDirectory(prefix=".field-", dir=output.parent) as scratch:
        folder = Path(scratch) / "result"
        folder.mkdir()
        records = read_nmea(args.nmea, args.date)
        converted = folder / "observations_wgs84.csv"
        write_csv(converted, NMEA_COLUMNS, records.rows)
        load_args = Namespace(**vars(args), observations=converted, coordinates="wgs84")

        raw, reference, origin, quality = _load_observations(
            load_args, with_quality=True, allow_empty=True,
            reference_coordinates=args.reference_coordinates,
        )
        aligned = (align_reference(reference, raw.t, args.reference_max_span_s)
                   if reference is not None else None)
        if aligned is not None and not aligned.valid.any():
            raise ValueError("参考轨迹没有可评估的重叠历元，请核对 time_s、UTC 日期和参考缺口。")
        started = perf_counter()
        clean, stages = _reconstruct(raw, args, allow_empty=True)
        processing_s = perf_counter() - started

        started = perf_counter()
        rows = compare(aligned, stages, args.overlap_m) if aligned is not None else []
        if rows:
            write_csv(folder / "metrics.csv", METRIC_COLUMNS, rows)
            write_table(folder / "metrics.md", rows, args.overlap_m)
        _write_trajectory(folder / "trajectories.csv", clean, stages, aligned, quality=quality)
        plot_comparison(folder / "comparison.png", stages, reference, aligned, args.overlap_m)
        export_s = perf_counter() - started

        raw_fixes = int(np.count_nonzero(raw.valid))
        run = {
            "run_id": args.run_id, "scene": args.scene, "mode": args.mode,
            "nmea": {"path": args.nmea.resolve().as_posix(), "sha256": _digest(args.nmea)},
            "reference": {"path": args.reference.resolve().as_posix(), "sha256": _digest(args.reference),
                          "coordinates": args.reference_coordinates} if args.reference else None,
            "time_basis": records.time_basis, "time_range_s": raw.t[[0, -1]].tolist(),
            "duration_s": float(raw.t[-1] - raw.t[0]), "grid_step_s": args.grid_step_s,
            "origin_lat_lon_alt_wgs84": origin.tolist() if origin is not None else None,
            "raw_fixes": raw_fixes, "epochs": len(raw.t), "missing": len(raw.t) - raw_fixes,
            "raw_coverage_pct": 100 * raw_fixes / len(raw.t), "inserted_epochs": len(raw.t) - len(records.rows),
            "reference_epochs": int(np.count_nonzero(aligned.valid)) if aligned is not None else None,
            "outliers_rejected": int(np.count_nonzero(clean.rejected)),
            "interpolated": int(np.count_nonzero(clean.track.valid & ~clean.trusted)),
            "bad_checksum": records.bad_checksum, "malformed": records.malformed,
            "quality_on_valid_fixes": _quality_summary(quality, raw.valid),
            "raw_outages": _outages(raw), "processing_s": processing_s, "export_s": export_s,
            "measurements": measurements, "measurement_notes": args.measurement_notes,
            "parameters": _settings(args),
        }
        (folder / "run.json").write_text(json.dumps(run, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")
        blocks = _blocks(run, rows, output)
        with (nullcontext() if args.preview else _document_lock(docs)) as lock:
            drafts = _render_documents(docs, args.run_id, blocks)
            _publish(folder, output, drafts, lock)

    status = "两份文档副本已生成" if args.preview else "两份文档已回填"
    print(f'{status}。原始定位 {raw_fixes}/{len(raw.t)}，覆盖率 {run["raw_coverage_pct"]:.2f}%。')
    if aligned is None:
        print("未提供独立参考，保留精度待填项，图中展示原始观测可用性。")
