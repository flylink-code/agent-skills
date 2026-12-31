# 更新记录

## [0.1.1] - 2026-12-31

- 增强 `check_mcu_artifacts.py` 的 IAR `ENTRY LIST` 与无表头摘录解析：支持 `-- Gb/Lc/Wk - Linker created -` 符号（如 `SYS_STACK$$Limit`）、跨两行折行符号（含 `{Abs}` 与首行折行）及 UTF-8 BOM 剥离；严格锚定对象尾列与 Keil 大小列，并对截断/损坏目标记录返回 `2 BLOCKED`；新增 `--map-require-nonzero-symbols` 与 `--addr-bits {32,64}`（默认 `32`）。
- 重构 `scan_mcu_hotspots.py` `MCU-ISR-001` 为 C/C++ Phase 2 续行拼接 + 跨行词法作用域 + 启发式条件编译分支状态集扫描器：保留字符常量与物理行号，支持宏传递值依赖与 `##` 拼接失效（区分 `defined()` 存在性）、C++ 模板比较/移位/花括号初始化、GCC 组合属性及 `MAX_PP_STATES` 溢出优先保留与告警。
- 补全 `SKILL.md` 两脚本的退出码语义、IAR 摘录支持范围及状态溢出人工复核边界说明。

## [0.1.0] - 未发布

- 首次建立跨平台嵌入式 MCU 与 BootLoader 工程规范技能：整合 Cortex-A7/FreeRTOS、Cortex-M7 裸机、Cortex-M4F/RT-Thread 与三板双镜像 BootLoader 实证，提供 Phase 0 + D1–D10 红线、平台能力矩阵、10 项 Cortex-M 跳转清单及确定性产物/热点检查脚本。
