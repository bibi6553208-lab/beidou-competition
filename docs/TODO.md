# 北斗赛题任务拆解与进度清单（TODO.md）

> **最后更新**：2026-12-14\
> **对应策划书**：[PLAN.md](file:///D:/bmq/北斗赛题/docs/PLAN.md)  
> **规程依据**：[BRICS2026-ST-170-本科组规程摘要.md](file:///D:/bmq/北斗赛题/docs/rules/BRICS2026-ST-170-%E6%9C%AC%E7%A7%91%E7%BB%84%E8%A7%84%E7%A8%8B%E6%91%98%E8%A6%81.md)  
> **项目硬性约束**：见 [GEMINI.md](file:///D:/bmq/北斗赛题/GEMINI.md) 与 [AGENTS.md](file:///D:/bmq/北斗赛题/AGENTS.md)

---

## 一、当前仿真基准与已完成进度（Baseline）

### 1.1 已完成工程基线
- [x] 核心 Python 工程 `gnss_track` 搭建完成（`simulate.py`、`track.py`、`preprocess.py`、`kalman.py`、`evaluate.py`、`report.py`、`cli.py`）
- [x] 技术路线验证跑通：**预处理（孤立跳点剔除 + 短缺口插值）+ 线性 CV Kalman 滤波 + 离线 RTS 平滑**
- [x] Git 仓库初始化并推送至远程仓库：`https://github.com/bibi6553208-lab/beidou-competition.git`（首版提交 `58d2e4c`）
- [x] 本科组官方技术规程（`BRICS2026-ST-170`）完成拆解与文档对齐（`PLAN.md`、`BRICS2026-ST-170-本科组规程摘要.md`）
- [x] 团队协同硬性规范文件落地（`GEMINI.md`、`AGENTS.md`、`docs/TODO.md`）
- [x] **P0-1 完成**：NMEA-0183 解析与标准 CSV 转换适配器落地（`gnss_track/nmea.py`、`cli.py convert-nmea`、`tests/test_nmea.py` 5 项测试全部通过）
- [x] **P0-2 完成**。工程自动化单元测试套件和种子 42 数值回归已通过验收。

### 1.2 已跑通仿真基准指标（直接引用 `outputs/demo-seed42`）
- **复现命令**：`.\.venv\Scripts\python.exe -m gnss_track simulate --seed 42`
- **基准条件**（`run.json`）：4 Hz 采样、总历元 `481`（0–120 s，直飞/左转/爬升/右转/下降）、原始缺失 `82` 历元（3 段连续遮挡）、注入并剔除孤立跳点 `14` 个、预处理插值修复 `20` 历元；参数 `jump_threshold_m=18.0`、`neighbor_window_s=2.0`、`max_accel_mps2=5.0`、`max_interp_span_s=2.0`、`noise_h_m=2.2`、`noise_v_m=3.5`、`acceleration_psd=0.75`、`overlap_m=5.0`。

| 评估口径 | 处理阶段 | 样本数 / 历元数 | 覆盖率 (%) | 三维 RMSE (m) | 最大误差 (m) | CEP50 (m) | CEP95 (m) | 重合度 ≤5m (%) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **相同时间点（common）** | 原始观测 | 399 / 481 | 82.95 | 11.08 | 67.45 | 2.57 | 6.64 | 87.47 |
| 相同时间点（common） | 预处理 | 399 / 481 | 82.95 | 4.60 | 11.20 | 2.48 | 5.56 | 90.73 |
| 相同时间点（common） | Kalman 滤波 | 399 / 481 | 82.95 | 2.18 | 8.92 | 1.37 | 2.85 | 100.00 |
| **相同时间点（common）** | **RTS 平滑** | **399 / 481** | **82.95** | **0.99** | **2.30** | **0.60** | **1.13** | **100.00** |
| **各阶段可用（available）** | 原始观测 | 399 / 481 | 82.95 | 11.08 | 67.45 | 2.57 | 6.64 | 87.47 |
| 各阶段可用（available） | 预处理 | 405 / 481 | 84.20 | 4.59 | 11.20 | 2.50 | 5.54 | 90.86 |
| 各阶段可用（available） | Kalman 滤波 | 481 / 481 | 100.00 | 2.92 | 8.92 | 1.54 | 4.39 | 95.84 |
| **各阶段可用（available）** | **RTS 平滑** | **481 / 481** | **100.00** | **1.35** | **3.11** | **0.67** | **1.93** | **100.00** |
| **原始无观测（outage）** | 原始观测 | 0 / 82 | 0.00 | — | — | — | — | — |
| 原始无观测（outage） | 预处理 | 6 / 82 | 7.32 | 3.94 | 4.83 | 3.65 | 4.38 | 100.00 |
| 原始无观测（outage） | Kalman 滤波 | 82 / 82 | 100.00 | 5.16 | 7.47 | 2.86 | 6.78 | 75.61 |
| **原始无观测（outage）** | **RTS 平滑** | **82 / 82** | **100.00** | **2.45** | **3.11** | **1.70** | **2.64** | **100.00** |

---

## 二、团队分工边界

- **队长（我 · Antigravity + Codex）**：
  - 负责算法工程代码、上游数据解析适配器、低空物流无人机航迹监管软件原型、单元测试、指标出图与数学模型公式推导文档、全套技术报告合稿；主导模块三算法与架构答辩。
- **搭档（硬件与实操 · DeepSeek）**：
  - 负责北斗接收机硬件连接、电气安全自检、烧录软件操作、BDS/GPS/Galileo 多模参数配置、室外真实信号与楼宇遮挡测试数据记录；使用 DeepSeek 整理硬件操作清单、实操报告段落和现场演示解说词。

---

## 三、待办任务拆解清单

### 优先级 P0（立即启动，打通上下游与基线保障）

#### 1. [x] NMEA-0183 解析与标准 CSV 转换适配器（队长 · Codex，已完成 ✓）
- **对应赛项**：模块一任务二/三（NMEA-0183 规范性、卫星数/SNR/多模解算）+ 模块二任务一（真实北斗信号调试记录）
- **完成情况**：
  - [x] 在 `gnss_track/nmea.py` 实现独立 NMEA-0183 解析与转换，并在 `gnss_track/cli.py` 新增 `convert-nmea` 命令，同步更新 `README.md`；
  - [x] 支持 `$GGA`/`$RMC`/`$GSA`/`$GSV` 解析、校验和检测、跨午夜 UTC 拼接、多星座 `GGA` 优先级、丢星历元空坐标保留，以及 `fix_quality`、`rmc_status`、`satellites_used`、`satellites_in_view`、`hdop`、`vdop`、`snr_mean_dbhz` 质量字段提取；
  - [x] 新增 `tests/__init__.py` 与 `tests/test_nmea.py`（5 项单元测试全部通过）；
  - [x] **验证结果**：合成 NMEA（481 历元含 82 丢星历元）经 `convert-nmea` + `process` 重建后，399 共同历元 RTS RMSE 为 `0.99 m`，82 丢星历元 RTS RMSE 为 `2.45 m`；`--seed 42` 仿真回归保持一致。

#### 2. [x] 工程自动化单元测试套件（队长 · Codex，已完成）

- [x] 新增 5 个测试文件 `tests/test_track.py`、`tests/test_preprocess.py`、`tests/test_kalman.py`、`tests/test_evaluate.py` 和 `tests/test_seed42_regression.py`。
- [x] `seed 42` 回归覆盖 `common`、`available`、`outage` 三种口径和四个处理阶段的全部 12 行指标。精确断言样本数及 `481/82/14/20`（总历元、丢星历元、剔除跳点、插值修复历元），浮点指标的绝对容差为 `1e-6`。
- [x] RTS 三维 RMSE 在 `common`、`available`、`outage` 下分别为 `0.987761 m`、`1.353090 m`、`2.447862 m`。
- [x] 运行 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`，25 项测试全部通过。

#### 3. 硬件连接、烧录与多模配置清单整理（搭档 · DeepSeek）
- **对应赛项**：模块一任务一（15 分）及无资料盲操规范
- **具体内容**：核对比赛/实训平台接收机型号与接口，用 DeepSeek 梳理《硬件接线与电气检查清单》《多模固件烧录与参数配置步骤卡（波特率、输出频率、BDS/GPS/Galileo 选择、截止角、SNR 阈值、高程约束）》，存入 `docs/hardware/`。
- **验收标准**：搭档可不看文档在规定时间内独立完成接线、检查、烧录与配置。

#### 4. 选拔赛备考与赛务合规准备（双人协同）
- **具体内容**：确定代表出战 60 分钟线上客观题的人选并制定刷题计划；关注官方 QQ 群（赛前 1 个月发布样题）；提前准备选手竞赛期间人身意外伤害保险。

---

### 优先级 P1（真实信号对接与原型核心功能）

#### 5. 实测真实北斗信号与楼宇遮挡数据采集（搭档 · DeepSeek）
- **对应赛项**：模块一任务四 + 模块二真实收星要求
- **具体内容**：在开阔环境（对比基准）与城市楼宇遮挡环境（单侧遮挡、楼间穿行、折返转弯）下使用接收机采集多组原始 NMEA 日志（记录卫星数、SNR、HDOP/VDOP、遮挡起止时刻），原始文件放入 `data/raw/`，测试台账放入 `docs/hardware/`。

#### 6. [x] 单系统与多模融合对比及复合轨迹扩展（队长 · Antigravity + Codex，已完成）

- 对应模块一任务二及标准几何轨迹测试。
- [x] 在 `gnss_track/simulate.py` 新增圆周（`circle`）与“8”字形（`figure-eight`）航线预设，两条航线均包含爬升、下降、跳点和楼宇遮挡。
- [x] 新增 `compare-modes`，支持合成观测或对齐时间轴的定位 CSV。按 `common`、`available` 和 `outage` 三种口径输出单系统、多模融合各处理阶段的指标表、轨迹和误差图。
- [x] 运行 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`，31 项测试全部通过。默认 `seed 42` 的 6 个基准输出文件逐字节一致，分别为 `metrics.csv`、`trajectories.csv`、`observations.csv`、`reference.csv`、`simulation_flags.csv` 和 `run.json`。

#### 7. [x] 质量字段辅助异常过滤与参数实测标定（队长 · Antigravity + Codex，已完成）

- [x] 新增 `gnss_track/quality.py`、`gnss_track/calibration.py` 和 `tests/test_quality_calibration.py`。质量门限在孤立跳点检测前筛选观测，后续仍执行短缺口插值、线性常速度 Kalman 滤波和离线 RTS 平滑。
- [x] 新增 `calibrate` 命令，以共同观测和参考轨迹比较质量门限及滤波参数，输出 `metrics.csv`、`summary.csv` 和 `run.json`。
- [x] 在合成楼宇遮挡场景的候选配置中，`HDOP ≤ 2.5` 的 RTS 三维 RMSE 在全程可用组和质量受影响组最低，分别为 `1.362 m` 和 `0.589 m`。`HDOP ≤ 4` 在原始丢星组最低，为 `2.578 m`。待第 5 项实测数据到位后，用同一标定入口复核门限和滤波参数。
- [x] 运行完整测试套件，38 项全部通过，默认 `seed 42` 的 6 个基准输出文件逐字节一致。

#### 8. [x] 低空物流无人机高精度定位与航迹监管原型软件开发（队长主责 · Antigravity + Codex，搭档配合真实硬件联调）

- 对应模块二。真实接收机的自主收星与串口联调待设备到位后验证。
- [x] 新增 `gnss_track/monitor.py`、`gnss_track/monitor_sources.py`、`gnss_track/monitor_ui.py` 和 `tests/test_monitor.py`，通过 `monitor` 命令启动桌面窗口。
- [x] 支持 NMEA 日志回放、Windows COM 串口接入、实时线性常速度 Kalman 和离线 RTS 还原。界面展示失锁、串口超时、跳点和质量异常告警，以及定位覆盖率和参考轨迹精度指标。串口通过分块报文和 Windows API 替身验证。
- [x] 在桌面原型回放 481 个合成历元，399 个共同有效历元的 RTS 三维 RMSE 为 `0.99 m`。完整测试套件 47 项全部通过，默认 `seed 42` 的 6 个基准输出文件逐字节一致。

---

### 优先级 P2（文档报告、视频与赛前冲刺演练）

#### 9. [x] 本科组全套技术文档撰写与公式推导（队长主稿 + 搭档实操段落，初稿已完成）

- [x] 已在 `docs/report/` 完成四份初稿，涵盖模块二技术材料和模块三答辩准备。
  - [《核心算法数学模型与公式推导》](report/核心算法数学模型与公式推导.md)
  - [《系统总体设计说明》](report/系统总体设计说明.md)
  - [《测试与性能评估报告》](report/测试与性能评估报告.md)
  - [《创新点与答辩要点》](report/创新点与答辩要点.md)
- [x] 对照源码核对全部公式和指标口径，包括预处理判据、六维状态转移、连续白噪声过程噪声、观测模型、Joseph 更新和 RTS 逆向递推。逐行核对默认仿真、单/多模对比和质量标定数据表，实测字段保留待填标记。
- [x] 运行 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`，47 项测试全部通过。

#### 10. [x] 高清图表归档与 12.27 实测及演练清单（已完成）

- [x] 在 [图表索引](report/figures/README.md) 归档核心轨迹、Kalman 与 RTS 误差、单系统与多模融合、质量门限标定共 4 幅图。每幅均提供 300 dpi PNG 与矢量 SVG。
- [x] 完成 [12.27 现场实测与快速演练清单](report/12.27现场实测与快速演练清单.md)，包含现场记录、报告回填和本地演练命令。
- [x] 完整测试套件 47 项全部通过。默认 `seed 42` 的 6 个基准输出文件逐字节一致。

#### 11. [x] 12.27 现场实测一键评估与自动回填工具

- [x] `fill-field-report` 复用 NMEA 解析、预处理、线性 Kalman 与离线 RTS，导出质量统计、三口径精度指标及对比图，按航段回填报告和实测清单。
- [x] 现场三步为保存 NMEA 与测量条件、运行下列命令、核对图表并补齐人工字段。详见 [README](../README.md#1227-现场实测一键评估与回填)。
- [x] 使用合成 NMEA 和临时报告副本验证回填。原有 47 项与新增 7 项测试全部通过，`seed 42` 六个基准文件逐字节一致。

~~~powershell
.\.venv\Scripts\python.exe -m gnss_track fill-field-report --nmea 'data/raw/receiver.nmea' --reference 'data/processed/truth.csv' --run-id open-01 --scene 开阔 --mode 单模 --out outputs/field-open-01
~~~

#### 12. 【下一项待推进】真实接收机联调与实测回填（双人协同）

- [ ] 联调真实北斗接收机，采集开阔与楼宇遮挡航段、NMEA 日志和独立参考轨迹，将精度、收敛与重获时间、稳定性和资源占用回填测试报告。
- [ ] 获取赛前 1 个月发布的官方样题与评分标准，核对算法和接口。按模块一 90 分钟、模块二 60+30+30 分钟、模块三 8+7 分钟开展不少于 2 轮线下全真计时演练。
- [ ] 整理模块一《工作过程报告》范本和现场演示解说词，完成《作品原创性声明》《作品版权使用授权书》签署，按需录制 3–5 分钟演示视频。完成 Git Tag 与离线虚拟环境封版。
