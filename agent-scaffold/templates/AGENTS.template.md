# {{PROJECT_NAME}} · Agent 主路由

## 接手工程

接入时从现有 README、CI 或维护者说明核对下表。已有可靠文档时直接链接到对应小节。尚未实测的入口标「待验证」。

| 接手时需要知道什么 | 本工程入口 |
| --- | --- |
| 从哪个目录、用什么环境构建或启动 | （填写工作目录、命令或说明链接） |
| 怎样验证本次改动 | （填写最小测试命令、通过判据，以及需要设备才能验证的部分） |
| 哪条边界最容易改错 | （填写工程独有的依赖方向、不可改目录或适用硬件版本） |
| 适用领域规范 Skill | （按需填写，如 `embedded-mcu-rules` / `embedded-linux-rules` / `general-app-rules` / `coding-standard`） |

## 按任务取资料

- 只问问题、要方案或评审时不改文件。需要判断行动边界、证据或交付方式 → `agent/rules/00-global.md`。
- 续接工作 → `agent/context/plan.md`，先核对最近一次验证的版本和结果。
- 确认需求或协议 → `agent/context/requirements.md`、`agent/context/software.md` 中的现行原件。
- 遇到似曾解决的问题 → `agent/context/archive/ARCHIVE_INDEX.md`，核对状态与失效条件。
- 定位陌生代码 → 用工程现有导航或 `doc/CODE_MAP_INDEX.md`。
- 选择阶段手册、查规则、硬件事实或历史决策 → `agent/index.md`，按触发条件选读。

发布新版、安装包或升级包前读 `agent/rules/00-global.md` 的发布验收条款及目标工程构建规则。
