# 实机数据示例

两个 `scan-*` 目录是原始实机扫描和对应（12 月 15 日包含 H94 历史重算）的输出选取副本。保留数值和质量状态，不包含完整串口报文、设备环境元数据或个人路径。

| 文件 | 含义 |
|---|---|
| `raw.csv` | 逐条接收的测量记录，`quality=0` 表示有效原始读数 |
| `points.csv` | 截面统一主轴坐标与来源标记，单位 mm |
| `sections.csv` | 截面质量、有效角位、等效径、拟合径和残差 |
| `summary.json` | 测量段、试验估算、插值和缺路说明；请检查 `trial_only` 与 `result_valid` |
| `model.ply` | ASCII PLY 顶点与三角面（mm） |

`paper-calibration-captures/` 保留标定配置引用的原始白纸 `capture.json` 记录。

**用途：** 验证既有采集与重建链路，供阅读和离线分析。这里不是完整的程序会话目录，不能直接用于严格的全报文回放（请使用 `host/handoff/examples/` 中模拟向量）。数据不代表通过正式精度验收。
