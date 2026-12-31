---
name: embedded-linux-rules
description: >-
  Use when developing, reviewing, or auditing embedded Linux kernel/drivers, DTS, SDK/Rootfs builds, systemd/watchdog, power-safe OTA, flock/serial/signal/shell scripts, and ARM64 cross-builds. 适用于嵌入式 Linux 系统与板级软件开发审核；不覆盖 MCU 裸机/RTOS 或 Android/鸿蒙/麒麟系统。
metadata:
  version: "0.1.0"
---

# embedded-linux-rules · 嵌入式 Linux 系统与板级工程红线

面向嵌入式 Linux（内核/驱动/DTS、SDK 与 Rootfs 定制、systemd/看门狗、掉电安全 OTA、并发锁/串口/信号/Shell 与交叉构建）的工程红线与确定性门禁。**不重复**代码格式规范（见 `coding-standard`）；MCU 裸机/RTOS 见 `embedded-mcu-rules`；Android / 鸿蒙 / 麒麟按独立系统技能管理，不混入本技能。

## 审核口径与证据分层

状态与严重度 `P0–P3` 解耦，禁止单仓离线检查冒充实板验收：

- `PASS`：经源码、合并态产物或沙箱单测实证满足红线。
- `FAIL`：存在明确缺陷，附文件:行号、触发链路与修复判据。
- `BLOCKED`：缺少跨仓代码、外部 SDK 或工具链（离线脚本返回非零/显式 `BLOCKED`，不报模糊失败）。
- `PENDING_BOARD`（待上板）：涉及真实电气波形、硬断电、硬件 WDT 复位、热稳压测与 `/proc/cmdline` 实测的项。

必须分层核查：**单仓源码检查 → 跨仓合成态检查（展开后 DTB、合并 drop-in 的 systemd unit、最终 rootfs `board-profile` 与交叉 ELF `DT_NEEDED`）→ 待上板验证**。

## 六大核心红线域

### L1 · 内核、驱动与设备树（DTS）
- 字符/misc 设备、IRQ、定时器与 workqueue 必须闭环解绑/关闭/在途请求/释放生命周期；禁止将 `devm_kzalloc` 分配的对象直接暴露给解绑后仍可调用的已打开 FD（防 UAF）。
- 原子/ISR 上下文严禁睡眠、阻塞锁与用户态拷贝；跨用户态边界必须使用 `copy_from_user`/`copy_to_user`。
- 新驱动强制走 DTS + `devm_gpiod_get*` 描述符 API，禁硬编码物理寄存器/GPIO 号；DTS 核查必须基于 `cpp`+`dtc` **预处理展开后的最终生效树**（核对 pinmux、DMA、中断、runtime PM），SPI 频率/时序等可变参数以项目硬件契约定义，不硬编码全局数值。
- 详见 [references/kernel-dts-build.md](references/kernel-dts-build.md)。

### L2 · SDK、Rootfs 与交叉构建治理
- 厂商 SDK 变更必须以 patch / Kconfig fragment / overlay + SHA-256 哈希清单管理，禁止手改构建期 `.config` 或将完整 SDK 树、生成镜像（`.img`/`.tar.xz`）与非目标平台二进制（`.exe`）入库；必需厂商闭源库采用「来源 + 版本 + SHA256 + 架构」白名单登记。
- 所有 `rm -rf`、clean、bootstrap 与打包脚本执行前，必须校验目录边界、`/proc/self/mountinfo` 零活动挂载与目录级 `flock`；严禁 `umount -lf` 后继续递归删除。
- 多板型/多 profile 构建禁止共用无标识归档名，打包前必须强校验 `BOARD_PROFILE` / DTB / ELF 架构（如 `AArch64`）与关键库 `SONAME`。
- 正式硬件交叉构建缺失必选硬件库（如 `libgpiod >= 2.0`）必须硬失败（仅显式模拟构建可降级）；部署脚本禁止直接 `scp`/覆盖运行中二进制（改用临时文件 + SHA256 + `fsync` + 原子 `mv`），禁止在源码/CMake 中硬编码凭据。

### L3 · systemd、进程守护、看门狗与生产安全
- 关键服务必须显式定义崩溃重试预算（在给定故障模型下确保第 `Burst+1` 次启动落入 `StartLimitIntervalSec` 窗口，**不机械套用** `Interval > RestartSec * Burst` 公式）、退避终态及 `RestartPreventExitStatus`。
- `Type=notify`（真实 `READY=1`）、`WatchdogSec`（业务进展心跳）与硬件 `RuntimeWatchdogSec`（驱动/复位策略）三层分别验收。
- 验收必须基于**主单元 + 全部 drop-in 合并态**：drop-in 改写 `ExecStartPre` 顺序前必须先写空行 `ExecStartPre=` 清空再重排；严禁 `tmpfiles.d` 篡改 `/run/lock` 等系统公共目录原有权限；按硬件 profile `mask` 禁用无硬件对应的服务。
- 生产镜像与开发镜像严格隔离默认弱口令、串口 `--autologin` 及常驻网络调试端口（如 TCP ADBD）。详见 [references/systemd-ota-storage.md](references/systemd-ota-storage.md)。

### L4 · 掉电安全与原子 OTA
- 关键状态、账本、配置与固件落盘必须遵循：`O_EXCL` 同目录临时文件 → 完整写入 → `fchmod`/`fchown` → `fsync(fd)` → `rename`/`os.replace` → `fsync(dir)`（新建事务目录亦须同步父目录）。
- 恢复仲裁入口必须核对 `trigger` / `authority` / `journal` / `manifest` / `backup` 的 `transactionId` 一致性，且 `transactionId` 严格限制字符白名单（`^[A-Za-z0-9._-]{1,63}$` 禁 `.`/`..` 防路径穿越）；**新事务失败进入维护态时，历史终态账本（如旧 `DONE`）绝不得重新放行正常业务**。
- SQLite 回滚使用 Online Backup，恢复前排除活动连接、清 `-wal`/`-shm`、保留并恢复业务属主/权限（在 `os.replace` 前 `fchown`/`fchmod`），并以**实际业务用户身份**验证可写性。
- 平台下发的安全裁决（如 `handwheelAllowed=false`、`cold_boot_auto_enable`）必须在应用层存在端到端消费点且缺失时 fail-closed。

### L5 · 并发锁、串口、信号与 Shell
- `flock` 锁文件只建不删以保 inode 稳定；明确跨 `exec` FD 继承白名单，主业务进程派生子进程前必须关闭非白名单 FD（防 `app_running.lock` 泄漏给 worker）。
- 业务串口统一走固定 udev 别名，打开带 `O_NOCTTY|O_CLOEXEC`，严禁脚本 `stty` 覆写；显式清流控（含 `IXON|IXOFF|IXANY`，注意 `cfmakeraw` 不清 `IXOFF|IXANY`）并 `tcgetattr` 回读核验；处理残帧/短写；串口关闭与发送完成等待须设总截止时间（`poll(POLLOUT)` 仅判断可写状态，涉及 RS-485 方向切换、断电或最后一帧落地时须结合发送队列与硬件移位完成状态核验）。
- 信号处理器仅调 async-signal-safe 原语并保存恢复 `errno`；self-pipe 须 `O_NONBLOCK|O_CLOEXEC` 且防析构竞态。
- Shell 按 shebang 区分 Bash（`set -euo pipefail`、`case`/`[[`）与 POSIX `sh`（禁 Bashism）；严禁无代码块 `exec <fd>&- 2>/dev/null` 永久重定向当前进程与子进程 stderr；受管文件一律 LF 行尾。详见 [references/serial-signal-shell.md](references/serial-signal-shell.md)。

### L6 · 误报豁免口径
- 不脱离展开上下文误判：单见 `devm_kzalloc`+`misc_register` 先查引用计数/解绑锁；DTS 属性先展开 `.dtsi` 继承；存量稳定 ABI ioctl 不强改；POSIX `sh` 不强求 `pipefail`/`[[`；厂商闭源库按白名单核验不按 `.so` 存在一刀切。

## 确定性自检脚本

纯 Python 3 标准库实现，只读零写入；退出码：`0` 通过、`1` 存在 `BLOCK` 违例、`2` 参数错误或跨仓路径 `BLOCKED`。

```powershell
# 1. 受管脚本/配置检查（LF、语法、exec 吞 stderr、[ = * ]、删锁/stty、高危 rm -rf）
python -I -B <skill>/scripts/check_linux_scripts.py <repo_or_overlay_dir> --format text

# 2. systemd 合并态、tmpfiles 公共目录保护、udev 规则与生产安全基线
python -I -B <skill>/scripts/check_linux_units.py <rootfs_overlay_dir> [--profile prod]

# 3. 仓库二进制治理与跨仓路径契约检查（缺失外部仓显式报 BLOCKED）
python -I -B <skill>/scripts/check_linux_repo.py <repo_dir> [--whitelist vendor.json] [--require-path WCS_OTA_ROOT=/path/to/wcs-ota]
```

## 反模式

- ❌ 在 Bash 中写 `exec 201>&- 2>/dev/null` 关 FD —— 永久吞掉后续 `exec` 生产业务进程的全部 stderr。
- ❌ 仅检验转换前的 systemd 模板或单仓脚本，不检验合并 drop-in 与打包后的最终生效 rootfs。
- ❌ `umount -lf` 后继续 `sudo rm -rf` chroot 目录 —— 残留 bind mount 可直接毁伤宿主机。
- ❌ 缺跨仓目录时脚本静默跳过或模糊报代码缺陷 —— 应显式返回 `BLOCKED` 并支持 CLI/环境变量注入路径。
