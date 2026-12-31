# BootLoader 跳转、掉电安全 OTA 与故障注入指南

## 一、Cortex-M 10 项跳转验收清单

BootLoader 跳转至 App 前逐项核验（不强求一刀切退 HSI，按第 8 项建立显式时钟契约）：

1. **入口上下文**：确认处于 Thread Mode、特权态与预期活动栈（MSP）。
2. **镜像完整性与状态**：校验 App 头部魔数、板型、长度、CRC/哈希与双槽状态机允许启动。
3. **向量表几何**：校验 `initial_sp` 8 字节对齐、`ram_start < initial_sp <= ram_end - reserved`（严格 `>` 防首次向下压栈越界）；校验 `reset_handler` Thumb 位为 `1` 且落在合法 App 代码区间。
4. **看门狗交接**：明确交接后硬件 WDT 是否已在运行及 App 最早接管喂狗的时间预算。
5. **外设与传输静止**：确认最后一帧应答在线路上完成发送（`TC` 置位且带超时）后再停外设；停止全部 DMA 并等待 `CHEN == 0` 确认无在途总线写。
6. **中断彻底静默**：停 SysTick 并清 `CTRL`/`LOAD`/`VAL`；对全部 `NVIC->ICER[n]` 与 `NVIC->ICPR[n]` **写 `0xFFFFFFFFU`（写 1 禁用/清挂起，切忌写 0）**，并在 `SCB->ICSR` 置位 `PENDSVCLR`/`PENDSTCLR` 清除内核挂起。
7. **Cache / MPU 维护**：按内核能力执行 D-Cache Clean & Invalidate、关闭 D/I-Cache 与 MPU，并确保 `.boot_handoff` 交接数据对后继镜像可见。
8. **时钟交接契约**：优先退回安全内部时钟（HSI/IRC）再跳转；若约定保持 PLL 交接，必须核验双方时钟树配置完全一致并处理晶振失效退路。
9. **FPU 与特权寄存器清理**：在**无栈裸汇编跳板**内先清除 `CONTROL.FPCA` 与 `CONTROL.SPSEL` 并执行 `ISB`，再关闭 `SCB->CPACR`（严禁在 C 栈帧先关 `CPACR` 再清 `CONTROL` 诱发 NOCP UsageFault）。
10. **屏障切换与跳转**：明确 `PRIMASK`/`BASEPRI`/`FAULTMASK` 交接策略（通常关中断交接或按契约清 `BASEPRI`/`FAULTMASK`），执行 `DSB` + `ISB`，设置 `SCB->VTOR = app_base` 后再次 `DSB` + `ISB`，装入 `MSP = initial_sp` 并跳转到 `reset_handler`。

## 二、双页元数据与 OTA 掉电安全铁律

1. **先落盘回读，再发布 RAM 状态**：
   - 更新 `RECEIVING`、`COMMITTED`、`TRIAL`、`CONFIRMED` 等状态时，必须写入临时候选结构体 → 擦写备用元数据页 → 回读校验 CRC 与字段一致 → 成功后再原子覆盖运行时 `p_rt->meta`。
   - 失败时保持原 `p_rt->meta` 不变，严禁同会话重发带 `resume` 标志的报文命中污染后的 RAM 状态直接擦槽。
2. **错误三分类**：
   - **瞬时可重试 I/O 错**（总线忙、SPI 超时、读错重试耗尽）：保留现有槽与元数据，上报 I/O 故障，**严禁**回退陈旧元数据页、**严禁**擦除下载槽头、**严禁**扣减 `factory_retry_left`。
   - **确定性数据损坏**（I/O 读成功但魔数/CRC 不匹配）：按状态机隔离并记录原因。
   - **持久化失败**：中断当前破坏性步骤，禁止继续擦写目标槽。
3. **救援通道与复位原因**：
   - 仅独占软件复位白名单（排除 `POR`/`BOR`/`IWDG`/`PIN` 混合位）可消费 `.boot_handoff` 的 `STAY_IN_BL`。
   - 独立救援入口必须无条件先清除并复核旧 `.boot_handoff`。
   - 救援入口必须确保串口先完成安全默认波特率初始化（防止 WDT 配置失败先跳救援造成失声死循环）。
   - OTA 内层会话必须提供显式 BSP 故障中止回调（如 `is_fatal_latched`），且无关命令/噪声字节严禁刷新会话超时与无限喂狗。

## 三、主机虚拟 Flash / UART 故障注入必测矩阵

复杂状态机仅靠静态扫描无法穷尽，建议每套 BootLoader 在宿主单测强制覆盖以下 9 类故障注入：

| 序号 | 故障注入场景 | 必须断言的行为 |
| --- | --- | --- |
| 1 | 双页 meta 最新页持续读错、旧页合法 | 返回 I/O 错误，严禁静默回退旧页或覆写最新页 |
| 2 | META 首次提交擦写失败后，同会话重发同 META（带 resume） | 严禁置位 `receiving_persisted` 或擦除目标槽 |
| 3 | `TRIAL` 耗尽 + factory 预检发生瞬时读错 | 严禁扣减 `factory_retry_left` |
| 4 | Pass1 读取下载槽发生瞬时读错 | 严禁擦除下载槽首扇区 |
| 5 | META 阶段锁存硬件故障并触发故障退出 | OTA 内层会话与外层救援均在有限时间内退出 |
| 6 | Ymodem / 协议会话持续灌入非协议噪声或无关帧 | 达到总截止时间退出，不无限喂狗 |
| 7 | `wdt.configure` 失败进入救援 | 串口可正常输出告警并按契约退出或安全复位 |
| 8 | 版本串 24 字节无 `\0` 终止、以及带数字前缀版本串 | ASan/UBSan 无越界读，版本号不截断回绕 |
| 9 | 运动/外设多通道 DMA 单通道出错或剩余计数非 0 | 禁止结算成功步数，立即锁存故障并安全切断 |
