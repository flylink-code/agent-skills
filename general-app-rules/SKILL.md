---
name: general-app-rules
description: >-
  Use when developing, reviewing, or auditing Qt/C++ industrial host apps, Python embedded test/ops tools, C11/Rust/Go CLI tools, or device-control applications for lifecycle, concurrency, I/O, atomic storage, and offline reliability. 适用于上位机、产测工具与通用应用软件开发审核；不重复 C/C++ 格式规范或 SVG 调试原型流程。
metadata:
  version: "0.1.0"
---

# general-app-rules · 工业上位机、测试工具与通用应用工程红线

面向 Qt/C++ 工业上位机、Python 嵌入式测试/产测/运维工具、C11/Rust/Go CLI 与通用应用的运行期可靠性红线与低误报静态门禁。**不重复** C/C++ 排版命名规范（见 `coding-standard`）、SVG 硬件拓扑原型设计流程（见 `hw-debug-host`）及 MCU/Linux 内核规则（见 `embedded-mcu-rules` / `embedded-linux-rules`）。

## 10 条跨语言通用核心红线

1. **事件循环与交互预算**：UI 线程、主事件循环与实时调度线程不得执行可能超过交互预算的同步 I/O、进程等待或重计算；所有外部等待必须有界。
2. **后台任务全生命周期**：每个后台线程、协程与子进程必须有唯一所有者、显式停止入口、唤醒机制、完成证据与退出总期限；禁止静默孤儿线程与无界退出等待。
3. **并发同步与过期结果丢弃**：条件变量的等待谓词与退出标志必须在同一把互斥锁下更新与复核（防丢失唤醒死锁）；异步或自动重连回调提交状态前，必须经互斥锁、单线程事件循环/串行执行器或原子代次发布等同步机制复核对象存活、会话代次与设备身份。
4. **外部 I/O 健壮性**：串口、SPI、Socket、SSH 与子进程必须显式处理短读、短写、分片、`EINTR`/瞬时阻塞、超时、取消、断连与部分完成；结果不得仅凭“已发出”推定成功。
5. **非幂等与结果未知（`outcome_uncertain`）**：严格区分幂等查询与有物理副作用动作（写 Flash、重启、上电、运动）；传输中断或应答丢失致结果未知时严禁盲目重试，须先取证对账。
6. **资源与句柄所有权**：明确创建、借用、转移、释放与跨进程继承（如 `O_CLOEXEC` / 继承 `flock` FD）的所有权边界；异常与提前返回路径必须确定性释放。
7. **持久化与原子落盘**：关键配置、坐标、测试记录与 OTA 账本必须校验写入长度与刷盘结果，采用“独占临时文件 → 刷盘 → 原子替换（及必要时目录同步）”防止掉电毁坏旧文件；解析关键持久化文件时拒绝重复关键键。
8. **错误传播与退出码契约**：致命启动失败严禁返回退出码 `0`；多通道关停/批量操作必须保留逐项结果并传播部分失败；清理/可选遥测与核心业务路径的异常捕获须分层处理。
9. **实证与测试隔离**：无有效执行证据不得判 `PASS`（空步骤列表或全 `skipped` 严禁误判通过）；严格区分「源码静态审核」「离线单测/仿真」「待上板/真机」；自动化测试须隔离数据目录，禁止污染生产库。
10. **离线确定性与输入边界**：工业离线程序不得硬编码隐式公网依赖（如外网 NTP/CDN）或明文凭据；可复现打包须锁定依赖版本；外部输入与路径拼接必须经类型校验、结构化参数（禁裸 shell 拼接）与根目录归属校验。

## 按技术栈按需加载参考指南

| 场景 | 必读参考 | 核心内容 |
| --- | --- | --- |
| 控制硬件/产测/上下电/重连/人工步骤 | [references/device-operation.md](references/device-operation.md) | 硬件动作前置校验、三态结果、四阶段证据、代次防覆盖、防空步误过 |
| Qt 6 / C++ 工业上位机 | [references/qt-cpp.md](references/qt-cpp.md) | 线程退出图、`QTimer::singleShot` 生命周期、OpenGL/Qt6 链接门禁与精准豁免 |
| Python 嵌入式测试/产测/运维脚本 | [references/python-tools.md](references/python-tools.md) | 零 `.pyc` 检查、`subprocess` 超时、SQLite/PyWebView 收尾、测试隔离 |
| CLI 工具 / C11 POSIX / Rust / Go | [references/cli-rust-go.md](references/cli-rust-go.md) | CLI 退出码与 `stdout` 校验、C11 实证、Rust/Go 草案（标 `UNVERIFIED`） |

## 静态门禁分级、豁免与执行入口

- **分级**：`BLOCK`（确定违反启用规则） / `REVIEW`（需结合调用链人工复核，不误报阻断） / `INFO`（现代化提示）。
- **退出码**：`0`（无 `BLOCK` 且无失效豁免） / `1`（存在 `BLOCK` 或失效豁免） / `2`（配置错误或输入缺失）。
- **行内豁免语法**（必须附有效规则编号与非空原因，脚本会校验失效豁免）：
  ```cpp
  // app-rules: allow QT-CONC-001 reason: finished 回调直接更新互斥锁保护计数
  ```
  ```python
  # app-rules: allow PY-PROC-001 reason: 交互式人工诊断命令由终端用户控制超时
  ```

所有检查脚本纯 Python 3 标准库实现，**严格只读零写入**（纯内存 `compile()` + `ast.parse()`，绝不生成 `__pycache__`，绝不导入目标工程模块）：

```powershell
# 统一入口（支持 --profile all|qt-cpp|python|repo，--qt6-only，--format text|json）
python -I -B <skill>/scripts/check_app_rules.py <target_dir> --profile all --format text

# 单语言脚本直调
python -I -B <skill>/scripts/check_python.py <target_dir> --format json
python -I -B <skill>/scripts/check_qt_cpp.py <target_dir> --qt6-only --format json
python -I -B <skill>/scripts/check_repo_app.py <target_dir> --lf-path rootfs_overlay --format json
```

## 审核状态与输出规范

审核状态（`PASS / FAIL / REVIEW / N/A / UNVERIFIED`）与严重度（`P0–P3`）解耦。每一条缺陷必须写明：`规则编号`、`严重度`、`文件:行号`、`触发根因`、`修复建议`与`离线/待上板验证条件`。无编译数据库（`compile_commands.json`）的 C++ 静态扫描必须显式声明已降级为启发式文本候选（`REVIEW`）。

## 反模式

- ❌ 批量关电/急停忽略单通道非零退出码或异常，统一返回 `ok=True` 伪报安全。
- ❌ `QThread`/条件变量在锁外判断退出标志再进入无界 `wait()` —— 丢失唤醒导致退出永久死锁。
- ❌ 把 `QThread` 子类、`QEventLoop`、`SLOT()` 或所有 `except` 一刀切设为阻断错误 —— 制造高误报噪音。
- ❌ 只读代码审核时直接跑 `py_compile` 或导入污染生产库的 `pytest`，在仓库留下 `.pyc` 或脏数据。
