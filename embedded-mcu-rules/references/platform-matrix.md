# 平台能力分层矩阵与误报豁免

在套用 D1–D10 规则前，先按目标架构与角色确定适用能力，避免跨平台套用产生误报。

## 一、平台能力分层矩阵

| 检查域 | Cortex-A7 + FreeRTOS (SoC PS) | Cortex-M4F + RT-Thread | Cortex-M7 裸机 | Cortex-M BootLoader |
| --- | --- | --- | --- | --- |
| 内存 / 地址域 | MMU、页表（`STRONG_ORDERED`/Device）、多模式栈（IRQ/SVC/ABT/SYS） | SRAM/Flash/MPU、受控堆（LVGL/RTOS） | 多 RAM 域（DTCM/AXI SRAM）、MPU、ECC | 分区边界、保留 `.boot_handoff`、默认静态分配 |
| Cache / DMA | 架构行对齐（常见 64B）、`__DSB`、确认 DMA 通路是否激活 | 通常无 D-Cache（按片确认） | D/I-Cache + 32B 对齐 + Non-Cacheable DMA 区 | 跳转前按核能力 Clean/Invalidate/关闭 Cache |
| 并发与中断 | GIC 优先级（注意 `portPRIORITY_SHIFT`）、RTOS 锁、FPU 移植层核对 | RTOS 锁/原子快照、NVIC、`BASEPRI` | NVIC 分级、`PRIMASK` vs `BASEPRI` 急停隔离 | 入口核对线程模式/特权态/栈指针，禁带挂起中断跳转 |
| 看门狗 | 多任务健康聚合 + 异常停机前物理安全态 | 业务进展聚合（禁仅靠 Idle 盲喂，禁强杀重建） | 主循环/步进进展聚合 + NMI 安全切断 | 分阶段预算（擦除/全槽 CRC 喂狗）+ 掉电恢复 |
| 启动与交接 | FSBL 与 PS 应用初始化边界（防 DDR 运行中自复位）、VBAR 32B 对齐 | 承接 BL 向量/时钟/WDT 契约、确认驱动注册未裁剪 | 承接 BL 向量/ECC/Cache 契约、防 DEVKIT stub 进 PROD | 10 项 Cortex-M 跳转验收清单 + 最终镜像复制表核验 |

## 二、编译器保留 RAM（UNINIT / NOLOAD）差异

| 工具链 | 常见踩坑 | 推荐写法 | 终局验证依据 |
| --- | --- | --- | --- |
| Keil AC6 (`armclang`) | 仅给 `__CC_ARM` 写 `zero_init`，导致 AC6 落为 `SHT_PROGBITS`（`Data RW`），`__scatterload_copy` 启动时用全 0 覆写保留区 | 段名以 `.bss.` 开头（如 `.bss.boot_handoff`）使其成为 `SHT_NOBITS`，配 scatter `UNINIT` | 解析最终 Map 与 HEX 的 `Region$$Table`，确认无复制/清零项触碰保留地址 |
| Keil ARMCC 5 (`armcc`) | 未配 `UNINIT` 仍被 ZI 清零 | `__attribute__((section(".bss.boot_handoff"), zero_init))` + scatter `UNINIT` | Map 显示 `Zero RW` 且位于 `UNINIT` 执行域 |
| ARM GCC (`arm-none-eabi`) | 仅加 section 未在 `.ld` 标 `(NOLOAD)` | `__attribute__((section(".boot_handoff")))` + `.ld` `(NOLOAD)` | `readelf -S` 为 `NOBITS` 且不在 `.data`/`.bss` 初始化区间 |
| IAR (`iccarm`) | `.icf` 缺 `do not initialize` 或缺必要栈段（如 `SYS_STACK`） | `__no_init` + `.icf` `do not initialize { section .noinit };` | 核对 `.map` 中所有必需栈段 Limit 非 0 且初始化表不触碰 |

## 三、常见误报豁免清单（禁止直接判 `FAIL`）

以下情形须结合证据判 `PASS`、`N/A` 或降为 `REVIEW`：

1. **4 类循环区分**：任务/主调度循环、故障停机待复位循环豁免超时要求；仅对硬件标志位、总线传输、DMA 停机与协议会话轮询要求有界超时。
2. **官方 DFP / RM 溯源的硬件配置**：例如 GD32H7 在 600 MHz 配置下使用 `RCU_APB2_CKAHB_DIV1`（300 MHz）且用 `SYSCFG_SRAMCFG1_TCM_WAITSTATE` 而无 `FMC_WS`——以本机 DFP/手册核实为准，不按 STM32 惯例误报。
3. **未激活通路与裁剪代码**：源码存在 DMA 默认结构或日志函数，但配置宏关闭（如 `hasDma=0`、`HW_V3_PROTO_ENABLED` 排除）或链接器 Map 已证实被移除时，活跃路径判 `N/A` 或仅记源码待清理 `REVIEW`。
4. **条件性底层序列**：
   - 极短不可分割的硬件安全提交区使用 `PRIMASK`（防止切 `BASEPRI` 后被急停抢占返回时重拉输出）标 `REVIEW`；
   - BL 与 App 显式约定完全一致时钟树且参数经核对相同时，未退 HSI 标 `REVIEW`；
   - 单发送所有者下先置 `tx_in_flight` 再发起 DMA 发送并由完成回调清态的同步模型无竞态。
5. **上游未修改第三方库**：不对未改动的厂商 HAL、FreeRTOS/RT-Thread 内核或 LVGL 上游源码刷屏，仅审计项目自有移植层、配置文件与驱动适配层。
