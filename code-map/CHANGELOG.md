# 更新记录

## [0.2.2] - 未发布

- 区分只读定位、漂移检查、刷新和首次接入；保留工程已有配置，明确工作区命令涉及的工程范围。

## [0.2.1] - 未发布

- 升级 Tree-sitter 语法 `.wasm` 为多源逐级解析：`CODEMAP_WASM_DIR` → 独立官方包 `tree-sitter-<lang>` → `@vscode/tree-sitter-wasm` → `tree-sitter-wasms`，高优先源加载或 ABI 不匹配时告警并自动回退。
- 新增 [`references/embedded-cpp.md`](references/embedded-cpp.md)，补充嵌入式 C/C++ 工程中 `code-map` 与 `clangd` + `compile_commands.json` 分层配合指引。

## [0.2.0] - 未发布

- 依赖改为按需延迟加载：`--help` 无需安装解析包即可运行；缺包时统一以退出码 `2` 报错（含 `selftest.mjs`），并支持 `~/.codemap-deps` 回退解析。
- 增强 C/C++ 索引：支持宏（`#define`）、`typedef`、`using` 别名、头文件函数原型与 C++ 类成员原型，并提取本地 `#include "..."` 文件级引用边。
- 导入边升级为 AST 提取：TS/JS 改走 `ts.SourceFile` AST（支持 `import * as`、`export * from` 与 `tsconfig.json` `paths` 路径别名），新增 Python / Go / Java 导入边解析。
- 新增 `--refs <符号|文件>`（查询已解析导入/包含者，支持 `--json`）与 `--map --focus <文件>`（基于 Personalized PageRank 的确定性任务聚焦排序）。
- `install.mjs` 新增 `.agents/skills` 目标并将 `CHANGELOG.md` 纳入镜像清单；修复 `README.md` 断链与过时说明。

## [0.1.0] - 未发布

- 当前基线：首次纳入版本管理，内容对应提交 `eb28194`；此前无版本记录。
