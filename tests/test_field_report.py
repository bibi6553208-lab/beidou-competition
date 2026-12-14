"""现场一键回填的命令、临时报告与异常发布测试。"""

import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from gnss_track.field_report import CHECKLIST, REPORT, _publish
from gnss_track.track import WGS84_COLUMNS, read_track, to_enu, write_csv, write_track
from tests.test_nmea import write_city_fixture


REPO = Path(__file__).resolve().parents[1]


class FieldReportTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.docs = self.root / "docs"
        self.docs.mkdir()
        for name in (REPORT, CHECKLIST):
            shutil.copyfile(REPO / "docs" / "report" / name, self.docs / name)
        self.log, self.reference = write_city_fixture(self.root / "fixture")

    def run_field(self, name, *options, run_id=None, log=None, ok=True):
        output = self.root / name
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "gnss_track", "fill-field-report", "--nmea", str(log or self.log),
             "--run-id", run_id or name, "--scene", "半遮挡", "--mode", "多模",
             "--docs-dir", str(self.docs), "--out", str(output), *map(str, options)],
            cwd=REPO, capture_output=True, encoding="utf-8", errors="replace", check=False,
        )
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertFalse(output.exists())
        return output, result

    def document_bytes(self):
        return {name: (self.docs / name).read_bytes() for name in (REPORT, CHECKLIST)}

    def test_backfill_quality_accuracy_and_measured_values(self):
        """凭合成 NMEA 核对指标、全部输出、两份临时文档及人工测量值。"""
        output, _ = self.run_field(
            "field-01", "--reference", self.reference, "--cpu-pct", "0", "--memory-mib", "128",
            "--peak-memory-mib", "160", "--first-fix-s", "2.1", "--convergence-s", "3.5",
            "--reacquisition-s", "2.25", "--measurement-notes", "5 s 采样 | CPU",
        )
        run = json.loads((output / "run.json").read_text(encoding="utf-8"))
        self.assertEqual([run[key] for key in ("epochs", "raw_fixes", "missing", "reference_epochs",
                                              "outliers_rejected", "interpolated", "bad_checksum")],
                         [481, 399, 82, 481, 14, 20, 1])
        self.assertAlmostEqual(run["raw_coverage_pct"], 100 * 399 / 481)
        self.assertEqual(run["nmea"]["sha256"], sha256(self.log.read_bytes()).hexdigest())
        self.assertEqual(run["reference"]["sha256"], sha256(self.reference.read_bytes()).hexdigest())
        self.assertEqual(run["quality_on_valid_fixes"], {
            "satellites_used": {"samples": 399, "mean": 10.0, "min": 10},
            "hdop": {"samples": 399, "mean": 1.0},
            "vdop": {"samples": 0, "mean": None},
            "snr_mean_dbhz": {"samples": 1, "mean": 40.0},
        })
        self.assertEqual([item["epochs"] for item in run["raw_outages"]], [6, 48, 28])
        self.assertEqual(run["measurements"]["cpu_pct"], 0)
        with (output / "metrics.csv").open(encoding="utf-8-sig", newline="") as file:
            rows = {(row["comparison"], row["stage"]): row for row in csv.DictReader(file)}
        self.assertEqual(len(rows), 12)
        rts = rows["common", "rts"]
        self.assertEqual(rts["samples"], "399")
        self.assertAlmostEqual(float(rts["rmse_3d_m"]), 0.987767, delta=1e-6)
        self.assertTrue(all(rts[key] for key in ("coverage_pct", "max_3d_m", "cep50_m",
                                                 "cep95_m", "overlap_pct")))
        self.assertEqual((output / "comparison.png").read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        for name in ("observations_wgs84.csv", "trajectories.csv", "metrics.md"):
            self.assertGreater((output / name).stat().st_size, 0)
        for name, content in self.document_bytes().items():
            self.assertEqual(content, (output / "reports" / name).read_bytes())
            doc = content.decode("utf-8")
            for phrase in ("航段 field-01", "399/481（82.95%）", "CPU 0.00 %", "工作集 128.00 MiB",
                           "重获 2.25 s", r"5 s 采样 \| CPU", "【待实测】"):
                self.assertIn(phrase, doc)
            self.assertNotIn("<!-- field-report:template:", doc)
        report = (self.docs / REPORT).read_text(encoding="utf-8")
        self.assertIn("RTS 平滑 | 399/481 | 82.95 | 0.99", report)
        self.assertIn("质量门限标定", report)

    def test_no_reference_preview_keeps_templates_and_accuracy_pending(self):
        """预览保留源文档，重定位副本链接，并输出无参考的轨迹与覆盖率。"""
        project = self.root / "源 (材料)"
        links = {
            (REPORT, "本科组规程摘要"): "docs/rules/BRICS2026-ST-170-本科组规程摘要.md",
            (REPORT, "图表归档"): "docs/report/figures/README.md",
            (REPORT, "评估实现"): "gnss_track/evaluate.py",
            (REPORT, "核心算法数学模型与公式推导"): "docs/report/核心算法数学模型与公式推导.md",
            (REPORT, "创新点与答辩要点"): "docs/report/创新点与答辩要点.md",
            (CHECKLIST, "高清图表归档"): "docs/report/figures/README.md",
            (CHECKLIST, "一键回填说明"): "README.md",
        }
        for relative in {*links.values(), f"docs/report/{REPORT}", f"docs/report/{CHECKLIST}"}:
            target = project / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / relative, target)
        self.docs = project / "docs" / "report"
        external = "[外部网页](https://example.org/a?q=1#open)"
        anchor = "[本页锚点](#2-快速演练与通过条件)"
        with (self.docs / CHECKLIST).open("a", encoding="utf-8") as file:
            file.write(f"\n{external} · {anchor}\n")
        before = self.document_bytes()
        output, _ = self.run_field("preview", "--preview")
        self.assertEqual(self.document_bytes(), before)
        self.assertFalse((output / "metrics.csv").exists())
        self.assertFalse((output / "metrics.md").exists())
        run = json.loads((output / "run.json").read_text(encoding="utf-8"))
        self.assertIsNone(run["reference_epochs"])
        self.assertGreater((output / "comparison.png").stat().st_size, 0)
        for name in (REPORT, CHECKLIST):
            preview = (output / "reports" / name).read_text(encoding="utf-8")
            self.assertIn("未提供独立参考", preview)
            self.assertIn("399/481", preview)

        snapshot = output / "reports"

        def destination(name, label):
            text = (snapshot / name).read_text(encoding="utf-8")
            match = re.search(rf"\[{re.escape(label)}\]\(([^)]+)\)", text)
            self.assertIsNotNone(match, (name, label))
            return urlsplit(match[1])

        for (name, label), target in links.items():
            href = destination(name, label)
            resolved = (snapshot / unquote(href.path)).resolve()
            self.assertTrue(resolved.is_file(), (label, href.path))
            self.assertEqual(resolved, project / target)
        href = destination(CHECKLIST, "一键回填说明")
        self.assertEqual(href.fragment, "1227-现场实测一键评估与回填")
        href = destination(CHECKLIST, "测试与性能评估报告第 5 节")
        self.assertEqual(unquote(href.path), REPORT)
        self.assertEqual(href.fragment, "5-真实北斗实测记录与现场填表")
        href = destination(REPORT, "现场实测与快速演练清单")
        self.assertEqual(unquote(href.path), CHECKLIST)
        self.assertIn(external, preview)
        self.assertIn(anchor, preview)

    def test_append_new_run_preserves_manual_record_and_rejects_duplicate(self):
        """保留已填记录和人工修改，同编号重复运行不覆盖证据。"""
        checklist = self.docs / CHECKLIST
        before = checklist.read_text(encoding="utf-8")
        checklist.write_text(before.replace("日期时段、人员、航段编号", "预先手填人员甲、航段编号"),
                             encoding="utf-8")
        self.run_field("first")
        # 第二次回填使用新的结果目录和航段编号。
        self.run_field("second")
        after = self.document_bytes()
        for name, content in after.items():
            self.assertIn(b"<!-- field-report:run:first -->", content)
            self.assertIn(b"<!-- field-report:run:second -->", content)
        self.assertIn("预先手填人员甲", after[CHECKLIST].decode("utf-8"))
        _, result = self.run_field("duplicate", run_id="first", ok=False)
        self.assertIn("已回填", result.stderr)
        self.assertEqual(after, self.document_bytes())

    def test_enu_reference_with_origin_and_missing_grid_epochs(self):
        """统一 ENU 原点并补缺测时间轴，保持原质量字段样本数。"""
        truth = read_track(self.reference, WGS84_COLUMNS)
        origin = truth.xyz[0]
        enu = self.root / "truth-enu.csv"
        write_track(enu, to_enu(truth, origin))
        omitted = self.root / "omitted.nmea"
        rows = self.log.read_text(encoding="ascii").splitlines()
        omitted.write_text(
            "\n".join(line for line in rows if ",0,00,99.99," not in line and
                      not (line[3:6] == "RMC" and line.split(",")[2] == "V")),
            encoding="ascii",
        )
        output, _ = self.run_field("enu", "--grid-step-s", "0.25", "--reference", enu,
                                   "--reference-coordinates", "enu", "--origin", *origin, log=omitted)
        run = json.loads((output / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((run["epochs"], run["raw_fixes"], run["inserted_epochs"]), (481, 399, 82))
        self.assertEqual(run["quality_on_valid_fixes"]["satellites_used"]["samples"], 399)
        self.assertEqual(run["reference_epochs"], 481)

    def test_total_signal_loss_still_generates_availability_evidence(self):
        """全程失锁保留零覆盖率与原始缺测证据。"""
        lost = self.root / "lost.nmea"
        rows = self.log.read_text(encoding="ascii").splitlines()
        lost.write_text(
            "\n".join(line for line in rows if ",0,00,99.99," in line or
                      (line[3:6] == "RMC" and line.split(",")[2] == "V")),
            encoding="ascii",
        )
        output, _ = self.run_field("lost", log=lost)
        run = json.loads((output / "run.json").read_text(encoding="utf-8"))
        self.assertEqual((run["raw_coverage_pct"], run["raw_fixes"], run["missing"]), (0, 0, 82))
        self.assertIsNone(run["quality_on_valid_fixes"]["hdop"]["mean"])
        self.assertTrue((output / "comparison.png").is_file())

    def test_bad_reference_or_template_never_publishes_partial_updates(self):
        """参考无对齐或模板错误时，输出与两份原文档均保持完整。"""
        shifted = self.root / "shifted.csv"
        truth = read_track(self.reference, WGS84_COLUMNS)
        write_csv(shifted, ("time_s", *WGS84_COLUMNS), zip(truth.t + 3600, *truth.xyz.T))
        before = self.document_bytes()
        _, result = self.run_field("shifted", "--reference", shifted, ok=False)
        self.assertIn("重叠历元", result.stderr)
        self.assertEqual(self.document_bytes(), before)

        (self.docs / CHECKLIST).write_text("# 无回填标记", encoding="utf-8")
        before = self.document_bytes()
        _, result = self.run_field("bad-template", ok=False)
        self.assertIn("回填标记", result.stderr)
        self.assertEqual(self.document_bytes(), before)
        self.assertFalse((self.docs / ".field-report.lock").exists())

    def test_rolls_back_first_document_if_second_replace_fails(self):
        """模拟第二份文档无法写入，验证第一份文档回滚。"""
        before = self.document_bytes()
        folder = self.root / "staged-results"
        folder.mkdir()
        lock = self.docs / ".field-report.lock"
        lock.mkdir()
        after = {self.docs / name: (value, b"# replacement") for name, value in before.items()}
        replace = Path.replace

        def failed_second_file(source, target):
            if source.name == CHECKLIST:
                raise PermissionError("模拟文件被占用")
            return replace(source, target)

        with patch.object(Path, "replace", failed_second_file):
            with self.assertRaises(PermissionError):
                _publish(folder, self.root / "result", after, lock)
        self.assertEqual(self.document_bytes(), before)
        self.assertFalse((self.root / "result").exists())


if __name__ == "__main__":
    unittest.main()
