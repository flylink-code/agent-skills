# 更新记录

## [0.6.0] - 2026-12-31

- 新增领域规范 Skill 绑定槽位与 verify 绑定提示；extend 新增 --preset dual-review 双模型盲审预设；模板补齐跨仓接口契约矩阵、外部非 Git SDK 环境变量契约、三层验证口径（单仓/合成态/待上板）与状态/严重度解耦。

## [0.5.0] - 未发布

- manifest 新增 skillVersion 与 templateHashes；新增只读 upgrade --check（支持 --recursive）：对比技能版本、marker 与模板基线，区分可安全更新、需人工合并、缺文件；兼容仅有 kitVersion 的旧 manifest。

## [0.4.0] - 2026-12-15

- 增加可选的只读发布检查：核对根目录 dist、版本、SHA-256 和联合 ZIP，支持工程验签回调。
- 单工程和工作区模板补充发布验收入口，不改变普通结构校验的依赖。

## [0.3.0] - 未发布

- `detect`、`verify` 支持只读递归盘点、工程分类、路由检查、子模块版本复核和汇总，`--verbose` 展示交接证据。
- 校验定位入口与事实卡占位，接受有理由的不适用说明，区分工程定制、可选地图与失效引用，拒绝非法参数。
- 补全接入验收、知识复核、跨工程联调进度维护和临时 Git 工作区回归测试。

## [0.2.1] - 未发布

- 精简原先针对 GPT 的写作与推进规则，按解释、评审、排查和实施区分交付边界；保留可复核证据、交接与工程隔离要求。
- 对齐工程、工作区和 `adopt` 入口，明确迁移、提交与归档的授权条件，修正代码地图只读查询和刷新流程。

## [0.2.0] - 未发布

- 文档规则接入 `humanizer-zh` 中文正文定稿流程（`templates/rules/30-docs.md`）。
- `scaffold.mjs init/adopt` 新增 `--claude-bridge`：可选生成极简 `CLAUDE.md`（`@AGENTS.md`），兼容 Claude Code 与 `AGENTS.md` 共用同一真相源。
- `scaffold.mjs verify` 增强熵控检查：支持全部规则/手册（含 `extend` 新增）的行数预算、`agent/index.md` 路由断链检测、事实卡「事实源」路径存在性核对，以及 `valid_until` 过期提醒。
- 修复 `adopt` 注入 marker 时首行紧贴前文的问题（在 marker 内补空行，仍保持区块外零字节改动）；修复 Windows CRLF 下 `status` frontmatter 校验误报；清理脚本死代码并统一 `migrate.mjs` 使用本地日期。
- 修正 `templates/index.md` 中代码地图的「导入关系」边界描述，精简 `templates/AGENTS.workspace.template.md`。

## [0.1.0] - 未发布

- 当前基线：首次纳入版本管理，内容对应提交 `eb28194`；此前无版本记录。
- 说明：脚本里的 `KIT_VERSION 2.1.0` 是生成体系的版本，不是本技能版本，保持不变；本技能版本从 `0.1.0` 起。
