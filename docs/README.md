# 文档索引

- 版本：v0.1
- 日期：2026-11-29
- 状态：契约核心模块与 CLI 已实现；160 项 pytest 通过（本机 Python 3.12）；可选 GPU 链路未验证

本目录描述 `Anime2Real-Tool-ExtractVoice` 的命令、数据流、复核与权利边界。当前 160 项测试通过；本轮已补充输出扩展名/受保护目录、`reviewed_at` 5 分钟上限与单调追加、复核懒校验 WAV、HTTP 1s timeout、`validate --export` 交叉核对等行为。

| 文档 | 内容 | 适合谁 |
|---|---|---|
| [architecture.md](architecture.md) | 流水线、模块边界、数据模型、不变量、已知限制 | 实现者、评审者 |
| [cli.md](cli.md) | 命令、参数、输出、退出码 | 使用者、实现者 |
| [review.md](review.md) | 复核包、`labels.jsonl`、HTTP、离线 HTML、锁 | 复核者、实现者 |
| [outputs.md](outputs.md) | 工作区布局、候选/标签/导出字段、路径规则 | 使用者、下游集成者 |
| [rights.md](rights.md) | 工具与数据集边界、许可、媒体/模型/声优权利 | 所有使用者 |
| [development.md](development.md) | 开发、测试、CI、TDD、Windows/中文路径 | 贡献者、维护者 |

## 阅读顺序

1. 第一次使用：读根目录 [README](../README.md)，再按 [cli.md](cli.md) 的契约路径操作。
2. 准备复核：读 [review.md](review.md) 的“人工闸门”“标签格式”“离线 HTML”。
3. 准备导出或接入下游：读 [outputs.md](outputs.md) 的 `exports/` 部分。
4. 准备分发或商用评估：读 [rights.md](rights.md) 与 [COMMERCIAL.md](../COMMERCIAL.md)。
5. 准备改代码：读 [architecture.md](architecture.md) 与 [development.md](development.md)。

## 术语

| 术语 | 含义 |
|---|---|
| 工作区（root） | `--workspace` 指定；`init` 创建 `project.json` 与默认目录 |
| 候选（candidate） | `segment` 从音频切出的片段；`candidates.jsonl` 一行一条；不是标签 |
| 参考片段（reference） | 用户提供的本地片段；`score` 只用它计算相似度排序 |
| 分数（score） | 余弦相似度/差值；`score_kind=ranking_only`，不是概率/准确率/说话人确认 |
| 决策（decision） | `accept` / `reject` / `unsure`；只有 `accept` 可导出 |
| 标签（label） | `labels/labels.jsonl` 一行一条人工决策；最新 `reviewed_at` 生效 |
| stale | 标签 `candidate_fingerprint` 缺失/与当前候选不一致（覆盖 ID、哈希、时长、转写、来源、语言、时间）；旧 `accept` 不得导出 |
| 导出（export） | 只含 `accept` 的 `exports/<run>/`：wavs + metadata + manifest + export.json |
| 契约 | `candidate`/`labelstore`/`workspace`/`review_ui`/`dataset`/`check` 定义的行为 |

## 验证状态

| 项目 | 状态 |
|---|---|
| 契约核心模块 | `candidate`/`labelstore`/`workspace`/`review_ui`/`dataset`/`check` 有测试；160 项 pytest 通过（本机 Python 3.12） |
| 契约 CLI | 已接线；`extractvoice --help` 显示 `doctor/init/extract/.../validate`；本机 Python 3.12 |
| 可选 GPU 链路 | 未做真实媒体端到端验收；CI 不安装 |
| 旧标签兼容 | 旧标签缺 `candidate_fingerprint` 仍可读，但 review/stats/export/validate 均按 stale 处理；需重新复核 |
| Windows 中文路径 | 契约模块测试覆盖中文/空格根与中文候选 ID；未做浏览器端到端 |
| CI | 手动 `workflow_dispatch`；矩阵 3.10/3.12；核心安装、compileall、pytest、`--help`；未在远端运行 |

仍未验证：可选后端真实媒体/GPU、Python 3.10 本机、真实浏览器播放/Range、大候选集性能、`separate auto`（CPU+warning）、Demucs 模型目录启发式校验、上游离线行为，以及 `review-html` 在 Windows 短/长 Unicode 路径混用时的相对音频路径。

残余限制：`LabelsLock` 陈旧锁接管 TOCTOU 未修；前端同候选快速乱序响应未修（服务端全落盘/单调，UI 可能旧响应覆盖）；HTTP handler 1s timeout，空闲 keep-alive 不阻塞退出，活跃长请求仍可能延迟。

## 状态标记

- **契约**：实现必须满足；变更需要同步文档与测试。
- **已验证**：有实际命令/测试记录，并写明环境。
- **未验证**：没有在本仓库实际运行过；不能写成“已通过”。
- **试点**：只在试点环境验证过流程，不代表本仓库端到端可用。

## 维护规则

- CLI 参数、默认值、字段名、退出码变化时，必须同时更新 [cli.md](cli.md)、[outputs.md](outputs.md) 与相关测试。
- 候选/标签/导出 schema 变化必须提升 `schema_version`，并提供旧数据读取或迁移说明。
- 任何新增媒体、模型、真实标注或凭据都不得提交；见 [development.md](development.md)。
- 许可与权利表述变化时，同步 [README](../README.md)、[rights.md](rights.md)、[ASSETS.md](../ASSETS.md)、[NOTICE](../NOTICE) 与 [LICENSE-HISTORY.md](../LICENSE-HISTORY.md)。
- 未验证项不得写成“已通过”；新增验证结果写明命令、环境与日期。
