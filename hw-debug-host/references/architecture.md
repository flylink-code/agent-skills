# 离线 Web UI + Python + pywebview 桌面工程架构

本架构兼顾**AI 迭代 UI 的高效率**、**嵌入式 Python 生态（仿真 DLL / `pyserial` / `python-can` / 自动化测试）**与**Windows 轻量独立打包**。

## 1. 推荐目录结构

```text
<host_project>/
├── app/                      # Python 后端与桌面壳
│   ├── main.py               # 入口：WebView2 桌面壳 + --browser 兜底 + --selftest 钩子
│   ├── bridge.py             # 前端 <-> 后端桥接（pywebview JS API 或本地 HTTP/WebSocket）
│   ├── session.py            # 会话状态机、请求串行/超时、录制落盘、配置指纹
│   ├── transport/            # 可插拔传输层
│   │   ├── base.py           # 抽象接口 + 能力声明 (caps)
│   │   ├── tcp_sim.py        # 本机仿真进程管理 + TCP JSON 客户端
│   │   ├── serial_uart.py    # 实机调试串口 (pyserial)
│   │   ├── usb_can.py        # USB-CAN 适配器 (python-can)
│   │   └── replay.py         # CSV/JSONL 只读历史回放
│   ├── automation.py         # 独立进程自动化场景执行器
│   └── version.py            # 单一版本号事实源
├── ui/                       # 纯离线 Web 前端（由确认后的原型直接拆分而来）
│   ├── index.html
│   ├── css/style.css
│   └── js/                   # 按职责拆分的原生 ES 模块或有序脚本
│       ├── core.js           # 状态容器、事件总线、Toast、日志
│       ├── interlock.js      # 硬件开关互锁与状态互斥校验引擎
│       ├── topo.js           # SVG 硬件拓扑构建与实时刷新
│       ├── inspector.js      # 右侧上下文控制栏渲染与动作派发
│       ├── wave.js           # 多路 Canvas 波形、缩放光标与回放
│       ├── params.js         # 系统参数表与交叉约束校验
│       ├── auto.js           # 可视化时间轴场景编辑器与断言表
│       └── bridge_client.js  # 适配 pywebview / WebSocket / 离线原型三模式
├── tests/                    # 后端单测 + 端到端界面自测
├── build_release.py          # PyInstaller 独立发行包脚本
└── requirements.txt
```

## 2. 通信与进程管理铁律

- **单一桥接契约**：前端只通过 `bridge_client.js` 与后端交互。同一个 `ui/` 目录既能在 `pywebview` 桌面窗口里运行，也能通过本地 HTTP/WebSocket 在 Chrome/Edge 调试，还能直接以纯离线模拟模式打开做原型演示。
- **单在途请求 / 明确超时**：通信层采用 `seq/id` 关联请求与响应，超时后不盲目重发写操作，先回读设备状态再判定是否生效。
- **子进程所有权隔离**：若上位机负责拉起本机仿真子进程，只管理本窗口启动的进程（记录句柄与独立端口），窗口关闭或异常退出时务必终止子进程，不误杀用户另开的其他实例。
- **配置与日志存放位置**：用户运行日志、历史测试报告与窗口偏好统一写入 `%LOCALAPPDATA%\<Org>\<App>\`，与源码目录及只读发行目录解耦。

## 3. Windows Edge WebView2 关键避坑点

1. **防后台定时器节流**：Windows WebView2 在窗口最小化或被遮挡时会节流前端定时器，导致心跳/轮询超时。启动前为 WebView2 进程注入 Chromium 启动参数：
   ```text
   --disable-background-timer-throttling
   --disable-renderer-backgrounding
   --disable-backgrounding-occluded-windows
   ```
2. **运行时检测**：启动前读取注册表检测 Evergreen WebView2 Runtime（GUID `{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}`）；若目标机缺失，自动降级用 `--browser` 打开本机默认浏览器并提示用户，不直接静默闪退。
3. **打包自包含**：PyInstaller 打包时通过 `--add-data` 完整打入 `ui/` 目录与内置场景/仿真组件，运行期通过 `sys._MEIPASS` 定位静态资源。
4. **纯离线验证**：严禁在 `ui/` 中引用 `https://cdn...`、`fonts.googleapis.com` 等外网资源；图表优先使用零依赖自绘 High-DPI Canvas 或本地打入的轻量库（如本地 `uPlot` / `ECharts` 单文件）。

## 4. 可自动化验收的桌面自测

参考 `--selftest <script.js> --out <result.txt>` 模式：
- 在独立临时用户数据目录启动真实 WebView2 窗口（避免污染用户配置）；
- 注入断言脚本验证页面无 JS 异常、开关互锁拦截、参数应用/保存、波形刷新与连接断开清理；
- 结合后端 Python `pytest` 覆盖协议编解码、超时恢复与自动化场景回归。
