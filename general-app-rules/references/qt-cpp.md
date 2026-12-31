# Qt 6 / C++ 工业上位机专项红线与豁免

## 一、线程、条件变量与退出闭环

1. **条件变量同锁谓词铁律**：工作线程循环与退出请求必须在**同一把 `QMutex`** 下读写退出标志与任务队列（`while (!stopping && queue.isEmpty()) cv.wait(&mutex);`）。严禁在锁外检查 `!isInterruptionRequested()` 后再加锁进入无界 `wait()`（唤醒先于 `wait()` 到达即永久丢失唤醒死锁）。
2. **退出等待图必须有界无环**：
   - `QApplication::aboutToQuit` 内的线程回收管理器禁止无超时 `forever { wait(); }` 阻塞主线程，须设有总超时预算与超时诊断日志。
   - 父线程退出时对子线程必须调用对应的唤醒退出接口（`quit()`/`requestToQuit()`）+ 有界 `wait(ms)`，且清理成员指针前须判空（防止未进入首次循环即提前退出触发空指针解引用）。
   - 重建多子线程设备管理器（如多轴编码器）时，旧实例的 `exit()` 必须真实停止全部子线程、有界等待回收、关闭 FD 后再释放共享缓存。
3. **跨线程连接与定时回调**：
   - `QTimer::singleShot(ms, receiver, lambda)` 捕获 `this` 或外部 `QObject` 时必须传入 `receiver` 上下文（缺 receiver 时对象先销毁即悬空 `this` UAF）。
   - 核查 `BlockingQueuedConnection` 是否与 `aboutToQuit` 退出等待形成跨线程等待环；实时控制通道优先异步回调。
   - 后台线程严禁脱离管理直接 `(new MyThread)->start()`（无父对象、无 `deleteLater`、不响应中断）。

## 二、I/O、持久化、OpenGL 与启动退出契约

1. **串口 / 设备 I/O**：Linux 打开串口带 `O_NOCTTY | O_CLOEXEC`；写操作须循环处理短写/`EINTR` 并仅在发送确认后更新去重缓存；读操作按分片缓冲定界，不把单次 `read()` 当完整包；互斥锁改用 `QMutexLocker` 且锁外打日志。
2. **原子配置/坐标落盘**：使用 `QSaveFile`（`setDirectWriteFallback(false)`）→ 校验 `write()` 长度 → `flush()` + `fsync(fd)` → `commit()` → 父目录 `fsync`；严禁先 `QFile::remove()` 旧文件再 `rename()`。
3. **OpenGL 渲染（`QOpenGLWidget`）**：
   - 动画步进使用单调时钟（`QElapsedTimer`），避免初始 `fps == 0` 引发 `0/0` 浮点除零。
   - 析构释放 `QOpenGLShaderProgram`/纹理前按 `context()` 有效性执行 `makeCurrent()` / `doneCurrent()`。
4. **启动与进程退出码**：单例监听创建等致命启动失败必须返回**非零退出码**（禁返回 `0` 误导 systemd）。

## 三、精准误报豁免（避免一刀切阻断）

1. **允许阻塞 I/O 型 `QThread` 子类**：事件驱动任务优先 Worker + `moveToThread`；但明确实现阻塞串口/设备读取或重计算循环的 `QThread::run()` 子类合法，重点审查同锁退出谓词与有界 `wait(ms)`，不因继承 `QThread` 机械报错。
2. **禁止机械修改 `finished` 回调连接类型**：退出等待期间在工作线程更新锁保护计数（如 `ThreadManage::removeThr()`）时，若改为向正在阻塞等待的主线程发 `QueuedConnection` 反而会直接死锁。
3. **受控 `QEventLoop` / `processEvents()`**：生产 UI 槽内局部事件循环列 `REVIEW` 查重入风险；隔离单测或明确有界启动握手允许使用。
4. **帧预算与现代化提示**：UI 帧预算按目标显示刷新率评估（如 60 FPS ≈ 16.67 ms），不硬编码固定 16 ms；`SLOT()`/`SIGNAL()` 在 Qt6 仍可用，仅列 `INFO` 提示，绝不阻断。
5. **Qt6-only 迁移门禁**：仅对声明 `qt6-only` 的目标检查 CMake 真实链接目标与发布产物中零 Qt5/`Core5Compat`；`find_package(QT NAMES Qt6 Qt5 ...)` 兼容分支与历史清理脚本中的 Qt5 文本不作误报阻断。
