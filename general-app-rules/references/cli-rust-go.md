# CLI 契约、C11/POSIX 实证与 Rust/Go 规则草案

## 一、通用 CLI 工具契约（跨语言实证）

1. **结构化退出码**：明确区分 `0`（成功）、参数/配置错误、锁/设备不可用、协议/版本/回滚拒绝、驻留维护/BootLoader 状态等退出码；不同失败原因严禁混用同一退出码导致上层误回退。
2. **纯机器可读 `stdout` 与写出校验**：机器输出（JSON）全部走 `stdout`，诊断日志走 `stderr`；写完 `stdout` 必须检查 `fputs`/`fflush(stdout) == 0 && !ferror(stdout)`，写盘/管道失败时不得仍返回 `0`。
3. **`outcome_uncertain` 显式表达**：对重启、刷写提交等发后失联场景输出显式不确定状态字段，供上层按重连后 `bootId`/版本对账，严禁静默当成功。
4. **结构化落盘**：支持 `--json-out` 时走“同目录唯一临时文件（`O_EXCL`）→ 刷盘 → 原子替换 → 父目录 `fsync`”。

## 二、C11 / POSIX 系统工具实证红线

1. **严格解析持久化 JSON（账本 / manifest）**：
   - 关键字段统一实施**重复键即拒（`FORMAT_ERROR`）**，避免同一工具内部分字段末次覆盖、部分首次生效、部分忽略重复导致状态机分裂。
   - 跳过未知字段必须采用带长度与嵌套深度上限的流式跳过器，禁止用固定小栈缓冲（如 128B）破坏前向兼容。
2. **整数与系统调用边界**：
   - CLI 数值参数解析（如 GPIO 行号、波特率、偏移量）必须做无符号上溢检查；系统调用统一处理 `EINTR` 与短读/短写循环。
   - 串口打开带 `O_NOCTTY | O_CLOEXEC`；`flock` 锁文件只建不删；继承父进程锁 FD 时须通过 `fstat`/内核 `fdinfo` 核验所有权，按契约只 `close()` 不对继承 FD 执行 `LOCK_UN`（若改为同进程库复用须显式文档化所有权边界）。
   - POSIX 特有约束（`O_CLOEXEC`、父目录 `fsync`、禁 `unlink` 锁文件）仅在 POSIX 目标启用，Windows 侧按对应句柄/ReplaceFile 语义映射。

## 三、Rust 小工具规范草案

> `status: design-proposal (UNVERIFIED)` — 尚未经本团队真实 Rust 工程仓复核，仅作设计参考，不作为阻塞门禁依据。

1. **错误处理**：可恢复业务与 I/O 路径统一用 `Result<T, E>` 向上传播；允许带明确不变量说明的 `expect("...")`（不搞全仓禁 `unwrap`/`expect` 一刀切），但在生产路径禁止无说明 `unwrap()` 解析外部输入。
2. **异步与阻塞隔离**：在 `tokio` 等异步运行时中，阻塞串口/文件/重计算必须隔离到 `spawn_blocking` 或专用线程，禁止阻塞 executor。
3. **取消与收尾**：长任务响应取消令牌（`CancellationToken`）与超时；硬件句柄/临时锁通过 `Drop` 或显式异步关闭保证异常路径清理。

## 四、Go 小工具规范草案

> `status: design-proposal (UNVERIFIED)` — 尚未经本团队真实 Go 工程仓复核，仅作设计参考，不作为阻塞门禁依据。

1. **截止时间透传**：所有网络、串口、子进程与外部调用入口接收并透传 `context.Context` 超时/取消，进程退出用 `signal.NotifyContext` 统一收敛。
2. **Goroutine 生命周期**：每个启动的 goroutine 必须有明确的退出条件与 `sync.WaitGroup` / `errgroup` 回收，禁止无退出路径的孤儿 goroutine 或无接收者阻塞的 channel 泄漏。
3. **I/O 与关闭错误**：显式检查 `Write`、`Flush`、`Close`（特别是写文件/网络流关闭时）的返回错误，不用 `_ = f.Close()` 掩盖刷盘失败。
