# 并发锁、串口通信、信号处理与 Shell 脚本细则

## 一、`flock` 锁文件与跨 `exec` FD 继承

1. **永不 `unlink` 活跃锁文件**：删除锁文件会导致新进程创建新 inode 并与旧进程各自持锁，彻底破坏互斥。锁文件应只建不删（放在 `/run/lock/<app>/`）。
2. **显式控制 FD 继承边界**：
   - Launcher 若有意通过固定 FD（如 FD 200）将运行锁跨 `exec` 移交给主业务进程，该约定必须在接口文档明文登记。
   - 主业务进程在 `fork()` + `execv()` 派生子 worker 进程前，必须对全部非白名单 FD 设置 `FD_CLOEXEC` 或遍历关闭 `fd > 2`（避免子 worker 意外继承 `app_running.lock`，在主进程异常退出后卡死重启与 OTA 独占锁）。

## 二、Linux 串口（termios / udev）红线

1. **固定别名与打开标志**：业务代码严禁硬编码 `/dev/ttyS*` 或 `/dev/ttyUSB*`（易随枚举变化或撞调试控制台），统一消费由 udev 生成的语义别名（如 `/dev/wcs_io422`）。打开串口必须带 `O_NOCTTY | O_CLOEXEC`（异步路径加 `O_NONBLOCK`）。
2. **udev 正向匹配**：确认内核 sysfs 真实输出格式（例如 `drivers/rtc/sysfs.c` 输出 `"rk808-rtc <dev>"` 而非 `"rk808-rtc"`，负向 `ATTR{name}!="rk808-rtc"` 会静默失效）；优先采用正向 `DRIVERS==` + 物理总线 `KERNELS==` 匹配并验证候选唯一，显式排除调试控制台。
3. **termios 配置与回读**：
   - 严禁外部 Shell 脚本用 `stty` 覆写已被业务管理的串口。
   - **`cfmakeraw()` 陷阱**：glibc `cfmakeraw()` 仅清 `IXON`，**不会清除 `IXOFF` 与 `IXANY`**；原始二进制串口必须显式清除 `IXON | IXOFF | IXANY`（按需清 `CRTSCTS`），7E1 等带校验协议须明确 `PARENB`/`INPCK` 及坏帧处理策略。
   - 调用 `tcsetattr()` 后必须 `tcgetattr()` 回读比对关键位与波特率（POSIX 允许 `tcsetattr` 部分成功仍返回 `0`）。
   - 非法/未支持波特率必须报错返回，禁止静默回落默认值。
4. **读写与关闭**：
   - 禁止在 `VMIN=0, VTIME>0` 下把单次 `read()` 当成完整协议帧（须按总截止时间循环累积与帧定界）；写操作循环处理 `EINTR`/短写。
   - 关闭串口前防 `tcdrain()` 永久阻塞可使用有界等待；但注意 `poll(POLLOUT)` 仅表示发送缓冲可继续写入，**不能证明最后一字节已离开 UART 移位寄存器**。涉及 RS-485 方向切换或关电前，须依据驱动能力结合发送队列空（`TIOCOUTQ`）、硬件移位完成状态（`TIOCSERGETLSR`）与总截止时间验收。

## 三、POSIX 信号与父进程退出监听

1. **async-signal-safe 铁律**：信号处理器（含 `SIGSEGV`/`SIGABRT`/`SIGTERM`）内严禁调用 `malloc`、`printf`/`snprintf`、`std::string`、`syslog`、`backtrace()`（首次调用可懒加载 `libgcc_s.so` 触发 `dlopen`/堆锁死锁）。仅允许 raw `write()`、`sig_atomic_t` 原子写入、恢复 `SIG_DFL` 与 `_exit()`，且入口保存、出口恢复 `errno`。
2. **self-pipe 模式**：管道或 `socketpair` 必须先创建再安装信号处理器，且强制设置 `O_NONBLOCK | O_CLOEXEC`（`pipe2` / `SOCK_NONBLOCK|SOCK_CLOEXEC`），防通道写满时信号处理器永久阻塞；析构前须先恢复信号处置再关闭 FD。
3. **父进程死亡保护**：使用 `PR_SET_PDEATHSIG` 时须在设置后立即检查 `getppid() != expected_ppid` 覆盖竞态窗口，并考虑主循环冻结时的独立兜底停机机制。

## 四、Shell 脚本按解释器分检与高危陷阱

- **区分 Bash 与 POSIX `sh`**：`#!/usr/bin/env bash` / `#!/bin/bash` 启用 `set -euo pipefail`；`#!/bin/sh` 严禁使用 `pipefail`、`[[`、数组等 Bashism。
- **禁止污染进程 stderr**：在 Bash 中不带命令的 `exec 201>&- 2>/dev/null` 会将当前 shell（以及后续 `exec` 替换的生产业务进程）的 FD 2 永久重定向到 `/dev/null`。正确写法：`{ exec 201>&-; } 2>/dev/null || true`。
- **禁止单中括号通配比较**：`[ "$var" = debian* ]` 不会做模式匹配（对 `debian12` 恒假），应改用 `case "$var" in debian*) ... ;; esac`（POSIX 通用）或 Bash `[[ "$var" == debian* ]]`。
- **全 LF 行尾**：所有入库 Linux 脚本、systemd unit、udev 规则与 tmpfiles 配置一律 LF，禁止 CRLF（`\r`）。
