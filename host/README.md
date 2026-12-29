# 上位机 | LogMeter Desktop

Python/PySide6 上位机，源自 2026-12-15 H94 手动偏置修订版。提供模拟采集、实物串口连接、数据落盘、历史回放、标定、几何拟合、点云/网格预览及导出。

## 安装与运行

推荐 Python 3.11/3.12，安装 `requirements.txt` 中的锁定依赖。Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py --simulate
```

无需硬件即可进行命令行模拟（请使用虚拟环境中的 Python）:

```bash
python main.py --headless --points 36 --repeats 2
python main.py --headless --shape eccentric
python main.py --headless --fault crc
python main.py --import-example
python -m unittest discover -s tests -v
```

默认输出 `results/`，不纳入版本管理。真实串口模式需先独立检查机械安全、接线、通信与实际标定，不应直接运行未检查设备。

## 核心模块

- `logmeter/acquisition.py`：采集会话及可靠传输状态机；重复帧处理、异常终止与落盘。
- `logmeter/protocol.py` / `wire_reference.py`：协议编码、解析、CRC、帧校验。
- `logmeter/calibration.py` / `calibration_wizard.py`：标定配置、白纸采样与偏置估计。
- `logmeter/geometry.py`：校正距离转坐标、截面质量、圆拟合、体积与直径估算。
- `logmeter/gui.py` / `workers.py`：GUI、后台任务、历史重算及展示。
- `logmeter/simulator.py`：圆柱、偏心圆柱、非规则轮廓及故障注入。
- `handoff/`：[LOG V1 协议与示例](handoff/上位机需求与通信协议V1.0.md)。

历史标定文件保留原始测量数值；仅将绝对目录改为仓库内相对来源路径。H94 配置为试用参数，`verified=false`。实物缺路与校正偏差必须独立核查。示范数据在 `../examples/`，是用于检查原始记录与已有重建输出的选取副本，并非完整的会话回放目录。

最新源码保留主要功能与测试。Windows 安装包与临时打包脚本、运行环境、私有联调记录未收录。
