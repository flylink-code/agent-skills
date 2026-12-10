## 代码地图（需要定位源码时使用）

定位顺序，按已知信息选最省 token 的一步：

1. 入口未知时运行 `node doc/codemap.mjs --map`（已有切入文件时加 `--focus <文件>` 按相关度排序）。
2. 知道符号名：`node doc/codemap.mjs --find <名字>` 拿 `路径:行号`；查导入/包含者用 `--refs <名字|文件>`。
3. 知道文件：`node doc/codemap.mjs --outline <文件>`，拿该文件全部声明。
4. 都没有才走模块路由：`doc/CODE_MAP_INDEX.md` → `doc/codemap/<模块>.md` → 符号页 → 源码 `#L行号`。

只读命中段源码，不要整图加载。引用图仅覆盖 AST 导入语句（Rust / TS / JS / Python / Go / Java）与本地 C/C++ `#include` 文件级边；C# 与脚本语言仅声明索引；真实调用关系、宏展开、类型与接口实现用 `rg` 或 LSP 确认。零引用不代表没有依赖。

- 教程：`doc/codemap-guide.md`。方法、覆盖范围、命令：`doc/CODE_MAP.md`。
- 索引范围内的代码或地图配置变更后，运行 `node doc/codemap.mjs` 生成，再以 `node doc/codemap.mjs --check` 核对。
- 解析恢复条数以 `doc/CODE_MAP.md` 记录的基线为准；基线升高时在汇报中说明，不要手改页面。
- 导出面变化时确认索引尾部的引用边统计与 `hubs.md` 已更新，不是旧数字。
- **禁止手改** `doc/CODE_MAP_INDEX.md`、`doc/codemap/hubs.md` 与 `doc/codemap/`。
