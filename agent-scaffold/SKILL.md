---
name: agent-scaffold
description: >-
  Set up or maintain AGENTS.md and agent/ for projects and multi-project workspaces.
  适用于新旧工程接入 Agent、整理规则与交接资料、配置多工程隔离、递归检查子模块、
  复核工程进度、检查技能与模板版本、扩展规则或检查发布归档。
  普通开发和排查沿用已有入口。
metadata:
  version: "0.8.0"
---

# 工程 Agent 入口与交接

让接手者从根入口找到工程命令、任务边界和有效证据。按请求选择操作，保留已有工程约定。

## 选择入口

| 请求 | 操作 |
| --- | --- |
| 盘点、评审、只要方案 | `detect`，旧工程按需 `migrate audit`，已接入工程用 `verify` |
| 检查或升级已接入工程 | 先 `upgrade --check`，再 `upgrade --apply [--dry-run]` 安全同步未定制模板，手工定制项按提示合并 |
| 新建或接入工程 | 预览后执行 `init` 或 `adopt` |
| 修改已有规则 | 定位原条目和引用它的手册，合并重写而非重复追加 |
| 增加独立规则 | `extend`，补全规则后 `verify` |
| 检查交付物或接入验签 | 读取 [发布检查](references/release.md) |

接入、迁移旧文档与整改业务代码分别确定范围和验收条件；仅盘点时使用只读命令。

## 只读盘点与复核

```powershell
node <skill>/scripts/scaffold.mjs detect  <目录> --recursive
node <skill>/scripts/scaffold.mjs verify  <目录> --recursive --verbose
node <skill>/scripts/scaffold.mjs upgrade <目录> --check --recursive
node <skill>/scripts/migrate.mjs  audit   <目录>
```

单个工程可省略 `--recursive`；需要日期、最近验证和 Git 信息时加 `--verbose`。

- 按 `.gitmodules`、索引、独立仓库和常见工程目录逐层发现；非标准路径在父级索引登记直接下级入口。
- 区分项目、聚合工作区、文档仓和空骨架；测试与示例按维护需求判断，单列未初始化模块。
- 核对父仓 gitlink、实际 HEAD 和相同 origin 的各挂载版本，保留不同产品的版本选择。
- 复核进度时对照 README、CI、构建测试脚本、实现、日志和获准读取的联调记录，核实已完成项、过期结论和证据缺口。
- 按结构错误、优先补充和可暂缓报告位置、依据与影响；日期和文件存在只作为线索。

## 接入工程

先查现有 `AGENTS.md`、README、CI、构建脚本和维护说明，提取工作目录、最小验证命令及高代价边界。

| 现状 | 操作 |
| --- | --- |
| 无入口和受管目录 | `init` |
| 已有自定义入口或遗留资料 | 先盘点，再 `adopt` |
| 已有 marker 或 manifest | 先核对当前状态，按需补建文件或更新 marker |
| 多工程聚合目录 | 根目录加 `--mode workspace`，各级独立工程分别判定 |

```powershell
node <skill>/scripts/scaffold.mjs init  <目录> --name "工程名" --dry-run
node <skill>/scripts/scaffold.mjs adopt <目录> --dry-run
```

预览和执行使用相同模式及选项；核对新增、跳过和覆盖范围后去掉 `--dry-run`。
需要 Claude Code 共用入口时加 `--claude-bridge`，生成内容为 `@AGENTS.md` 的 `CLAUDE.md`。

- 自定义 `AGENTS.md` 只注入或更新 `<!-- agent-kit:begin -->` 与 `<!-- agent-kit:end -->` 之间的区块，区块外保持原字节。
- marker 残缺、重复或顺序错误时先修复边界；工具创建的完整路由沿用原有模式，避免重复注入。
- 既有索引、规则、事实卡和自定义桥接默认保留；`--force` 会先备份（`.bak`、`.bak.1`…）再覆盖。

## 填写入口与事实

预算：路由 `AGENTS.md` ≤ 60 行，索引 `agent/index.md` ≤ 120 行，规则、手册和事实卡单文件 ≤ 200 行。

- 根入口记录工作目录、环境、构建或启动方式、最小验证、工程独有边界和适用领域规范 Skill。
- 工作区索引登记直接下级的职责和入口，跨仓契约记录生产者、消费者及合成态验证入口。
- `requirements.md`、`software.md`、`hardware.md` 分别记录需求范围、技术栈与外部 SDK 契约、硬件型号与验证环境。
- 事实卡保留「事实源」「当前结论」「未决项」「最后更新」；引用有效原件，缺外部必要依赖标 `BLOCKED`，不适用时在事实源写「不适用。具体原因」。
- `plan.md` 记录当前目标、版本组合、验证环境、命令、实际结果、证据位置和下一步判据。
- 重要取舍进入 `decisions.md`；归档记录状态和失效条件，保留 `workaround` 与已解决的区别。

按技术栈选用 `embedded-mcu-rules`、`embedded-linux-rules`、`general-app-rules` 或 `coding-standard`。
代码地图沿用 `code-map` 的 `doc/CODE_MAP_INDEX.md`；已有可靠说明直接链接原件。

## 升级与迁移

```powershell
node <skill>/scripts/scaffold.mjs upgrade <目录> --check --recursive
node <skill>/scripts/scaffold.mjs upgrade <目录> --apply --dry-run --recursive
node <skill>/scripts/scaffold.mjs upgrade <目录> --apply --recursive
```

`upgrade --check` 只读比较 manifest 的 `skillVersion`、`kitVersion`、模板基线与预设规则（如 `dual-review`），区分可安全更新、需人工合并、缺文件和过期 marker。

`upgrade --apply` 自动更新未手工定制的内置模板、marker 区块（区块外不改）与未定制预设规则并同步 manifest；**已定制文件一律保留并提示人工合并**（缺模板基线的旧 manifest 亦跳过不覆写），避免用 `--force` 批量覆盖。完成人工合并后跑 `verify` 验收。

仅在明确整理旧文档时执行迁移：

```powershell
node <skill>/scripts/migrate.mjs plan  <目录>
node <skill>/scripts/migrate.mjs apply <目录> --yes
```

`plan` 在 `.agent-kit/` 写入 `MIGRATION.md` 和 `migration.plan.json`；`apply` 要求 Git 工作区干净，默认建分支并逐批提交，执行前先确认具体计划与 Git 授权。

## 扩展规则与独立审核

已有约束直接修改原条目；长期独立规则用 `extend`，跨工程复用的独立能力交给 `skill-author`。

```powershell
node <skill>/scripts/scaffold.mjs extend <目录> --title "日志带设备序列号" --slug log-device --body "便于关联现场日志"
node <skill>/scripts/scaffold.mjs extend <目录> --preset dual-review
```

`extend` 按已有编号加 10 创建规则，同步索引、决策记录和 manifest；先用 `--dry-run` 预览。规则按索引触发，根路由保持简短；自定义规则补全适用范围、判据与示例。

`dual-review` 用于需异构模型独立审核的高风险任务；普通小修按影响面做回归和实仓冒烟。启用审核时先约定范围与轮次，复审只签收原问题和直接回归。通用停止条件见 `agent/rules/00-global.md`，具体执行见索引登记的双模型规则。

## 验收与回滚

```powershell
node <skill>/scripts/scaffold.mjs verify    <目录>
node <skill>/scripts/scaffold.mjs uninstall <目录> --dry-run
```

`verify` 检查路由、marker、文件预算、事实源、扩展规则登记、索引和过期条目（结构错误返回 1，非法参数返回 2），逐项核对占位、失效路径、缺状态和未验证提示。

接入验收从根入口选一个有明确判据的小任务，找到并运行最小验证，记录结果和未覆盖项；区分单仓静态、跨仓合成态和真机证据，缺实板标「待上板」。卸载前先预览，`uninstall` 只删除哈希未变的受管文件、剥离 marker，保留并报告手工修改。
