# Python 嵌入式测试、产测与运维工具专项红线与豁免

## 一、核心工程红线

1. **只读检查零污染**：
   - 独立检查器与静态工具运行优先 `python -I -B`；严禁在只读审核阶段落盘生成 `__pycache__` 或 `.pyc`（语法校验使用内存 `compile()`/`ast.parse()` 而非写磁盘的 `py_compile`）。
   - 静态分析脚本严禁 `import` 目标业务模块（防止触发模块顶层副作用或连接生产数据库）。
2. **子进程、SSH 与超时边界**：
   - `subprocess.run()` 必须显式传入 `timeout=`（或由受检封装层强制提供有界超时）；涉及 SSH/SCP 增加 `ConnectTimeout` 与 `ServerAliveInterval`。
   - 禁止将外部不可信输入（如 API 参数、日期串）直接拼接进 `shell=True` 或远程双引号 shell 命令；必须先做类型/白名单解析（如 `datetime.strptime`）再经 `shlex.quote()` 或参数列表传参。
   - `text=True` 按外部命令输出契约显式声明 `encoding="utf-8", errors="replace"`（防 Windows CP936 解码崩溃）。
3. **资源生命周期与数据库收尾**：
   - **`sqlite3` 陷阱**：`with sqlite3.connect(...) as conn:` 只提交/回滚事务，**不会关闭连接**。必须使用 `with contextlib.closing(sqlite3.connect(...)) as conn, conn:` 或显式 `try...finally: conn.close()`。
   - 文件、串口、FTP、SSH/SFTP 均须使用上下文管理器或 `try...finally` 保证异常路径释放；原始 `os.write()` 必须检查返回写入字节数并循环处理短写/`BlockingIOError`。
4. **桌面壳与异步服务退出闭环（FastAPI / Uvicorn / PyWebView）**：
   - 桌面壳启动后端服务必须持有 `uvicorn.Server` 实例，窗口关闭后置 `server.should_exit = True` 并有界 `join` 后端与监控线程（确保 FastAPI `lifespan` 清理钩子与设备安全停机真实执行）。
   - 启动就绪探测（`_wait_ready()`）失败时必须报错退出，禁止忽略失败打开空白页。
   - 跨线程向 `asyncio` 事件循环推日志/事件（如 `LogBus`）时，不仅派发要走 `call_soon_threadsafe`，共享历史缓冲与订阅者集合读写也须同步保护，移除无锁直调回退分支。
5. **异常分层、路径安全与测试隔离**：
   - 区分清理/可选遥测降级（可记日志后吞错）与核心业务/硬件动作（严禁裸 `except:` 或 `except Exception: pass` 静默吞错）。
   - 静态文件/SPA 路由拼接本地路径必须校验 `target.resolve().is_relative_to(base.resolve())` 防路径穿越；本地服务禁止 CORS 同时配 `allow_origins=["*"]` 与 `allow_credentials=True`。
   - 自动化测试必须在导入正式配置前重定向临时数据/抓拍目录，严禁跑测试时污染生产数据库。
   - 声明可复现打包（如 PyInstaller）的工程必须锁定依赖版本并提供离线 wheelhouse / 镜像选项，不假设现场可直连公网。

## 二、精准误报豁免

1. **`-I` 与 `PYTHONPATH`**：`python -I` 会屏蔽 `PYTHONPATH` 与当前目录；对依赖 `PYTHONPATH` 发现模块的多目录 `unittest` 入口不得强制 `-I`（改用 `-B` 禁 `.pyc`）。
2. **常驻守护子进程**：受监督的长期 `subprocess.Popen` 进程不强制单次调用 `timeout`，改为审查显式终止、超时强杀与进程树回收。
3. **交互式 vs 无人值守 SSH**：无人值守 CI/批量脚本建议 `BatchMode=yes`；面向人工交互认证的调试脚本允许保留交互提示。
4. **外部静态工具**：`ruff` / `mypy` 按项目已有配置与增量基线执行；无安装环境时明确标 `N/A` 或 `UNVERIFIED`，不强制联网安装。
