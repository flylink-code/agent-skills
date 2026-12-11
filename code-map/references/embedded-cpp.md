# 嵌入式 C/C++ 工程：code-map 与 clangd 分层配合

嵌入式固件（STM32 / ESP-IDF / Qt C++ 等）常带交叉编译器、厂商 HAL 和大量条件编译宏（`#ifdef`）。单一工具很难同时满足「零构建离线可 diff」和「编译器级语义准确」两个目标，建议按场景分层：

| 层次 | 工具 | 负责什么 | 局限 |
| --- | --- | --- | --- |
| L1 静态地图（默认必装） | `code-map` | 离线、零构建、可提交 PR 的确定性索引：模块路由、头文件原型/`#define`/`typedef`、`#include "..."` 文件级边、`--find`/`--outline`/`--refs`/`--map --focus` | 不展开宏、不求值 `#ifdef`、不追踪函数指针与 Qt 信号槽 |
| L2 语义补位（按需开启） | `clangd` + `compile_commands.json` | 真实跨文件调用方、宏展开、条件编译生效分支、精确类型与寄存器定义跳转 | 需要本机可导出编译数据库并能访问交叉编译器头文件 |

**分工原则**：日常定位与跨会话导航先走 `code-map`（1~3 次 CLI 拿到路径与行号）；遇到宏拼接符号、条件编译多板型差异、或重构前必须确认全部真实调用方时，再切到 `clangd`（或 `rg` + 对应板型编译参数核对）。

## 1. 生成 `compile_commands.json`

按工程构建体系任选其一，将生成的编译数据库放在构建目录或仓库根（不入库，加入 `.gitignore`）：

- **CMake（推荐）**：
  ```powershell
  cmake -S . -B build -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
  ```
- **Makefile / 厂商 SDK（Linux/WSL）**：
  ```bash
  bear -- make -j
  ```
- **IAR Embedded Workbench**：
  ```powershell
  iarbuild project.ewp -jsondb Debug -output compile_commands.json
  ```

## 2. 交叉编译 `.clangd` 最小配置

交叉编译器（如 `arm-none-eabi-gcc`）常含 `clang` 不识别的架构参数，在工程根目录放一份 `.clangd` 过滤掉未知标志并指定目标头路径：

```yaml
CompileFlags:
  CompilationDatabase: build
  Add:
    - -mlittle-endian
    - -mthumb
  Remove:
    - -mabi=*
    - -fno-allow-store-data-races
    - -fconserve-stack
```

启动 `clangd` 时加 `--query-driver=**/arm-none-eabi-gcc*`（按实际工具链路径调整），让 `clangd` 自动读取交叉编译器的内置宏与系统头目录。

## 3. `code-map` 侧的推荐配置要点

- 在 `doc/codemap.config.json` 中显式配置 `includeDirs`（例如 `["include", "Core/Inc", "Drivers/BSP"]`），提升本地 `#include "..."` 文件级边的解析率，减少同名头文件歧义。
- 在 `excludeSegments` 中排除构建目录和厂商大体积静态库/生成目录（如 `build`、`Debug`、`Release`、`CMSIS` 中不改动的第三方代码），控制地图信噪比。
- 若遇到较新 C++20/23 语法导致 `tree-sitter-wasms` 报恢复诊断，可用 `CODEMAP_WASM_DIR` 指向最新自编 `tree-sitter-cpp.wasm`，或安装 `@vscode/tree-sitter-wasm` / `tree-sitter-cpp`（生成器会按优先级自动加载并带 ABI 回退）。
