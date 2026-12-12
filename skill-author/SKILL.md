---
name: skill-author
description: >-
  Create, improve, validate and version reusable skills in this repository.
  适用于编写或优化 SKILL.md、把流程做成技能、区分工程规则与技能，或维护技能登记、版本和 CHANGELOG。
metadata:
  version: "0.2.0"
---

# 新增、优化与校验技能

本仓库约定：**一个目录一个技能**，目录名 = `SKILL.md` frontmatter 的 `name`；
技能目录自包含（脚本、模板都在自己目录内）；README 有一张技能表。
每个技能独立版本：`SKILL.md` 的 `metadata.version`（字符串 SemVer）+ 技能目录内的
`CHANGELOG.md`；发布用 `<skill>/v<version>` 形式的 Git tag。

## 先判断：该写规则还是技能

| 判断 | 写什么 |
| --- | --- |
| 本次回复的语气、长度或临时指示 | 只在本次应用，不自动写入技能或工程规则 |
| 长期有效的工程约束 | 更新对应规则；独立新规则可用 `agent-scaffold extend` |
| 多步流程、有脚本、只在某类任务才用到 | 技能：本 skill |
| 只对某个目录/文件类型生效 | 规则 + 路径条件，别做成技能 |
| 需要跑命令产生产物（地图、清单、脚手架） | 技能 + `scripts/` |

`description` 用简短的自然语言说明能力和触发场景。容易与其他技能混用时再写边界，不堆同义词、参数表或整套流程。

## 按请求选择流程

- **评审或校验**：读入口、相关模板与脚本，运行只读检查，报告具体问题和影响。不改文件或升版本。
- **优化已有技能**：查清哪些指令改变实际行为、哪些会写入生成物。直接修改原件并同步对应引用，不用 `new --force` 重建。按下方约定更新版本和变更记录，再校验。
- **新建**：确定名称、触发条件和交付物，生成骨架，补全正文，核对 README 登记并校验。初始版本不重复升版。
- **发布**：提交、打 tag 和推送是独立动作，按授权执行；普通编辑到本地校验结束。

### 生成骨架

```powershell
node <skill>/scripts/new-skill.mjs new <仓库目录> my-skill --desc "一句话作用 + 什么时候用"
```

生成 `my-skill/SKILL.md`（带 frontmatter、`metadata.version: "0.1.0"` 与章节骨架）、
`my-skill/scripts/` 和 `my-skill/CHANGELOG.md`（基线 `0.1.0`，标「未发布」）；
同时在 README 技能表末尾追加一行。加 `--dry-run` 可预览；覆盖已有技能需要显式 `--force`。

### 正文该写什么

- 写清目标、必要输入、关键选择、产物及验收方法。只为有依赖顺序或容易误操作的步骤固定流程；区分查询和写入，列出实际存在的命令。
- 维护旧提示词时，保留能验证的要求。例如把「必须做到底」改成「要求修复时运行相关回归；只评审时给出位置、影响和依据」。不要照搬某个模型的回答模板、内部工作方式或宿主工具策略。
- 只有依赖特定模型、客户端或工具的能力才写专用指令，注明适用条件和不可用时的处理。可选功能不应成为通用流程的前置条件。

本仓库建议 `SKILL.md` ≤ 200 行；超了就把细节挪到
`references/*.md`，在正文里留一句「需要 X 时读 references/x.md」。

### 校验

用一个应触发的请求和一个相邻但不应触发的请求核对描述。涉及脚本或模板时，在临时目录验证实际产物和写入范围；有预览模式时核对预览与执行是否一致。结构检查通过不代表行为正确。

```powershell
node <skill>/scripts/new-skill.mjs check <仓库目录>
node <skill>/scripts/new-skill.mjs list  <仓库目录>
node --test <skill>/tests/versioning.test.mjs   # 版本管理回归：缺版本/非法 SemVer/tag/bump/new/init
```

`check` 分两级：

- **错误**（退出码 1）：仓库根有 `SKILL.md`；某技能缺 frontmatter / 缺 `name` / `name` 与目录名不一致；
  `description` 少于 10 字符；缺 `metadata.version` 或不是合法 SemVer；缺 `CHANGELOG.md`；
  CHANGELOG 首条与 `metadata.version` 不一致、版本重复；已有 skill tag 不符合 `<skill>/v<semver>`。
- **警告**：`description` 或正文仍含生成器占位项；描述未匹配常见场景用语（如「用于」「Use when」，仅作提示）；README 技能表里没有该行；
  `SKILL.md` 超 200 行（细节挪进 `references/`）；`scripts/` 里混了非脚本文件；
  某目录有内容却没有 `SKILL.md`（多半是写漏了，不会被当成技能）；
  版本没加引号；未打 tag 却写了发布日期；已打 tag 但 CHANGELOG 仍标「未发布」。

## 独立版本管理

**版本放在哪里**

| 内容 | 位置 | 规则 |
| --- | --- | --- |
| 当前版本 | `SKILL.md` frontmatter `metadata.version` | 带引号的 SemVer 字符串，如 `"0.1.0"` |
| 变更记录 | `<skill>/CHANGELOG.md` | 最新版本在最上面，首条版本必须等于 `metadata.version` |
| 发布标记 | Git tag `<skill>/v<version>` | 例 `code-map/v0.1.0`，指向版本一致的提交 |

**什么时候升版本**

| 变更 | 版本段 | 例子 |
| --- | --- | --- |
| 修 bug、改措辞、补反模式，不影响用法 | patch | `0.1.0 → 0.1.1` |
| 新增能力、脚本参数、模板、参考章节，向后兼容 | minor | `0.1.0 → 0.2.0` |
| 改目录名、删/改名 CLI、改变输出契约等不兼容变更 | major | `0.2.0 → 1.0.0` |

只要改了技能行为、契约、脚本或模板，就必须升版本；纯排版笔误可并入下一个版本。
没有历史版本的老技能，首次纳管记 `0.1.0` 当前基线，CHANGELOG 日期写「未发布」；
**不要补写没有发生过的发布日期**，也不要把已有版本的记录改掉。

**常用命令**（只读写工作树，不建 tag、不提交、不推送）

```powershell
node <skill>/scripts/new-skill.mjs version <仓库> [<skill>]        # 当前版本、CHANGELOG 首条、tag 状态
node <skill>/scripts/new-skill.mjs bump    <仓库> <skill> patch    # 升版本并加 CHANGELOG 首条
node <skill>/scripts/new-skill.mjs check   <仓库> --release        # 发布前校验：当前版本必须有 tag
node <skill>/scripts/new-skill.mjs init    <仓库> [<skill>...]     # 老技能补 metadata.version 与基线 CHANGELOG
```

**打 tag 与取回指定版本**

```powershell
# 评审通过、版本已 bump 并提交后，人工打 annotated tag（不自动推送）
git tag -a code-map/v0.1.0 -m "code-map v0.1.0"
git push origin code-map/v0.1.0

# 列出某技能的全部版本
git tag -l 'code-map/v*' --sort=-v:refname

# 看指定版本里的单个文件
git show code-map/v0.1.0:code-map/SKILL.md

# 导出指定版本的整个技能目录
git archive --format=zip -o code-map-0.1.0.zip code-map/v0.1.0 code-map/

# 把指定版本恢复到工作树（会覆盖当前文件，先确认没有未保存修改）
git checkout code-map/v0.1.0 -- code-map/
```

tag 名含 `/` 是 Git 允许的引用格式；同一仓库有多个技能时，用 `<skill>/v...` 才能分清版本线，
不要把所有技能混成仓库级 `v1.2.3`。

## 提交前自检

1. 换一个模型只看 `description`，它知道什么时候该用这个技能吗？
2. 只读正文不看脚本，能照着跑通吗？
3. 脚本在干净目录里能跑吗（不依赖当前工作目录、不依赖已存在的中间产物）？
4. 失败时给的是「下一步」还是「报错就停」？

## 反模式

- ❌ 在仓库根放 `SKILL.md` —— magpie 会装成 `magpie-skill-<数字>`。
- ❌ 目录名与 `name` 不一致 —— magpie 用目录名、DSH 读 frontmatter，两边会分裂。
- ❌ 把长流程塞进 `description` —— 每个会话都要付这份 token，而正文可能一次都不读。
- ❌ 技能之间互相 `require` 对方目录里的脚本 —— 安装时只复制单个目录，会断。
- ❌ 把一次失败的补救动作设成所有任务的必经步骤。
- ❌ 改了技能却不升版本 —— tag、CHANGELOG 和实际内容对不上，取回旧版本会拿错。
- ❌ 先打 tag 再补 `metadata.version` / CHANGELOG —— `check --release` 会拦；顺序是改内容 → bump → 提交 → tag。
- ❌ 给未发布的版本编造发布日期 —— 没有 tag 就写「未发布」，日期只在真正发布时填。
- ❌ 用 `v1.2.3` 或 `code-map-1.2.3` 当 tag —— 约定是 `<skill>/v<semver>`，check 会把前者报错。
