# systemd、看门狗、掉电安全存储与原子 OTA 细则

## 一、systemd 合并态与看门狗三层验收

1. **崩溃重试预算**：
   - 凡配置 `Restart=always` 或 `Restart=on-failure` 的关键服务，必须显式配置 `StartLimitIntervalSec`、`StartLimitBurst` 与退避动作（`StartLimitAction` / `OnFailure`），以及不可自愈退出码的 `RestartPreventExitStatus`。
   - **避免误报**：不机械要求 `StartLimitIntervalSec > RestartSec * StartLimitBurst`，而按真实故障模型核算第 `Burst + 1` 次启动是否落入限流窗口。
2. **drop-in 顺序与合并态检查**：
   - systemd drop-in 中的多值指令（如 `ExecStartPre=`）默认是**追加**而非覆盖。若 drop-in 需要插入到主单元 `ExecStartPre` 之前，必须先写一行空赋值 `ExecStartPre=` 清空，再按最终顺序逐行声明。
   - 验收必须读取合并 drop-in 后的有效单元（目标板用 `systemd-analyze cat-config` / 离线用合并解析器），并核对 `User`/`Group` 在 rootfs `/etc/passwd` 存在、工作目录可写、无硬件对应服务已 `mask`。
3. **三层看门狗解耦**：
   - **进程就绪**：`Type=notify` 必须由业务在完成关键硬件初始化后发真实 `READY=1`。
   - **业务进展**：`WatchdogSec` 必须绑定主控/控制环真实推进计数，禁止由独立空转定时线程盲喂。
   - **系统硬件兜底**：`RuntimeWatchdogSec` / `ShutdownWatchdogSec` 须明确对应硬件 WDT 驱动与超时复位行为，在实板注入内核/进程死锁验证。
4. **受保护系统目录与生产安全**：
   - `tmpfiles.d` 禁止修改 `/run/lock`、`/tmp`、`/var/tmp` 等系统公共目录本体权限或属组；业务锁目录应建专属子目录（如 `/run/lock/<app>` `0775 root <group>`）。
   - 生产 profile 默认关闭串口 `--autologin`、禁用默认弱口令、禁用无鉴权或无跨连接限速的 TCP 调试端口（如 TCP `5555` ADBD）。

## 二、掉电安全落盘与原子 OTA 状态机

1. **原子落盘标准序列**：
   ```
   open(dir/.tmp.<pid>.<rand>, O_WRONLY|O_CREAT|O_EXCL, mode)
     -> write_all (处理 EINTR/短写)
     -> fchmod / fchown (必须在 replace 前完成，消除权限窗口)
     -> fsync(fd)
     -> close(fd)
     -> rename / os.replace(tmp, target)
     -> fsync(parent_dir_fd)
   ```
   若事务新建了子目录，创建后同样须对其父目录执行 `fsync`。
2. **跨事务 `transactionId` 一致性与防越界**：
   - 所有脚本与工具统一校验 `transactionId` 满足 `^[A-Za-z0-9._-]{1,63}$` 且禁止 `.` 与 `..`，严禁直接将未校验 ID 拼入暂存/备份路径。
   - 恢复仲裁入口必须同时核对 `upgrade_trigger.json`、`boot_authority.json` 与 `ota_journal.json` 的 `transactionId`：当新事务在 `PREPARED` 前失败并写入 `MAINTENANCE_ONLY` 时，盘上残留的历史 `DONE`/`ROLLED_BACK` 账本**严禁**覆盖维护态或重新放行正常业务。
3. **SQLite 掉电回滚与属主闭环**：
   - 备份必须使用 SQLite Online Backup API（避免直接拷贝热 WAL 文件导致损坏）；备份清单记录原文件 `uid`/`gid`/`mode`。
   - 回滚前确认无活动业务进程持库，清理残留 `-wal`/`-shm`，在 `os.replace` 前恢复原始 `uid`/`gid`/`mode`（防止 `root` 执行 OTA 后把 DB 变成 `root:root 0644` 导致 `User=<app>` 只读报错），并以业务用户身份验证可写。
4. **平台安全裁决端到端消费**：
   - 仲裁器输出的 `boot_authority.json` 中任一安全限制字段（如 `handwheelAllowed=false`、`cold_boot_auto_enable.eligible=false`）必须在业务应用入口与命令分发路径存在显式消费点；文件缺失、解析失败或字段缺省时一律 fail-closed。
