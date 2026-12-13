# 技术报告与答辩图表归档

图表取自 BRICS2026-ST-170 本科组低空物流航迹项目已运行的合成实验。PNG 为 300 dpi，可直接插入幻灯片和报告。SVG 以矢量路径保存图形与字形，适用于放大展示。

| 图表 | 内容与统计口径 | PNG | SVG |
| --- | --- | --- | --- |
| 01 轨迹还原 | 默认航线平面轨迹和高程序列，含原始观测、Kalman、RTS、参考轨迹及插值点 | [PNG](01-core-trajectory.png) | [SVG](01-core-trajectory.svg) |
| 02 滤波与平滑误差 | Kalman 和 RTS 的三维误差时序，以及共同有效、各阶段可用、原始缺测三个口径的三维 RMSE 与水平 CEP95 | [PNG](02-kalman-rts-errors.png) | [SVG](02-kalman-rts-errors.svg) |
| 03 单系统与多模融合 | 圆周和“8”字形合成场景的 RTS 三维 RMSE。遮挡分组使用任一模式原始缺测的并集 | [PNG](03-single-vs-multi.png) | [SVG](03-single-vs-multi.svg) |
| 04 质量门限标定 | 比较四组候选的 RTS 三维 RMSE 和质量剔除数。质量受影响组使用任一候选按质量剔除的历元并集 | [PNG](04-quality-calibration.png) | [SVG](04-quality-calibration.svg) |

图 01、02 读取 `outputs/demo-seed42/`，图 03 读取 `outputs/p1-circle-seed42/` 与 `outputs/p1-figure-eight-seed42/`，图 04 读取 `outputs/p1-quality-seed42/`。指标以各目录的 `metrics.csv` 为准。误差时序由 `trajectories.csv` 内逐历元估计与参考坐标计算，标定剔除数取自 `summary.csv`。[测试与性能评估报告](../测试与性能评估报告.md)

在工程目录运行下列命令可从这些已有输出再生成图表。出图脚本只读取评估结果，保留原始 CSV。要重建输入目录或将演练结果另存，可使用现场清单中的命令。[出图脚本](render_figures.py) · [现场实测与快速演练清单](../12.27现场实测与快速演练清单.md)

~~~powershell
.\.venv\Scripts\python.exe docs/report/figures/render_figures.py
~~~
