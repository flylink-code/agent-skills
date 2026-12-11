---
name: code-map
description: >-
  Bootstrap and maintain a deterministic code map for any repository: tree-sitter/TypeScript
  symbol index rendered as Markdown pages, an import/include reference graph with hub ranking,
  and a CLI for --find / --outline / --refs / --map [--focus] / --check. Use when the user asks to 生成代码地图,
  更新代码地图, 接入代码地图, 符号索引, repo map, code map, symbol index, "给新项目做代码地图",
  多工程代码地图, 一个目录多个工程, workspace code map, monorepo code map,
  or when an agent needs symbol-level navigation and the repository has no LSP, embeddings or
  network access.
metadata:
  version: "0.2.1"
---

# 代码地图（code map）接入与维护

给一个仓库建立**确定性、可 diff、零网络**的代码地图：符号索引 + 导入级引用图 + 枢纽排序，输出为 Markdown 页面和一个查询 CLI。目标不是替代 LSP，而是让 Agent 用 1~3 次工具调用拿到 `路径:行号`，避免全仓盲扫。

**明确边界**：只有导入 / `#include` 级引用证据（没有调用图、类型推断、宏展开、动态导入）；不能据此断言「没人依赖它」。

## 工作流程

```
Task Progress:
- [ ] Step 1: 判定项目形态与索引根（单仓 / 多仓 / 嵌套 git / 非 git）
- [ ] Step 2: 复制生成器到 <项目>/doc/ 并确认依赖可解析
- [ ] Step 3: 写 codemap.config.json（roots / modules / 排除项）
- [ ] Step 4: 跑 selftest 与首次生成，记录基线数字
- [ ] Step 5: 验收（--check 零漂移、抽查行号、枢纽合理性）
- [ ] Step 6: 接线文档（AGENTS.md 段、CODE_MAP.md、codemap-guide.md）
- [ ] Step 7: 交付并说明未覆盖项
```

### Step 1: 判定项目形态

| 形态 | `roots` 怎么写 | 说明 |
| --- | --- | --- |
| 仓库即工作区根 | `["src", "src-tauri", "scripts", "doc"]` | 最常见；用 git 索引收集文件 |
| 工作区里放多个仓库 | 每个仓库各自一份 `roots`，**不要**写一张总图 | 各自生成后在工作区 `doc/` 建登记表，见「多工程工作区」一节 |
| 只有一个仓在子目录 | `["clash-verge-rev", "doc"]` | 生成物放在工作区 `doc/`，不污染仓库 |
| 非 git 目录 | 同上，但该目录没有 `.git` | 会遍历文件系统（受 `excludeSegments` 限制） |

同时确认语言：支持 Rust、TS/TSX/MTS/CTS、JS/JSX/MJS/CJS（含 `tsconfig.json` 路径别名与 `export *`）、Python、Go、Java 的声明与导入边；C/C++ 支持宏/`typedef`/头文件函数原型与本地 `#include "..."` 文件级边（固件与 `clangd` 分层配合见 [`references/embedded-cpp.md`](references/embedded-cpp.md)）；C#、Shell/PowerShell/BAT 提供声明定位（无导入边）。XAML、条件编译和宏展开不覆盖；语法诊断时如实记录。

### Step 2: 安装生成器

把 `scripts/codemap.mjs` 复制到 `<项目>/doc/codemap.mjs`（**不要**直接引用 skill 目录：skill 目录可能被清理或只读）。仓库里可以直接用安装脚本完成，它还会保留项目已有的配置：

```powershell
node <skill>/scripts/install.mjs --project <项目>     # 复制 codemap.mjs + 配置模板（不覆盖已有 config）
node <skill>/scripts/install.mjs --library            # 更新 magpie 库里的副本
node <skill>/scripts/install.mjs --all-agents         # 更新各 Agent 的 skills 目录
```

生成器默认以自身所在目录的上一级为根，因此放在 `doc/` 下即"项目根 = 工作区根"。

一个目录下有多个工程时，给每个工程各装一份（`--project` 逐个，或用 `--workspace <工作区>` 一次装完），**不要**把多个工程塞进同一份 `roots`，见「多工程工作区」一节。

依赖三个包：`typescript`、`web-tree-sitter`、`tree-sitter-wasms`（延迟加载，`--help` 无需依赖，缺包退出码 2）。语法 `.wasm` 优先顺序：`CODEMAP_WASM_DIR` → 独立官方包 `tree-sitter-<lang>` → `@vscode/tree-sitter-wasm` → `tree-sitter-wasms`（加载/ABI 失败自动回退）。包解析顺序：脚本目录 → 项目根 → 上级目录 → `CODEMAP_REQUIRE_FROM` → `CODEMAP_SIBLINGS` → `~/.codemap-deps`。新项目建议自足：

```powershell
pnpm add -D typescript web-tree-sitter tree-sitter-wasms
# 或复用已有安装
$env:CODEMAP_REQUIRE_FROM = 'D:\tools\frontend-deps'   # 该目录下要有 node_modules
```

### Step 3: 写配置

复制 `templates/codemap.config.json` 到 `<项目>/doc/codemap.config.json`，逐项确认：

| 字段 | 含义 | 注意 |
| --- | --- | --- |
| `roots` | 工作区相对路径的索引根 | 每个根单独判定 git / 非 git |
| `extensions` | 扩展名白名单（带点、小写） | 不含 `.json`/`.md`，否则地图被数据文件淹没 |
| `excludeSegments` | 路径段黑名单 | 任意层命中即排除：`node_modules`、`target`、`dist`、`generated`、`.github` |
| `excludePatterns` | 整路径正则黑名单 | 用于单点排除，如 `^repo/src-tauri/icons/` |
| `modules` | 模块路由规则（见下） | 地图可读性的核心 |
| `defaultModule` | 未命中规则的归属 | 通常 `tooling` |
| `pageRows` | 每页行数上限（1~150） | 100 足够；小了页数爆炸 |
| `hubCount` | 枢纽页保留条数 | 40 左右，和 `--map` 默认预算匹配 |
| `outputDir` / `indexFile` / `cacheFile` | 生成物位置 | 默认 `doc/codemap`、`doc/CODE_MAP_INDEX.md`、`doc/.codemap-cache.json` |

**模块规则语法**：键是路径前缀，`*` 匹配一级目录并捕获，值里的 `*` 按捕获顺序替换。

- 最长前缀优先：`src-tauri/src/*/` 比 `src-tauri/src/` 更具体，先命中。
- 末尾的 `*` **只匹配目录**：`src/*/` 路由 `src/config/a.rs`，不会把 `src/constants.rs` 变成 `src-constants.rs`；后者落到 `src/` 规则。
- 建议 10~40 个模块，按业务/分层切，不按文件类型切；模块名要和 `AGENTS.md` 里的叫法一致（如 `rust-config`、`web-services`）。

```json
"modules": {
  "src-tauri/src/*/": "rust-*",
  "src-tauri/src/": "rust-root",
  "src/*/": "web-*",
  "src/": "web-root",
  "crates/*/": "crate-*",
  "scripts/*/": "scripts-*",
  "scripts/": "scripts-root"
}
```

### Step 4: 自测与首次生成

```powershell
# 在项目根执行；验证依赖解析、提取、引用图、查询全链路（临时目录，不碰项目文件）
node <skill>/scripts/selftest.mjs

node doc/codemap.mjs --help
node doc/codemap.mjs                      # 首次全量生成
```

首次生成输出一行 JSON：`files / symbols / diagnostics / parsed / changed / pages / edges{resolved,ambiguous,unresolved}`。把这组数字记下来，写进 `CODE_MAP.md` 的"已知基线"。

selftest 与生成器用同一套依赖解析，缺包时以退出码 2 提示——先完成 Step 2 的安装再跑它。

### Step 5: 验收（缺一不可）

1. `node doc/codemap.mjs` 再跑一次：`changed=0`、`deleted=0`（幂等）。
2. `node doc/codemap.mjs --check`：退出码 0。
3. 抽查三个符号：`--find <名字>` 给出的 `:行号` 与源码声明行一致（编辑器里点开核对，不要凭印象）。
4. 运行 `node doc/codemap.mjs --map`。有可排名的导入时抽查枢纽来源。无可排名导入时，按模块抽查代表文件和声明位置。C/C++ 工程另核对板型编译参数、头文件原型及 Qt 信号槽连接。
5. 记录 `diagnostics` 数并归类原因（语法版本落后、宏、生成代码）；写进基线，不要为了 0 去调提取器。

### Step 6: 接线文档

1. `AGENTS.md` 增加 `templates/AGENTS.section.md` 的内容（改成项目自己的模块名），放在"代码任务流程"之前。
   若 `AGENTS.md` 不存在则创建；已存在时保留其他内容，仅更新代码地图段，重复执行不得重复插入。对 `.NET` 等非 Rust/TS 主体项目，明确说明地图不覆盖对应语言的引用边，不能用枢纽排行推断依赖。
2. 写 `doc/CODE_MAP.md`：三层结构、命令与语义、覆盖契约（roots/排除/各语言提取粒度）、**引用图契约与不覆盖项**、解析恢复基线、完成清单。
3. 写 `doc/codemap-guide.md`：定位顺序（`--map`/`hubs` → `--find` → `--outline` → 模块页）、本项目的模块速查表、命令、必做清单、FAQ。
4. 明确生成物归属：`CODE_MAP_INDEX.md`、`codemap/hubs.md`、`codemap/**` 只能由生成器写；手写文档放 `doc/` 根。
5. 生成器、配置、缓存、索引、地图和手写说明均位于目标项目 `doc/`；`AGENTS.md` 是项目根目录的接入指引，不是生成物。配置中的输出目录、索引和缓存不得指向 `doc/` 外。

### Step 7: 交付

报告：文件/符号/引用边/诊断数、模块数与页数、`--check` 结果、抽查过的符号与行号、未覆盖项（语言、外部 crate、宏、动态导入）。不要把"没跑"写成"已验证"。

## 多工程工作区（一个目录下多个工程）

一个目录里并排放着几个独立工程（各自 `.git`、语言可能不同）时，**每个工程各自生成一份地图**，工作区根目录只放一张登记表。不要用 `roots: ["工程A", "工程B"]` 做一张总图：配置只有一份会互相妥协，索引随工程数线性膨胀，单缓存让改一个工程连带重写别的工程页面，而且生成物只能落在 `<root>/doc/`、根总图进不了任何工程仓库。展开的理由与生态对照见 [`references/workspace.md`](references/workspace.md)。

### 落地步骤

1. 一次把每个工程接上（已有配置不覆盖），并在工作区 `doc/` 放编排脚本、登记表与 `AGENTS.md` 片段：
   ```powershell
   node <skill>/scripts/install.mjs --workspace <工作区>
   ```
   工作区还没有 `doc/codemap-workspace.json` 时，会把「看起来是工程」的一级子目录（有 `.git` / `src/` / `package.json` / `Cargo.toml` 等）全部接上，并据此写一份登记表；已有登记表时只装表里列出的工程，未登记的目录会被列出来提醒。
2. 逐工程改各自的 `doc/codemap.config.json`：`roots` / `extensions` 按该工程的语言定，`modules` 按该工程的业务切（不同工程不必一致）。
3. 改 `doc/codemap-workspace.json`：`projects`（名字 + 相对路径）、`shared`（人工确认的共用头文件）、`indexFile`。省略该文件时会自动发现「含 `doc/codemap.config.json` 的一级子目录」。
4. 生成登记表：`node doc/codemap-workspace.mjs build`。产物 `doc/CODE_MAP_INDEX.md` 只有一张工程表（目录、索引根、文件/符号/诊断数、地图入口），供 Agent 先挑工程。
5. 接线根 `AGENTS.md`：用 `templates/AGENTS.section.workspace.md`。

### 编排脚本的语义

| 命令 | 行为 |
| --- | --- |
| `build` | 依次在**每个工程目录内**跑它自己的 `doc/codemap.mjs`（保留各自的增量缓存），再重写根登记表；有工程失败则退出码 1（`--allow-missing` 可放行未接入的工程） |
| `check` | 核对各工程地图与工作区登记表。工程失败、登记表缺失或过期时退出码为 1 |
| `find <名字>` | **只读**各工程 `doc/.codemap-cache.json` 做符号检索，按工程分组输出 `工程/文件:行号`，不触发任何重新解析 |
| `list` | 每个工程的 `ok` / `not-built` / `no-generator` 状态 |

### 三条边界

- **不合并地图**：不存在「跨工程枢纽页」，也不做跨工程引用边——两份地图没有共同解析器，连一条边就是猜。
- **登记表是生成物**：只能由 `codemap-workspace.mjs` 写；不许手改。
- **隔离**：Agent 在某个工程里干活时，只读该工程自己的 `doc/`；根登记表只用来选工程，不替代工程内导航。

## 日常维护

- 任何文件增删改后：`node doc/codemap.mjs` → `node doc/codemap.mjs --check`。
- 多工程工作区：只重跑你改的那个工程；提交前跑 `node doc/codemap-workspace.mjs check`，它会汇总所有工程。
- 只改一个模块且缓存已热：`--module <名字>`；跨模块或改配置时必须无参数全量。
- 机器可读输出：`--find` / `--outline` / `--refs` 加 `--json`；`--refs <名字|文件>` 查导入/包含者；`--map --focus <文件> --tokens N` 按 Personalized PageRank 聚焦当前任务相关文件。
- 缓存可随时删；删除后会全量重解析，结果不变。
- 生成物随代码提交，评审时当作 diff 看；**不要手改**。
- 升级生成器后先删缓存再生成（缓存带脚本指纹，通常会自动失效）。

## 排错

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `Cannot resolve "typescript"` | 依赖不在解析范围 | 项目内 `pnpm add -D` 三件套，或设 `CODEMAP_REQUIRE_FROM` |
| `No ... codemap.config.json` | 配置不在脚本同目录 | 放到 `<项目>/doc/`，或 `CODEMAP_CONFIG` 指定绝对路径 |
| 模块名带扩展名（`rust-main.rs`） | 规则末尾 `*` 把文件当目录 | 补更具体的 `.../src/` 规则（生成器已按"末尾 `*` 仅目录"处理，旧版需升级） |
| 页数暴涨 / 地图太大 | `modules` 太细或 `pageRows` 太小 | 合并模块、`pageRows` 回到 100、收紧 `extensions` |
| `--module` 报缓存无效或越界 | 冷缓存或有模块外改动 | 用无参数全量生成 |
| `--check` 报漂移 | 改了代码没重新生成 | `node doc/codemap.mjs` 后重跑 |
| 枢纽排名反直觉 | 入度只统计导入；外部 crate 与同名歧义不计 | 看 `edges` 三个计数；必要时在 `CODE_MAP.md` 写明局限 |
| 诊断数突增 | 新语法超出语法快照（如 async 闭包、`&raw` 借用） | 更新基线并在汇报中说明；不要手改页面 |
| 非 git 目录漏文件 | 遍历受 `excludeSegments` 限制 | 检查排除段是否误伤 |
| `build` 报 `fail <工程> no-generator` | 该工程没装生成器 | `--workspace` 重跑一次，或 `--project <工程>` |
| `build` 提示 `parsed nothing`（`files=0`） | 该工程的 `roots`/`extensions` 与语言不符 | 改该工程的 `doc/codemap.config.json` |
| 登记表里缺某个工程 | 没写进 `codemap-workspace.json`，该工程也还没有配置文件 | 补 `projects`，或先给它 `--project` 接入后重跑 `build` |

## 设计约束（改生成器时守住）

- **确定性**：不写时间戳、机器路径；同一输入逐字节相同。
- **只读查询**：`--find`/`--outline`/`--map` 不得写文件。
- **诚实计数**：歧义与未解析分开计数，绝不按名字猜一条边。
- **增量安全**：`--module` 遇到模块外改动直接报错，而不是悄悄产出半新半旧的页面。
- **零依赖侵入**：不往项目里加 runtime 依赖；缺包时给出可执行的修复提示。
