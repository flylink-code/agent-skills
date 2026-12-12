---
name: agent-scaffold
description: >-
  Set up or maintain AGENTS.md and agent/ for projects and multi-project workspaces.
  适用于新旧工程接入 Agent、整理规则与交接资料、配置多工程隔离，或校验和扩展已有体系。
  普通开发、排查或查阅现有规则不需要重新接入。
metadata:
  version: "0.2.1"
---

# Agent 文件体系：全流程知识与接入

给一个工程（或一个包含多个工程的工作区）搭一套**路由式** Agent 知识体系：主文件保留构建、验证、边界与索引，
流程与规则按需读取。目标是让下一个会话（或下一个模型）不用重新问一遍、不用重做已完成的事。

## 按请求选择入口

| 请求 | 操作 |
| --- | --- |
| 盘点、评审或只要方案 | `detect`，按需 `migrate audit`；已接入时用 `verify`。只读，不运行会写文件的 `plan` |
| 新建或接入 | 按下方接入流程选择 `init` 或 `adopt`。仅接入不要求迁移旧文档 |
| 调整已有规则 | 定位原规则和引用它的手册，修改原条目，不新增重复约束；行为边界见 `agent/rules/00-global.md` |
| 新增独立规则 | 直接看末尾的 `extend`，补全规则后 `verify` |
| 升级已接入工程 | 先 `verify`，按「验收与回滚」比对模板，不用 `--force` 批量覆盖 |

## 三层预算（为什么主文件必须短）

| 层 | 文件 | 预算 | 变化频率 |
| --- | --- | --- | --- |
| 路由层 | `AGENTS.md` | ≤ 60 行 | 几乎不变 |
| 索引层 | `agent/index.md` | ≤ 120 行 | 新增能力时 |
| 内容层 | `agent/rules/*`、`playbooks/*`、`context/*` | 单文件 ≤ 200 行 | 高频 |

这些是本工具的维护预算，不是某个模型的上下文限制。入口只放工程特有的信息和按需阅读的路径。

## 生成的目录

```
AGENTS.md                     # 路由层（≤60 行）
agent/
  index.md                    # 索引层：触发条件 → 文件
  rules/                      # 约束
    00-global.md              #   任务边界、推进与停止、证据来源、交付与交接
    10-code.md                #   改代码纪律
    15-audience.md            #   受众与措辞：UI 文案、注释、TODO 写给谁；对话痕迹不进产物
    20-git.md                 #   提交、分支、回滚
    30-docs.md                #   文档类型（Diátaxis）、中文正文定稿（humanizer-zh）、摘要卡、status
    40-debug.md               #   排查铁律
    50-research.md            #   网上调研与采信标准
    60-archive.md             #   状态模型与归档
    70-isolation.md           #   多工程隔离
  playbooks/                  # 流程（全生命周期）
    10-create.md              #   立项：澄清 → 调研 → 方案对比 → 里程碑
    20-implement.md           #   实现：定位 → 小步改 → 三层验证
    30-debug.md               #   调试：固定现象 → 证伪 → 收敛
    40-optimize.md            #   优化：基线 → 单变量 → 回归
    50-archive.md             #   归档：结论、失效条件、交接包
  context/                    # 事实卡（摘要 + 指针，正文留在 docs/）
    requirements.md  hardware.md  software.md  plan.md  decisions.md
    research/RESEARCH_INDEX.md
    archive/ARCHIVE_INDEX.md  archive/_TEMPLATE.md
  .manifest.json              # 写入记录，供 verify / uninstall
```

工作区模式（`--mode workspace`）把 `AGENTS.md` 换成工作区路由（工程清单在 `agent/index.md`），
只在约定的 `projects/` 子工程内分别判定是否需要 `init` 或 `adopt`。**代码地图不在这里**：
沿用 `code-map` 的 `doc/CODE_MAP_INDEX.md` 契约，避免两套地图漂移。

## 接手入口

从目标工程现有 README、CI 或维护文档取构建目录、最小验证命令和高代价边界。已有可靠入口时直接链接。旧工程优先复用原说明，补充信息写入 `agent/context/software.md`。

## 接入流程

### Step 1 · 判定形态

```powershell
node <skill>/scripts/scaffold.mjs detect <目录>
```

| 形态 | 判据 | 做法 |
| --- | --- | --- |
| 新工程 | 无 `AGENTS.md`、无 `agent/` | `init` |
| 旧工程·干净 | 有 `AGENTS.md`，无 kit marker | 先 `migrate audit`，再 `adopt` |
| 旧工程·已接入 | 有 kit marker | `adopt`，只替换 marker 区块，幂等 |
| 多工程工作区 | 有 `doc/` + `projects/` | 根目录 `init` 或 `adopt` 加 `--mode workspace`，子工程分别处理 |

### Step 2 · 旧工程先盘点，迁移可选

```powershell
node <skill>/scripts/migrate.mjs audit <目录>          # 只读：清点文档、重复、孤儿目录
node <skill>/scripts/migrate.mjs plan  <目录>          # 生成 .agent-kit/MIGRATION.md 供人确认，动作存入同目录的 migration.plan.json
node <skill>/scripts/migrate.mjs apply <目录> --yes    # 按计划执行，git 分支上跑，逐批提交
```

只接入时，盘点后直接预览 `adopt`。明确需要整理旧文档时才生成计划。`apply` 要求 Git 工作区干净，默认建分支、移动文档或补 `status` 头并逐批提交。先让用户确认具体计划和 Git 操作；`--yes` 不能代替授权。

### Step 3 · 预览

```powershell
node <skill>/scripts/scaffold.mjs init  <目录> --dry-run
node <skill>/scripts/scaffold.mjs adopt <目录> --dry-run
```

预览使用与实际执行相同的模式和选项。概括新增、跳过、覆盖的范围和风险，不逐行复述输出。`adopt` 会补建缺失文件，并只修改既有 `AGENTS.md` 的 marker 段。

### Step 4 · 执行

```powershell
node <skill>/scripts/scaffold.mjs init  <目录> --name "工程名" [--claude-bridge]
node <skill>/scripts/scaffold.mjs adopt <目录> [--claude-bridge]
```

加 `--claude-bridge` 会生成极简 `CLAUDE.md`（`@AGENTS.md`），兼容 Claude Code 共用同一真相源；已有自定义 `CLAUDE.md` 默认跳过。

`adopt` 铁律：

1. **只增不改**：除 marker 区块外不动任何既有文件。
2. **区块内可重入**，区块外一个字节都不碰（`<!-- agent-kit:begin -->` / `<!-- agent-kit:end -->`）。
3. marker 残缺、重复或顺序错误时，`adopt` 在写入其他文件之前报错退出。
4. 已存在的索引、分片和事实卡默认跳过。`--force` 会先备份再覆盖这些文件，也会刷新工具创建的根路由。第一份备份为 `.bak`，后续使用 `.bak.1` 等编号。

### Step 5 · 填充事实卡（只写指针，不搬正文）

需求、硬件、软件三张卡按以下四段填写，示例见 `agent/rules/30-docs.md`（`verify` 会查「事实源」段里有没有可点路径）：

| 段 | 写什么 |
| --- | --- |
| `## 事实源` | 文件指针 + 哪个版本有效、哪个已作废 |
| `## 当前结论` | 结论 + 证据等级 |
| `## 未决项` | 卡在哪、谁来裁决 |
| `## 最后更新` | 日期 / 更新人 |

`plan.md` 记录当前目标、最近验证的版本与环境、命令、实际结果、证据位置和下一步判据。
事实卡只记结论和原件指针，原件移动或换版时同步核对。

### Step 6 · 验收与回滚

```powershell
node <skill>/scripts/scaffold.mjs verify    <目录>
node <skill>/scripts/scaffold.mjs uninstall <目录> --dry-run
```

`verify` 检查 marker 的数量与顺序、全部规则/手册（含 `extend` 新增）的行数预算、`agent/index.md` 路由断链、事实卡「事实源」路径格式与存在性、归档与调研索引，以及 `valid_until` 过期条目。
缺必需文件、marker 异常或路由断链时退出码为 1；手改漂移、缺失事实源路径、缺 `status`、`valid_until` 过期和可选代码地图缺失列为警告。指针指向的内容仍需人工核对。
`uninstall` 只删 manifest 记录且 hash 未变的文件，只剥 marker 区块；手工改过的保留并报告。
工程验收另做一次：让干净会话从根入口领取一个有已知判据的小任务，找到并运行对应最小验证。记录命令、结果、未覆盖项。缺设备时标「待上板」。验收失败就改误导它的入口或命令，再试同一任务。

旧工程升级时先运行 `verify`。在临时空目录用相同模式生成新版，对照差异合并需要的入口、规则和交接字段，保留原有工程命令、事实和进度。

## 把用户的新想法固化进体系

先区分本次偏好与长期约束。只有明确要长期复用、且没有对应条目的工程规则才用 `extend`：

```powershell
node <skill>/scripts/scaffold.mjs extend <目录> --title "日志必须带时间戳与设备序列号" `
  --body "现场日志缺时间戳，无法和 DUT 断电时刻对齐。" --slug log-timestamp
```

`extend` 会：按现有编号 +10 建 `agent/rules/NN-slug.md` → 往 `agent/index.md` 规则表加一行 →
在 `agent/context/decisions.md` 记一条带「为什么 / 影响面 / 可逆性」的决策 →
同步 manifest。新增规则只在索引登记。
补全新文件中的规则与示例，再运行 `verify`。跨项目复用的独立工作流可用 `skill-author`；不要把某个模型的提示词或临时回复格式固化到所有工程。

## 阶段与规则的接线

- 按 `agent/index.md` 选择当前任务需要的手册和规则，不要求依次走完五个阶段。
- 归档不是终点：每条必须有**状态 + 失效条件**；`workaround` 不得标成已修复 —— 否则下一个 agent 会把已绕过的问题当已解决。
- 需求/选型先查本地，按风险与证据缺口做外部核验；采信标准见 `rules/50-research.md`（官方文档 > 有署名工程博客 > 论坛）。

## 反模式

- ❌ 把所有规则塞进 `AGENTS.md` —— 超过预算等于没写。
- ❌ `cp AGENTS.md` 覆盖旧工程 —— 抹掉既有约定，且不可逆。
- ❌ 在 `context/` 里复制需求正文 —— 第二次变更就全过期。
- ❌ 旧工程上来就全量重构 —— 先 `audit`/`plan`，拿到用户确认再 `apply`。
- ❌ 让本 skill 接管代码地图 —— `code-map` 是 SSOT，重复造只会漂移。
- ❌ 归档只写「已完成」不写「为什么当时这么定、什么条件下会失效」—— 半年后没人敢动。
