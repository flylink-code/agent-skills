## 代码地图（多工程工作区）

本工作区有多个独立工程，每个工程各自维护自己的代码地图；根目录只有一张登记表，不合并地图。

| 要做的事 | 动作 |
| --- | --- |
| 不知道该找哪个工程 | 先读 `doc/CODE_MAP_INDEX.md` |
| 知道是哪个工程 | `node <工程>/doc/codemap.mjs --find <名字>` |
| 需要跨工程查符号，且允许读取各工程 | `node doc/codemap-workspace.mjs find <名字>`（只读各工程缓存，不重新解析） |
| 看工程的导入枢纽或按模块找代表文件 | `node <工程>/doc/codemap.mjs --map` |
| 工作区级验收 | `node doc/codemap-workspace.mjs check`（只读核对各工程与工作区登记表） |

规则：

- 单工程任务只在该工程执行生成和 `--check`。工作区 `build` 会写入各工程及根登记表；只有获准刷新整个工作区时才执行，随后用工作区 `check` 校验。
- 跨工程引用边不做推断：两份地图没有共同的解析器。共用头文件/协议定义写进 `doc/codemap-workspace.json` 的 `shared`。
- 地图页只能由生成器写；手写说明放在该工程的 `doc/` 根。
- 只有一个工程的仓库不需要这套登记表，直接用该工程自己的 `doc/CODE_MAP_INDEX.md`。
