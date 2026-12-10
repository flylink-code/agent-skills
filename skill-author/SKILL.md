---
name: skill-author
description: >-
  Create, validate and register new skills in this repository following its conventions: one
  directory per skill, directory name equal to the SKILL.md frontmatter `name`, self-contained
  scripts/templates, README skill-table entry, and a cheap always-loaded description that does
  not duplicate the body.
  Use when the user asks to 新增技能, 写一个 skill, 生成 SKILL.md, 把这个流程做成技能,
  校验技能目录, 更新 README 技能表, 技能版本管理, 升版本, 打 skill tag, 更新 CHANGELOG,
  或者判断「这条要求该写成规则还是技能」.
metadata:
  version: "0.1.0"
---

# 新增与校验技能

本仓库约定：**一个目录一个技能**，目录名 = `SKILL.md` frontmatter 的 `name`；
技能目录自包含（脚本、模板都在自己目录内）；README 有一张技能表。
每个技能独立版本：`SKILL.md` 的 `metadata.version`（字符串 SemVer）+ 技能目录内的
`CHANGELOG.md`；发布用 `<skill>/v<version>` 形式的 Git tag。

## 先判断：该写规则还是技能

| 判断 | 写什么 |
| --- | --- |
| 一句话就能说清的约束，任何任务都要遵守 | 规则：`agent-scaffold extend`（进 `agent/rules/`） |
| 多步流程、有脚本、只在某类任务才用到 | 技能：本 skill |
| 只对某个目录/文件类型生效 | 规则 + 路径条件，别做成技能 |
| 需要跑命令产生产物（地图、清单、脚手架） | 技能 + `scripts/` |

**关键**：`description` 是常驻上下文（每个会话都会看到），正文只在命中时才读。
所以 `description` 要把「什么时候用」写全（中英文关键词都放），正文只放步骤。

## 工作流程

```
Task Progress:
- [ ] Step 1: 确认 name（小写连字符）、作用一句话、触发关键词
- [ ] Step 2: 生成骨架 node scripts/new-skill.mjs new <仓库> <name> --desc "..."（含版本与 CHANGELOG）
- [ ] Step 3: 写正文：为什么 / 工作流程 / 命令 / 反模式
- [ ] Step 4: 脚本实测（至少跑一次 dry-run 与一次真实执行）
- [ ] Step 5: node scripts/new-skill.mjs check <仓库> 全绿（含版本一致性）
- [ ] Step 6: 按变更幅度 bump 版本；README 已登记；提交（tag 在评审后单独打）
```

### Step 2 · 生成骨架

```powershell
node <skill>/scripts/new-skill.mjs new <仓库目录> my-skill --desc "一句话作用 + 什么时候用"
```

生成 `my-skill/SKILL.md`（带 frontmatter、`metadata.version: "0.1.0"` 与章节骨架）、
`my-skill/scripts/` 和 `my-skill/CHANGELOG.md`（基线 `0.1.0`，标「未发布」）；
同时在 README 技能表末尾追加一行。加 `--dry-run` 可预览；覆盖已有技能需要显式 `--force`。

### Step 3 · 正文该写什么

| 章节 | 内容 | 不要写 |
| --- | --- | --- |
| 为什么 / 解决什么 | 症状 → 对应件，让人信服 | 空泛的价值主张 |
| 工作流程 | 编号步骤 + 每步命令 + 判定标准 | 把整篇文档复述一遍 |
| 目录 / 契约 | 产物路径、配置键、CLI | 实现细节 |
| 反模式 | 明确「别这么干」及其后果 | 泛泛的「注意安全」 |

行数：`SKILL.md` 建议 ≤ 200 行（模型读长文件会漏后段）；超了就把细节挪到
`references/*.md`，在正文里留一句「需要 X 时读 references/x.md」。

### Step 5 · 校验

```powershell
node <skill>/scripts/new-skill.mjs check <仓库目录>
node <skill>/scripts/new-skill.mjs list  <仓库目录>
node --test <skill>/tests/versioning.test.mjs   # 版本管理回归：缺版本/非法 SemVer/tag/bump/new/init
```

`check` 分两级：

- **错误**（退出码 1）：仓库根有 `SKILL.md`；某技能缺 frontmatter / 缺 `name` / `name` 与目录名不一致；
  `description` 少于 10 字符；缺 `metadata.version` 或不是合法 SemVer；缺 `CHANGELOG.md`；
  CHANGELOG 首条与 `metadata.version` 不一致、版本重复；已有 skill tag 不符合 `<skill>/v<semver>`。
- **警告**：`description` 里没有触发关键词（`Use when` / `当用户…`）；README 技能表里没有该行；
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
- ❌ 只写「怎么做」不写「什么时候不该用」—— 模型会在不该用的时候用它。
- ❌ 改了技能却不升版本 —— tag、CHANGELOG 和实际内容对不上，取回旧版本会拿错。
- ❌ 先打 tag 再补 `metadata.version` / CHANGELOG —— `check --release` 会拦；顺序是改内容 → bump → 提交 → tag。
- ❌ 给未发布的版本编造发布日期 —— 没有 tag 就写「未发布」，日期只在真正发布时填。
- ❌ 用 `v1.2.3` 或 `code-map-1.2.3` 当 tag —— 约定是 `<skill>/v<semver>`，check 会把前者报错。
