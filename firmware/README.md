# STM32F103 固件

`1.1.3-PARTIAL` 课程设计版本，Keil 工程 `VL53L0X_PARTIAL_TRIAL.uvprojx`。

- I²C：PCA9548A（0x70）逐路选通；VL53L0X（0x29）逐通道测距。
- 通过 USART3 对接 Emm 闭环步进驱动：发位置指令，获取反馈并等待停稳，再进行测距。
- LOG V1 主机串口 115200/8N1，CRC 校验、心跳、序号和确认机制。
- 通道隔离、测距超时、运动故障及停止处理；1.1.3 新增 PA0/PA1 实体键、20 ms 去抖与 R2 双次采样。

可以在安装对应 STM32F1 Device Pack 的 Keil MDK 中打开工程检查/构建。历史发布构建记录显示 0 错误、0 警告；本次发布整理没有重新烧录或实机测试。用 `tests/test_log_v1.py --help` 查看协议测试脚本所需的 ARM 工具链及参数。详细接线与版本说明见同目录原始文档。

第三方 Pololu VL53L0X 驱动、来源说明和许可证保留在 `ThirdParty/Pololu/`。PCB 与机械结构为团队成果，此仓库不发布团队原始 CAD/EDA 工程，亦不包含 Keil IDE 二进制文件。
