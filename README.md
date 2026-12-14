
# 北斗 / GNSS 轨迹后处理与评估

输入已经解算的定位点，输出预处理轨迹、前向 Kalman 滤波轨迹、离线 RTS 平滑轨迹和精度对比。适用于赛题轨迹还原和评估环节。本工程的 CSV 对接约定适用于已解算定位点，规程中的接收机、卫星信号和定位解算环节属于上游。

## 桌面航迹监管原型

在 Windows 工程目录运行。桌面窗口支持选择 NMEA 日志和回放倍速，也可填写 COM 端口与波特率后连接接收机。串口按 8N1、无流控接收报文。[Windows 串口配置](https://learn.microsoft.com/en-us/windows/win32/devio/configuring-a-communications-resource)

~~~powershell
.\.venv\Scripts\python.exe -m gnss_track monitor
.\.venv\Scripts\python.exe -m gnss_track monitor --nmea receiver.nmea --replay-speed 10 --reference truth_wgs84.csv
.\.venv\Scripts\python.exe -m gnss_track monitor --port COM3 --baudrate 9600 --grid-step-s 1 --loss-timeout-s 3
~~~

实时航迹使用固定 2 秒前视窗口确认孤立跳点，并逐历元推进线性常速度 Kalman 滤波。串口超时、接收机失锁、时间断档、跳点和启用门限后的高 HDOP 观测会进入告警列表。双击告警可查看详情。`--grid-step-s` 可为日志中省略的采样历元补空行，单次超过 1000 个采样间隔时保留原始断档。实时面板显示原始覆盖率、卫星数、DOP、SNR 和异常计数。

回放结束或停止接收后，点击“离线 RTS”按整段观测执行短缺口修复、Kalman 和 RTS 还原。指定与日志使用同一时间基准的参考 CSV 后，面板显示共同历元的三维 RMSE、最大误差、CEP50/CEP95 和重合度。参考默认用 WGS84，可在界面切换为 ENU，或传入 `--reference-coordinates enu`。使用 ENU 参考时需与本次首个有效观测确定的局部原点一致。

## 运行模拟

演示航线以 4 Hz 采样，覆盖直飞、双向转弯、爬升和下降。模拟数据叠加三轴高斯噪声，并在多个历元注入独立跳点及三段连续遮挡。使用相同种子可复现数据。

在工程目录运行。随工程保留的 Windows 虚拟环境已为本机配置好。

~~~powershell
.\.venv\Scripts\python.exe -m gnss_track simulate --seed 42
~~~

新环境需要 Python 3.10+。创建虚拟环境和安装依赖后，再运行上面的命令。

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
~~~

默认每次在 `outputs` 下生成一个带时间戳的目录。`--out` 可指定新的输出目录。查看参数用 `python -m gnss_track simulate --help` 或 `python -m gnss_track process --help`。

## 单系统与多模融合对比

~~~
.\.venv\Scripts\python.exe -m gnss_track simulate --route circle --seed 42
.\.venv\Scripts\python.exe -m gnss_track compare-modes --route figure-eight --seed 42
.\.venv\Scripts\python.exe -m gnss_track compare-modes --single bds.csv --multi fused.csv --reference truth.csv --coordinates wgs84
~~~

`--route` 可选 `default`（原有多段航线）、`circle`（圆周）和 `figure-eight`（“8”字形）。三种预设均包含爬升、下降、定位跳点和楼宇遮挡。模拟对比在同一条航线上共享随机样本和跳点，给多模融合场景设定较低的定位噪声及较短的失锁区间。

对比实测日志时，输入同一航段的两份已解算定位 CSV 和一份参考 CSV。两份定位 CSV 须使用同一采样时间轴，缺测时保留时间列并将坐标留空。WGS84 输入统一转换到以首个有效参考点为原点的 ENU 坐标系。参考轨迹按时间匹配与限界插值。

`common` 使用两种模式所有阶段共同有效的参考历元，`available` 使用各阶段自身有效的参考历元，`outage` 使用任一模式原始定位缺测的参考历元。遮挡口径下仍有定位的模式也参与统计。`common` 和 `available` 的覆盖率以全部可对齐的参考历元为分母，`outage` 的覆盖率以缺测并集中可对齐的参考历元为分母。

输出包括 `metrics.csv` 和 `metrics.md` 的 24 行指标、`comparison.png` 的轨迹与误差图、原始和各阶段轨迹 CSV，以及记录数据来源和处理参数的 `run.json`。

## 接入真实定位 CSV

观测和参考使用相同坐标系、统一时间基准和 UTF-8 编码。`time_s` 是数值秒，可以使用共享起点的相对时间或 Unix 秒。读入时按时间排序，并检查每个时间戳唯一。多余列可保留。真实赛题文件使用其他列名、时间格式或高度基准时，可在导出时转换，也可扩展 `gnss_track/track.py` 内的 CSV 适配器。

| 坐标格式 | 需要的列 | 含义 |
| --- | --- | --- |
| `enu`（默认） | `time_s,east_m,north_m,up_m` | 同一局部坐标原点的东、北、天坐标，单位为米 |
| `wgs84` | `time_s,lat_deg,lon_deg,alt_m` | 纬度、经度用十进制度，高度用椭球高（米） |

丢星时最好保留 `time_s`，坐标留空或填 `NaN`。若日志省略了整行，传入 `--grid-step-s` 指定正常采样间隔，程序将在超过 1.5 倍间隔的内部时间断档补入缺失历元，并保留原始观测的时间戳。WGS84 输入会转换到同一个局部 ENU 坐标系，默认使用首个有效观测为原点，或用 `--origin LAT LON ALT` 指定原点。实际使用时应先根据数据说明统一两条轨迹的高度基准。

~~~powershell
# 局部 ENU 坐标
.\.venv\Scripts\python.exe -m gnss_track process --observations obs_enu.csv --reference ref_enu.csv

# 经纬度 CSV，接收机以 5 Hz 输出，在遮挡期间省略整行
.\.venv\Scripts\python.exe -m gnss_track process --observations obs_wgs84.csv --reference ref_wgs84.csv --coordinates wgs84 --grid-step-s 0.2
~~~

`--reference` 可省略，此时仍生成各阶段轨迹和对比图。有参考时，评估按时间匹配或在间隔合格的相邻参考点之间插值。`--reference-max-span-s` 控制参考插值跨度，参考轨迹的有效范围外留空。

## 转换接收机 NMEA-0183 日志

将接收机配置为 WGS84，并导出逐行的 GGA、RMC、GSA、GSV 报文。转换命令校验报文并按 UTC 时刻合并 GGA 和 RMC，将无效定位保留为空坐标的历元。GGA 的正高加大地水准面分离量得到椭球高。缺少完整三维定位时仍保留该历元。CSV 附带定位质量、使用及可见卫星数、HDOP、VDOP 和平均 SNR。GSA/GSV 质量字段归入日志中最近一条 GGA 或 RMC 的历元。[GGA 字段说明](https://docs.novatel.com/OEM7/Content/Logs/GPGGA.htm) · [GSV 字段说明](https://docs.novatel.com/OEM7/Content/Logs/GPGSV.htm)

~~~powershell
.\.venv\Scripts\python.exe -m gnss_track convert-nmea --input receiver.nmea --out outputs/observations_wgs84.csv
.\.venv\Scripts\python.exe -m gnss_track process --observations outputs/observations_wgs84.csv --reference ref_wgs84.csv --coordinates wgs84
~~~

有 RMC 日期时，输出的 time_s 是 UTC Unix 秒。只有 GGA 或 RMC 日期为空时，可以添加 --date 2026-12-12 指定首历元的 UTC 日期。没有日期时，time_s 从首历元起按相对秒计算。参考 CSV 需要使用同一时间基准。

## 12.27 现场实测一键评估与回填

1. **采集**。用接收机侧工具保存已结束采集的 NMEA 文件。登记航段、开阔/半遮挡/重遮挡和单模/多模，准备对齐的独立参考 CSV 及现场计时或资源测量值。
2. **运行**。从仓库根目录执行下面的命令，每个航段指定唯一 `--run-id`，并使用新的 `--out` 目录。
3. **核对**。查看 `comparison.png` 和 `metrics.md`，核对两份回填文档，并补齐现场设备、实测依据和其他待填项。[现场实测与快速演练清单](docs/report/12.27现场实测与快速演练清单.md) · [测试与性能评估报告](docs/report/测试与性能评估报告.md)

~~~powershell
.\.venv\Scripts\python.exe -m gnss_track fill-field-report --nmea 'data/raw/receiver.nmea' --reference 'data/processed/truth.csv' --run-id open-01 --scene 开阔 --mode 单模 --out outputs/field-open-01
~~~

- 可省略 `--reference`，工具仍会统计原始定位覆盖率、字段质量和缺测，并绘制轨迹与观测可用性，精度项保持待填。
- 参考默认使用 WGS84。用 `--reference-coordinates enu --origin LAT LON ALT` 对接 ENU 真值，原点与参考一致。两者时间轴统一使用 UTC Unix 秒或首历元相对秒；仅在 NMEA 没有 RMC 日期而参考使用 UTC 时补 `--date YYYY-MM-DD`。日志省略完整缺测行时，指定 `--grid-step-s` 为实际采样间隔。
- 有实测值时可加 `--cpu-pct`、`--memory-mib`、`--peak-memory-mib`、`--first-fix-s`、`--convergence-s`、`--reacquisition-s` 和 `--measurement-notes`。值为 0 的测量也会记录。重获与收敛耗时采用现场计时，日志中的原始缺测段单独统计。
- 默认更新 `docs/report/` 中两份文档对应的表格，新增航段保留已有记录。演练或预览时加 `--preview`，回填结果只写到输出目录的 `reports/`。用 `--docs-dir` 指向两份原模板的副本，可在独立目录填写。
- 输出目录包含原始历元 `observations_wgs84.csv`、处理轨迹 `trajectories.csv`、`comparison.png`、含质量统计与文件 SHA-256 的 `run.json` 及回填文档副本。提供并对齐参考时，同时生成三口径四阶段的 `metrics.csv` 和 `metrics.md`。

## 质量字段过滤与参数标定

`process` 可在孤立跳点检测前按接收机质量筛选观测。可选门限为 `--allowed-fix-quality`、`--min-satellites-used`、`--max-hdop`、`--max-vdop` 和 `--min-snr-dbhz`。启用某项门限时，CSV 需包含相应的 `fix_quality`、`satellites_used`、`hdop`、`vdop` 或 `snr_mean_dbhz` 列。使用 `convert-nmea` 导出的 CSV 即可保留这些字段。单个质量值缺失或无效时默认为保留观测，可用 `--missing-quality reject` 改为剔除。质量剔除的坐标仍保存在原始轨迹中，轨迹 CSV 用 `quality_rejected` 标记。

~~~powershell
.\.venv\Scripts\python.exe -m gnss_track process --observations receiver.csv --reference truth.csv --coordinates wgs84 --allowed-fix-quality 1 2 4 5 --min-satellites-used 6 --max-hdop 2.5
.\.venv\Scripts\python.exe -m gnss_track calibrate --seed 42 --out outputs/quality-demo
.\.venv\Scripts\python.exe -m gnss_track calibrate --observations receiver.csv --reference truth.csv --coordinates wgs84 --profiles profiles.json
~~~

`profiles.json` 使用候选数组。标定命令自动加入 `baseline`，使用相同的输入、参考轨迹和命令行基础参数。以下候选同时演示质量门限、观测噪声和过程噪声的配置。

~~~json
[
  {"name": "hdop-4", "quality": {"max_hdop": 4}},
  {
    "name": "hdop-2.5-tuned",
    "quality": {"max_hdop": 2.5, "min_satellites_used": 6, "missing_quality": "keep"},
    "parameters": {"noise_h_m": 2.6, "noise_v_m": 4.1, "acceleration_psd": 1.4}
  }
]
~~~

候选可调整 `noise_h_m`、`noise_v_m`、`acceleration_psd`、`jump_threshold_m` 和 `max_interp_span_s`。前两项是观测标准差（米），`acceleration_psd` 是过程噪声谱密度（m²/s³），后两项分别是跳点门限（米）和插值端点最大跨度（秒）。

`metrics.csv` 包含 `common`、`available`、`outage` 和 `quality_affected` 四种口径。`common` 使用所有候选和阶段共同有效的历元，`quality_affected` 使用任一候选按质量剔除的原始观测历元，`outage` 使用原始定位缺测的历元。`summary.csv` 汇总质量拒绝、质量未知、孤立跳点、插值和可信定位数量。`run.json` 保存每组实际参数。合成标定同时导出带质量列的输入 CSV 和参考 CSV。

## 处理和评估

- **预处理**用左右邻点估计局部路径，根据三维偏差及加速度容许量识别孤立跳点。默认在线性插值的两个可信端点相距最多 2 秒时修复缺点。长缺口保留为缺失，供滤波和离线平滑处理。缺乏双侧邻点和连续成簇异常的场景需要结合数据质量字段扩展检测。
- **Kalman 滤波**用三维常速度状态模型，根据实际采样间隔更新状态。保留的实测坐标参与测量更新，缺点历元执行模型预测。插值点作为预处理轨迹单独导出。起始缺点留空，尾部缺点为外推值，持续遮挡越长，越依赖运动模型。
- **RTS 平滑**沿时间逆序利用后续有效观测修正状态，适用于离线还原。`--noise-h-m`、`--noise-v-m` 和 `--acceleration-psd` 可按接收机噪声和飞行动力学调节。
- **误差指标**中，RMSE 是三维位置误差平方均值的平方根，最大误差取最大的三维位置误差，CEP50 和 CEP95 是水平径向误差的第 50 和第 95 百分位。轨迹重合度在工程中定义为水平误差不超过 `--overlap-m` 的样本比例，默认阈值 5 米。赛题给出正式口径时，可在 `evaluate.py` 中替换对应指标。
- **评估范围**包括共同有效时间点（便于逐阶段公平比较）、各阶段可用时间点和原始无观测时间点。覆盖率为对应行样本数占该范围内有参考值历元数的比例。共同有效组以全体对齐参考历元为覆盖率分母，便于对照原始观测覆盖情况。各组的误差以该行实际参与计算的样本为准。

## 输出文件

| 文件 | 用途 |
| --- | --- |
| `reference.csv`、`observations.csv` | 模拟真值和原始观测 |
| `simulation_flags.csv` | 模拟条件标签，用于检查跳点及遮挡恢复 |
| `trajectories.csv` | 原始、清洗、KF、RTS 和对齐参考坐标，以及缺失、跳点和插值标记 |
| `metrics.csv`、`metrics.md` | 有参考时生成，分别用于程序读取和查看 |
| `comparison.png` | 平面轨迹、三维轨迹、高程及水平误差。判断遮挡段时可看时间图中灰色阴影 |
| `run.json` | 输入来源、参数、ENU 原点及处理计数 |

## 模块

| 模块 | 职责 |
| --- | --- |
| `simulate.py` | 航线和观测误差模拟 |
| `track.py` | 轨迹对象、CSV 读写、缺失历元与坐标转换 |
| `preprocess.py` | 孤立跳点检测与短缺口插值 |
| `kalman.py` | Kalman 滤波与 RTS 平滑 |
| `evaluate.py` | 按时间对齐与指标计算 |
| `report.py`、`cli.py` | 出图、报告和命令行流程 |
