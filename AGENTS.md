# AGENTS.md — 通用编码代理协同规范

本文件为所有在本项目（`D:\bmq\北斗赛题`）中工作的通用编码代理（包括 Codex、Antigravity 子代理及其他自动化工具）提供统一的硬性行为准则与工程上下文。

---

## 1. 硬性约束（不可违反）

1. **简体中文输出**：面向用户的所有回复、Commit 建议、文档、PR 说明及新增中文文档必须使用**简体中文**。
2. **算法技术路线锁定**：
   - 核心轨迹重建链路严格保持为：**预处理（孤立跳点剔除 + 短缺口插值）→ 线性常速度（CV）Kalman 滤波 → 离线 RTS 平滑**。
   - **禁止擅自改写或替换为 EKF、UKF 或粒子滤波**。
   - 保持 `gnss_track/preprocess.py`、`gnss_track/kalman.py`、`gnss_track/evaluate.py` 的现有接口向后兼容，确保 `python -m gnss_track simulate --seed 42` 可稳定复现当前基准指标。
3. **场景锁定**：
   - 所有上层应用代码、界面文案、测试用例命名与文档场景统一服务于：**“城市复杂楼宇环境下的低空物流无人机高精度定位与航迹监管系统”**（对应 `BRICS2026-ST-170` 本科组赛项）。

---

## 2. 项目结构与模块职责

- `gnss_track/simulate.py`：生成 4 Hz、481 历元（0–120 s）含直飞、转弯、爬升/下降及跳点/遮挡的仿真航线。
- `gnss_track/track.py`：`Track` 数据结构、`enu`/`wgs84` CSV 读写、WGS84→ENU 转换与 `--grid-step-s` 断档补历元。
- `gnss_track/preprocess.py`：双侧邻点桥接 + 匀加速容许偏差判别孤立跳点，`≤ 2.0 s` 短缺口线性插值。
- `gnss_track/kalman.py`：6 维状态 `[E, N, U, vE, vN, vU]` 线性 CV Kalman 滤波（Joseph 形式更新）与反向 RTS 平滑。
- `gnss_track/evaluate.py`：参考时间对齐与 `common` / `available` / `outage` 三口径指标计算（覆盖率、三维 RMSE、最大误差、CEP50、CEP95、5 m 重合度）。
- `gnss_track/report.py`、`cli.py`：生成 `metrics.md`、`metrics.csv`、`trajectories.csv`、`comparison.png`、`run.json`。
- `docs/PLAN.md`、`docs/TODO.md`、`docs/rules/BRICS2026-ST-170-本科组规程摘要.md`：项目策划、任务清单与本科组竞赛规范。

---

## 3. 编码与测试要求

- **运行环境**：始终使用 `.\.venv\Scripts\python.exe` 执行脚本与测试；运行新依赖前先更新 `requirements.txt` 并征得队长确认。
- **修改即验证**：修改 `gnss_track/` 下任意文件后，必须跑通仿真基线检查或新增的单元测试，并如实报告命令输出。
- **协同边界**：
  - 队长侧工具（Antigravity / Codex）不擅自改动 `docs/hardware/` 下搭档维护的实测原始台账；
  - 新增上游解析器（如 NMEA-0183 解析）应作为独立适配器模块接入，输出标准 `Track` 或标准 `wgs84`/`enu` CSV，避免污染核心滤波与评估逻辑。
