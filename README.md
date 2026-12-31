# agent-skills

可复用 Agent 技能的集合：**一个目录一个技能**，目录名与 `SKILL.md` frontmatter 里的 `name` 一致。

| 技能 | 作用 |
| --- | --- |
| [`code-map`](code-map/) | 给任意仓库建立确定性代码地图：符号索引 + AST 导入/`#include` 引用图 + 枢纽/PageRank 聚焦排序，配 `--find` / `--outline` / `--refs` / `--map [--focus]` / `--check` CLI；一个目录多个工程时每个工程各生成一份，根目录只留一张登记表（`codemap-workspace.mjs`） |
| [`agent-scaffold`](agent-scaffold/) | 建立或维护 `AGENTS.md` 和 `agent/`，按任务查工程规则、阶段手册和交接记录。新工程用 `init`，旧工程盘点后用 `adopt`，迁移文档另行确认。支持 `detect --recursive`、`verify --recursive` 盘点嵌套工程、检查路由与子模块版本，支持 `extend`、`verify`、`uninstall`、多工程隔离和 `--claude-bridge` |
| [`skill-author`](skill-author/) | 按本仓库约定生成与校验新技能目录：目录名对齐 frontmatter `name`、自包含检查、README 技能表登记、独立版本与 CHANGELOG 校验 |
| [`hw-debug-host`](hw-debug-host/) | 设计与构建硬件拓扑嵌入式调试上位机：交互式 SVG 硬件框图主视图、开关硬互锁与状态机互斥建模、单文件离线原型校验（`scripts/check-prototype.mjs`），以及 `Python + 离线 Web UI + pywebview/WebView2` 工程落地规范 |
| [`embedded-mcu-rules`](embedded-mcu-rules/) | 裸机、FreeRTOS、RT-Thread 与 BootLoader 嵌入式固件工程红线与确定性产物检查（Map/HEX 启动复制表、向量表对齐边界、`fal_cfg.h` 一致性、量产符号防裁剪与源码热点初筛） |
| [`embedded-linux-rules`](embedded-linux-rules/) | 嵌入式 Linux 系统与板级工程红线（内核/驱动/DTS 展开、SDK/Rootfs 挂载安全、systemd 合并态/看门狗、掉电安全 OTA、并发锁/串口/信号/Shell 校验与跨仓路径契约门禁） |
| [`general-app-rules`](general-app-rules/) | Qt/C++ 工业上位机、Python 嵌入式产测/运维工具、CLI 与通用应用工程红线（设备操作三态安全与四阶段证据、生命周期与并发、原子落盘及纯内存零 `.pyc` 静态检查套件） |

## 安装

各技能的装法如下，别混：

| 技能 | 怎么装 |
| --- | --- |
| `code-map` | **有安装脚本**（它会往项目 `doc/` 写生成器，需要精确投递），见下方命令 |
| `agent-scaffold` | 使用 Node.js，Git 用于核对子模块和版本。可选的 [发布检查](agent-scaffold/references/release.md) 使用 Python 3.10+。复制或链接整个目录，执行 `node agent-scaffold/scripts/scaffold.mjs verify <目录> --recursive`，加 `--verbose` 展开详情 |
| `skill-author` | 同上，整目录复制（纯 Node，无依赖） |
| `hw-debug-host` | 整目录复制（纯 Node 校验脚本无外部依赖；工程落地时目标项目按需安装 Python 3.11+ 与 `pywebview`） |
| `embedded-mcu-rules` | 整目录复制（校验脚本纯 Python 3.10+ 标准库，无外部依赖，只读零写入） |
| `embedded-linux-rules` | 整目录复制（校验脚本纯 Python 3.10+ 标准库，可选本机 `bash`/`sh` 做 `-n` 语法校验） |
| `general-app-rules` | 整目录复制（校验脚本纯 Python 3.10+ 标准库，纯内存 AST 检查，零 `__pycache__` 写入） |

magpie 库里的更新：`magpie library skill update <技能名>`；手工维护的副本用 `node code-map/scripts/install.mjs --library` 对齐 `code-map`。

## 从源码安装 code-map

```powershell
node code-map/scripts/install.mjs --all-agents        # 各 Agent 的 skills 目录
node code-map/scripts/install.mjs --library           # magpie 库
node code-map/scripts/install.mjs --project D:\proj   # 只把生成器 + 配置模板放进项目 doc/
node code-map/scripts/install.mjs --workspace D:\ws   # 多工程：装每个工程 + 在工作区 doc/ 放登记表脚本
node code-map/scripts/install.mjs --list --dry-run    # 看会写到哪里
```

## 目录约定

- 每个技能一个目录，`SKILL.md` 放在目录里。**不要在仓库根放 `SKILL.md`**：magpie 找不到目录名时会拿下载临时目录兜底，技能会被装成 `magpie-skill-<数字>`。
- 目录名 = `SKILL.md` 的 `name`（magpie 用目录名兜底，DSH 读 frontmatter，两者一致才不会分裂）。
- 技能目录自包含：脚本、模板放各自目录内，不跨目录引用（magpie 按目录整体复制/链接）。
- 不提交 `node_modules`、构建产物与密钥；技能里只放能被任何 Agent 直接读的文件。

## 版本管理

每个技能独立版本，互不牵连。约定：

- **当前版本**：`SKILL.md` frontmatter 的 `metadata.version`，字符串 SemVer（如 `"0.1.0"`）。
- **变更记录**：每个技能目录一份 `CHANGELOG.md`，最新版本在最上面，首条版本必须等于 `metadata.version`。
- **发布标记**：Git tag `<技能名>/v<版本>`，例如 `code-map/v0.1.0`。同一仓库的多个技能各走自己的版本线，不要用仓库级 `v1.2.3`。
- **何时升版本**：修 bug／改措辞 → patch；新增能力、脚本参数、模板或参考章节 → minor；改目录名、删/改名 CLI、改变输出契约等不兼容变更 → major。影响技能行为的改动必须升版本。
- **基线**：此前没有版本记录的老技能，首次纳管记 `0.1.0`，CHANGELOG 写「未发布」，不补造发布日期；已有版本与记录原样保留。

```powershell
# 校验（含版本与 CHANGELOG 一致性；加 --release 要求当前版本已有 tag）
node skill-author/scripts/new-skill.mjs check . --release

# 看版本与 tag 状态 / 升版本 / 给老技能补基线
node skill-author/scripts/new-skill.mjs version . code-map
node skill-author/scripts/new-skill.mjs bump    . code-map patch
node skill-author/scripts/new-skill.mjs init    . code-map
```

评审通过、版本已提交后人工打 tag（脚本不建 tag、不提交、不推送）：

```powershell
git tag -a code-map/v0.1.0 -m "code-map v0.1.0"
git push origin code-map/v0.1.0
```

取回指定版本：

```powershell
git tag -l 'code-map/v*' --sort=-v:refname          # 列出全部版本
git show code-map/v0.1.0:code-map/SKILL.md          # 看单个文件
git archive --format=zip -o code-map-0.1.0.zip code-map/v0.1.0 code-map/   # 导出整个技能
git checkout code-map/v0.1.0 -- code-map/           # 恢复到工作树（会覆盖当前文件）
```

## 许可

[MIT](LICENSE)
