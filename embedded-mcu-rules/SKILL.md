---
name: embedded-mcu-rules
description: >-
  Use when developing, reviewing, or auditing bare-metal, FreeRTOS, RT-Thread, or BootLoader MCU firmware for runtime reliability, DMA/Cache/ECC safety, power-loss NV/OTA, and ELF/Map/HEX artifact checks. 适用于单片机/嵌入式固件开发与红线审核；不重复代码排版规范（见 coding-standard）。
metadata:
  version: "0.1.1"
---

# embedded-mcu-rules · 嵌入式 MCU 与 BootLoader 工程红线

面向裸机、FreeRTOS、RT-Thread 与 BootLoader 固件（Cortex-M / Cortex-A / 常见 MCU/SoC PS 端）的运行期可靠性红线与确定性产物门禁。**不重复**代码格式、命名与注释规范（归 `coding-standard`）；嵌入式 Linux / Android / 鸿蒙 / 麒麟请使用对应系统技能。

## Phase 0：先锁定构建上下文与产物基线

开展任何审核或高风险改动前，必须先核对以下事实，禁止脱离编译上下文仅凭源码全文检索下结论：

1. **目标矩阵**：芯片型号、内核（是否带 D-Cache/MPU/FPU/ECC）、RTOS 或裸机、编译器与优化等级（GCC / AC6 / ARMCC5 / IAR、`-O0` 与 `-O2` 差异）。
2. **有效编译集合**：核对工程文件（`.uvprojx`/`.ewp`/`CMakeLists.txt`）、生效宏定义与链接器裁剪表——已被宏排除或链接器移除的符号不按活跃运行路径判阻断。
3. **产物溯源**：核对仓库 `HEAD`、子模块 gitlink 与本地 Map/ELF/HEX 的归属关系。Git 忽略的本地旧产物仅作现状佐证，不得宣称为当前 `HEAD` 的可复现构建证据。

平台分层与编译器差异见 [references/platform-matrix.md](references/platform-matrix.md)。

## D1–D10 跨平台核心红线

### D1 `EMB-WAIT` · 严禁无界硬件死等
- 所有硬件标志位、外设总线（SPI/I2C/UART/Flash/时钟稳定）、DMA 停机（`CHEN==0`）与协议会话轮询必须有界超时、错误码传播与退路；驱动超时严禁静默返回 `0xFF` 或成功。
- 协议/救援会话仅在**有效协议进展**时刷新活动计时，且须设无有效进展的总截止时间（防总线噪声或无关帧无限续命导致外层无法退出）。
- **豁免**：区分 4 类循环——任务/裸机主调度循环、安全停机等待复位循环、`while(1)` 等 WDT 复位豁免，不对主循环误报。

### D2 `EMB-MEM` · 内存确定性与栈水位
- 内存分档：硬实时裸机与 BootLoader 默认运行期零 `malloc`；RTOS/GUI 受控堆必须检查 `NULL`、在失败分支释放已申请对象，且禁将可能为空的设备对象传入后续驱动。
- 严禁 VLA、`alloca()` 与无界递归；栈预算须覆盖中断栈（IRQ/SVC/MSP）、任务栈及编译器调用图（如 `.htm` 静态深度含 `Unknown` 间接调用时须留足裕量）。

### D3 `EMB-CONC` · 并发、中断与 FPU 上下文
- ISR 与主循环/线程共享多字段状态（如按键位图、控制快照）必须以临界区/锁/单字原子快照整体发布，单加 `volatile` 不足以防撕裂。
- 区分 `PRIMASK` 与 `BASEPRI`：普通队列拷贝勿长期全局关中断阻塞 P0 硬急停；但在不可分割的硬件安全提交区，不可机械把 `PRIMASK` 改 `BASEPRI`（若改须配套急停代次号复核与提交作废）。
- RTOS 浮点任务必须核实移植层实际上下文保存策略（例如部分 ARM_CA7 FreeRTOS 移植层无视 `configUSE_TASK_FPU_SUPPORT=2`，仍要求任务显式调用 `vPortTaskUsesFPU()`）。

### D4 `EMB-HW` · DMA、Cache、MPU、ECC 与硬件完成判据
- 按 4 项独立核验，不混为一谈：① DMA 可达内存域（依目标芯片与 DMA 主设备总线矩阵核实，如避开不可达 DTCM）；② Cache 属性与架构行对齐（如 M7 32B / A7 64B）及 Clean/Invalidate；③ 带 ECC SRAM 的冷上电首次访问按目标参考手册规定的 ECC 粒度刷洗（如部分 M7 为 64-bit）；④ 软复位 vs 冷上电保留范围。
- **硬件执行完成判据**：DMA 驱动的执行机构（步进脉冲、高速外设）结算状态时，必须核验**全部 DMA 通道完成 + 剩余计数为 0 + 无错误标志**，严禁仅凭定时器更新中断结算步数。
- 停止或重配 DMA 前必须等待通道使能位（如 `CHEN`）清零（带超时），防急停临界点残留写入。

### D5 `EMB-REG` · 硬件事实锚定与初始化时序
- 寄存器偏移、时钟分频、Flash 等待周期与 Errata 必须对照仓内现行头文件 / 官方 DFP / 参考手册 / 原理图 / PL RTL 溯源，禁止凭记忆手写魔数地址。
- 时钟源切换与外设初始化必须检查返回值；回退时钟源未稳定或切换失败时，严禁关闭当前活动时钟源。

### D6 `EMB-SAFE` · 时间回绕、无符号边界与防御控制流
- 计时超时统一使用无符号差值：`(uint32_t)(now - start) >= timeout`。
- 地址区间边界检查严禁在未校验 `addr >= end` 前计算 `end - addr`（防无符号下溢回绕绕过长度保护）；数组与定长非 `\0` 缓冲区必须**先判界再解引用**。
- 状态机 `switch` 必有 `default:` 迁入安全态；非 `void` 硬件/存储/发送函数返回值必检查。

### D7 `EMB-FAULT` · 看门狗健康聚合与物理安全态
- 禁止仅靠 Idle 调度或无条件定时循环盲喂狗；看门狗必须聚合关键业务线程/主循环的真实进展心跳。禁用“强杀并重建业务线程”类恢复模式（如 `syswatch mode 2`），不可恢复故障优先安全切断后硬件复位。
- IWDG 窗口核算须采用实际重载 `(RLR + 1)`、最坏 LSI 频偏与最坏不可抢占/Flash 擦除耗时。
- 在存在危险执行机构或安全输出的工程中，当前架构支持的不可恢复异常（Cortex-M 的 `HardFault`/`MemManage`/`BusFault`/`UsageFault`/`NMI_Handler`，Cortex-A 的 `Undef`/`Data/Prefetch Abort`，以及 `configASSERT`）必须接入物理安全切断（禁默认死循环绕过安全态），且异常回调栈耗不得超过异常栈预算。

### D8 `EMB-NV` · 非易失存储与 OTA 掉电安全
- 关键配置/双页元数据更新必须先对**临时候选副本**执行擦写、回读与校验，全部成功后再发布到运行时 RAM 状态；严禁落盘失败后残留被污染的 RAM 状态供后续续传复用。
- 严格区分**瞬时可重试 I/O 错误**与**确定性空白/CRC 损坏**：瞬时读错严禁静默回退陈旧页、严禁触发擦除下载槽头、严禁扣减出厂恢复次数。
- 长耗时操作（如全槽 CRC 校验、扇区擦除）循环内须按块喂狗；写 Flash 前做脏检查防高频磨损。

### D9 `EMB-BOOT` · 启动链、保留 RAM 与跳转交接
- 保留 RAM（`.boot_handoff` / `UNINIT` / `NOLOAD`）不以源码属性宏为终局判据，必须以**最终镜像的 ELF 段类型、Map 与启动复制表（AC6 `Region$$Table` / GCC DATA-BSS 初始化范围）零重叠**为准。
- 向量表按架构分别核验：Cortex-A 核查 VBAR 32B 对齐；Cortex-M 核查 VTOR 基址对齐（≥128B 且为 2 的幂）、`MSP` 8B 对齐、`ram_start < MSP <= ram_end - reserved`（严格 `>` 防首次压栈越界）及 `Reset_Handler` Thumb 位与代码区范围合法。
- 消费 `STAY_IN_BL` 仅允许独占软件复位白名单（禁 `POR|SOFT` 混合复位误触发），独立救援入口须先清除并校验残留 handoff。
- BootLoader → App 跳转与双镜像 OTA 详规见 [references/bootloader-jump-ota.md](references/bootloader-jump-ota.md)。

### D10 `EMB-CONTROL` · 控制闭环时限与量产构建门禁
- 串审传感采样 → 锁等待 → 保护仲裁 → 硬件禁止/急停输出的端到端最坏时延与采样年龄。
- 量产（`PROD`）构建门禁必须阻止外挂 Flash/关键外设占位 stub 链接进发布镜像，并确认核心驱动注册 API 与异常钩子未被链接器静默裁剪。

## 确定性自检脚本

脚本纯 Python 3 标准库实现，只读零写入：
- `check_mcu_artifacts.py` 退出码：`0` 通过、`1` 发现阻断违例、`2` `BLOCKED`（非法参数、文件缺失、损坏/截断记录、地址歧义/超目标位宽或证据不足）。IAR 符号解析支持 `*** ENTRY LIST`、`Entry Address Size Type Object` 表头及无表头摘录（IAR 保留 RAM 证明暂未实现，传 `--reserved-range` 返回 `2 BLOCKED`）。
- `scan_mcu_hotspots.py` 退出码：`0` 无 `BLOCK`（可能含 `REVIEW` 或无源码时 `N/A`）、`1` 非法豁免 `BLOCK`、`2` 路径/用法错误。条件编译采用启发式有界状态集分析；若输出 `MAX_PP_STATES` 溢出 `REVIEW` 告警，须对相关 ISR 路径人工复核。

```powershell
# 1a. Keil/GNU 最终产物校验（保留 RAM 零重叠、Cortex-M 向量表对齐与边界、App↔BL 分区一致、量产符号防裁剪）
python -I -B <skill>/scripts/check_mcu_artifacts.py `
  --map build/app.map --hex build/app.hex `
  --reserved-range 0x2001FFE0:0x20 `
  --vector-hex build/app.hex --app-base 0x08010000 --ram-start 0x20000000 --ram-end 0x20020000 --reserved-top 0x20 --flash-end 0x08100000 `
  --pair-file app/fal_cfg.h=bl/fal_cfg.h `
  --map-require-symbols hw_v3_app_register_flash --map-forbid-symbols bsp_ext_flash_stub

# 1b. IAR Map 符号与向量表对齐校验（支持非零栈段核验；--addr-bits 默认 32，64 位目标传 64）
python -I -B <skill>/scripts/check_mcu_artifacts.py `
  --map build/ps.map --map-require-nonzero-symbols 'SYS_STACK$$Limit' --vector-align '_freertos_vector_table=32'

# 2. 源码热点初筛（启发式规则均报 REVIEW，非法豁免报 BLOCK；支持 // mcu-rules: allow <ID> reason: ...）
python -I -B <skill>/scripts/scan_mcu_hotspots.py <src_dir> --format text
```

## 审核状态与证据口径

审核状态与严重度 `P0–P3` 严格解耦：
- `PASS`：经源码/产物/单测实证满足红线。
- `FAIL`：存在明确违反证据，附文件:行号、根因、影响与修复条件。
- `REVIEW`：条件性风险或需结合调用链/芯片手册人工复核，不作误报阻断。
- `N/A`：该硬件特性或路径在当前目标未启用（须给配置依据）。
- `UNVERIFIED`：缺少芯片选型、目标构建或实板测量；所有电气波形、ECC 冷读、最坏擦除耗时与真机掉电一律标 **待上板**。

## 反模式

- ❌ 仅凭源码写有 `UNINIT` 宏就放行 `.boot_handoff`，不检查最终 Map/HEX 启动复制表。
- ❌ 仅跑通 PC 宿主仿真单测或 DEVKIT 占位构建，就宣称实板与 OTA 闭环通过。
- ❌ 对未修改的上游第三方库（HAL/RTOS/LVGL）批量刷屏告警，淹没自有适配层真缺陷。
- ❌ 不分循环类型把 RTOS 常驻任务 `while(1)` 当成死等拦截。
