# 原木直径测量与三维重建装置 | STM32 Log Diameter Scanner

基于 STM32F103、VL53L0X 多通道 ToF 测距及 Python/PySide6 的非接触式测径原型。通过旋转样件获取多个轴向截面的周向轮廓，在上位机完成数据采集、标定、圆拟合与三维点云重建。

**Course design · Embedded systems / Sensor integration / Desktop software · 2026.09–2026.12**

<p align="center"><img src="docs/images/prototype.jpeg" width="76%" alt="原木测量装置实物原型"></p>
<p align="center"><em>实物原型：旋转夹持机构、步进电机与多通道传感器板（团队成果）</em></p>

## 工程成果

| 模块 | 实现与验证 |
|---|---|
| STM32 测控固件 | PCA9548A 逐路选通，8 路 VL53L0X 设计容量；电机到位与停稳采样状态机、超时及通道异常处理 |
| 串口通信 | LOG V1、115200 baud、8N1、CRC-16/CCITT-FALSE，序号校验与逐条确认，先落盘再确认，支持停止、心跳与重传 |
| 上位机 | PySide6 GUI、逐路偏置标定、历史回放、多截面拟合、三维可视化及 CSV/JSON/PLY 导出 |
| 实机联调 | 代表性实机扫描：72 角位、1,752 条串口记录、6 路有效通道、432 个重建点；另一轮 7 路在线、504 点 |
| 软件验证 | 本次整理后重新运行 73 项 Python 自动测试，全部通过；36 角位、双次采样的无硬件模拟生成 592 条记录 |

以上实物测试用于验证采集与重建链路，**不代表设备已通过尺寸精度验收**。8 路为设计容量，物理联调实际为 6–7 路在线；邻路估计点不计入实测点数。详见 [工程验证](docs/engineering-notes.md)。

## 系统架构

```mermaid
flowchart LR
    A[旋转夹持机构] --> B[STM32F103]
    C[VL53L0X × 8 设计通道] --> D[PCA9548A I²C 多路复用]
    D --> B
    B -->|LOG V1 / UART| E[Python / PySide6 上位机]
    E --> F[校正与原始落盘]
    F --> G[截面轮廓 / 圆拟合]
    G --> H[三维点云 / PLY 导出]
    E -->|参数 / START / STOP / 确认| B
```

主控板负责运动控制、逐通道测距和可靠传输；上位机负责可视化、标定、几何计算、数据保留与状态反馈。测距数据保留原始记录，校正与重算独立保存，便于追溯。

<p align="center"><img src="docs/images/point-cloud.png" width="55%" alt="实机历史测量数据重算点云"></p>
<p align="center"><em>历史实机数据重建预览（H=94 mm；联调估算，不是精度验收）</em></p>

## 我的职责

这是团队课程设计。本人主要负责 **STM32 主控程序、Python/PySide6 上位机开发、焊接及系统联调**，包括协议对接、采集状态机、测量数据处理、可视化和异常排查。队友负责 PCB 绘制与打样、机械结构设计及装配等工作；两类板卡各经历两版迭代，整机结果属于团队共同成果。

## 快速体验（无需连接硬件）

推荐 Python 3.11 或 3.12，Windows/macOS/Linux 的命令行模拟均不需要实物设备；GUI 还需要桌面图形环境。

```bash
cd host
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python main.py --headless --points 36 --repeats 2
python -m unittest discover -s tests -v
```

启动图形界面：`python main.py --simulate`。请先使用模拟模式；实物模式仅适用于已完成独立接线、安全停机与标定检查的设备。

## 仓库导航

| 目录 | 内容 |
|---|---|
| [`firmware/`](firmware/) | STM32F103 Keil 工程、主控代码、协议测试及第三方测距库 |
| [`host/`](host/) | Python/PySide6 应用、LOG V1 协议、配置、模拟器和自动测试 |
| [`examples/`](examples/) | 经筛选的两次实机扫描数据、PLY 重建结果与白纸标定记录 |
| [`docs/`](docs/) | 工程验证、系统展示与技术说明 |

### 实机数据与验证边界

- [2026-11-23 原始测量及重建](examples/scan-2026-11-23/)：6 路在线，72 个周向角位，1,752 条唯一 DATA，432 个重建点。
- [2026-12-15 历史实机数据与 H94 重算](examples/scan-2026-12-15/)：7 路在线，584 条唯一 DATA，504 个重建点；另有 72 个邻路估计显示点，不计入实测来源点。
- 设备版本 1.1.3 新增实体按键及双次采样，留有历史 Keil 构建和软件验证记录；上述实机日志不能用于证明该版本全部新增功能已实物验收。

## English summary

A non-contact log-diameter measurement prototype integrating STM32F103, a multiplexed VL53L0X array, closed-loop stepper positioning, a CRC-protected serial protocol, and a Python/PySide6 desktop application for calibration, contour fitting and 3D reconstruction. My responsibilities covered firmware, host software and integration/debugging. Actual hardware trials achieved 432 reconstructed points from 6 active channels and 504 points from 7 active channels, respectively; these are integration results rather than certified metrology accuracy.

Third-party Pololu VL53L0X driver attribution and license are retained under `firmware/ThirdParty/Pololu/`. This is a curated engineering portfolio snapshot, not a full course submission or a commercial measuring instrument.
