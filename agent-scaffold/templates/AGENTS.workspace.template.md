# {{PROJECT_NAME}} · 工作区主路由

这是一个**多工程工作区**：`doc/` 放共享资料，`projects/` 下每个目录是**独立工程**。
先确定涉及哪些工程。只问问题、要方案或评审时不改文件；行动边界和证据判断见 `agent/rules/00-global.md`。

## 0. 先判断题界（最重要）

| 你的任务 | 去哪 |
| --- | --- |
| 只涉及某一个工程 | 读 `projects/<工程>/AGENTS.md`，**只在那个工程内**工作 |
| 跨工程（接口约定、联调、统一规范） | 读本文件 + `agent/rules/70-isolation.md` |
| 需求、客户、共享资料 | `doc/` + `agent/context/requirements.md` |
| 不确定属于谁 | 先查 `agent/index.md` 的工程清单，仍不明确再问 |

**隔离铁律**：工程之间默认**互不读写**。跨工程修改必须说明理由并征得用户同意，且记录到 `agent/context/decisions.md`。

## 1. 工程一览

工程清单统一登记在 `agent/index.md`。新增或迁移直接下级工程时登记职责、目录和实际入口，按类型决定接入方式。

## 2. 工作区级知识

| 需要什么 | 读这里 |
| --- | --- |
| 共享需求 / 验收 | `agent/context/requirements.md`（指针到 `doc/`） |
| 跨工程决策 | `agent/context/decisions.md` |
| 工作区级进度 | `agent/context/plan.md` |
| 调研结论 | `agent/context/research/RESEARCH_INDEX.md` |
| 已归档历史 | `agent/context/archive/ARCHIVE_INDEX.md` |
| 索引总表 | `agent/index.md` |

## 3. 阶段、规则与维护

- 全流程手册在 `agent/playbooks/10~50-*.md`，规则触发条件表见 `agent/index.md`。工程内需要不同做法时，在该工程 `AGENTS.md` 写明例外与理由。
- 联调时记录参与工程的版本组合、各自验证入口和联调结果；恢复旧结论前核对 `status` 与失效条件。
- 根路由保持 ≤ 60 行；新增规则用 `agent-scaffold` 的 `extend`，新增能力用 `skill-author`。

发布新版、安装包或升级包前读 `agent/rules/00-global.md` 的发布验收条款及目标工程构建规则。
