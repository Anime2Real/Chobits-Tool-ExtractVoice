<div align="center">
	<h1>Anime2Real-Tool-ExtractVoice</h1>
	<p>本地角色语音提取工具：角色无关、离线优先、人工复核</p>
	<p>
		<a href="https://github.com/Anime2Real/Anime2Real-Tool-ExtractVoice"><img alt="GitHub" src="https://img.shields.io/badge/GitHub-Anime2Real--Tool--ExtractVoice-181717?logo=github"></a>
		<a href="LICENSE"><img alt="Code: PolyForm NC 1.0.0" src="https://img.shields.io/badge/Code-PolyForm%20NC%201.0.0-orange.svg"></a>
		<a href="LICENSE-DOCS"><img alt="Docs: CC BY-NC-SA 4.0" src="https://img.shields.io/badge/Docs-CC%20BY--NC--SA%204.0-lightgrey.svg"></a>
		<img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-blue.svg">
		<img alt="Tests: 160 passing" src="https://img.shields.io/badge/Tests-160%20passing-brightgreen.svg">
		<img alt="Status: MVP contract" src="https://img.shields.io/badge/Status-MVP%20contract-yellow.svg">
	</p>
</div>

> **状态（2026-11-29）**：MVP 契约已接通 CLI：`candidate`、`labelstore`、`workspace`、`review_ui`、`dataset`、`check` 与 `cli` 已实现，当前 **160 项 pytest 通过**；`compileall` 与 `extractvoice --help` 已实际执行；本机只验证 Python 3.12，CI 定义了 3.10/3.12 矩阵但尚未远端触发。仓库**不包含**任何媒体、模型、标注或试点音频；可选 GPU 链路（`extract`/`separate`/`transcribe`/`score`）尚未做真实媒体端到端验收。

> 本仓库是 **source-available + 严格非商用**，不是 OSI 开源。公开许可只允许非商业用途，商业使用需要另行书面授权。

## 这是什么

`Anime2Real-Tool-ExtractVoice` 是一个**本地命令行工具**，用于从用户自备的媒体中提取候选语音片段，按人工参考片段排序，经过**人工逐条复核**后，只把明确标记为 `accept` 的片段导出到显式输出目录。它不绑定任何角色，也不内置任何作品数据。

```text
本地媒体
  │ extract（可选 av）
  ▼
work/audio/<name>.wav（16 kHz mono）
  │ separate（可选 Demucs）              │ transcribe（可选 faster-whisper）
  ▼                                      ▼
work/stems/<name>/vocals.wav          work/transcripts/<name>.json
  └──────────────┬───────────────────────┘
                 │ score（可选 SpeechBrain，仅排序）
                 ▼
work/candidates/candidates.jsonl + clips/
                 ▼
review（本地 HTTP；人工 accept / reject / unsure）
                 ▼
labels/labels.jsonl（原子快照 + 单写者锁）
                 ▼
export（只导出 accept）
                 ▼
exports/<run>/：wavs/ + metadata.csv + manifest.jsonl + export.json
                 ▼
validate（一致性/过期检查）
```

## 它不是什么

| 是 | 不是 |
|---|---|
| 一个本地、角色无关的语音提取、排序与人工复核工具 | 一个数据集仓库；本仓库不附带任何音频、标注、模型或试点产物 |
| 一个把候选片段排序、供人试听的流水线 | 一个自动说话人确认/声纹认证系统 |
| 一个只在本地读写文件、默认忽略全部输出的工具 | 一个媒体下载器、模型分发平台或自动发布服务 |
| 一个只有人工 `accept` 才能进入导出的复核闸门 | 一个自动把候选收入数据集、自动接受高分结果的服务 |

## 边界与安全默认值

- **不下载、不分发媒体**：输入只接受本地路径，不接受 URL。仓库不含媒体。
- **不包含、不分发模型**：仓库不含权重，也不提供模型下载命令。可选后端需要你自行准备本地权重/缓存；上游库（faster-whisper、Demucs、SpeechBrain）是否联网取决于其自身配置，离线使用前请确认缓存已就绪。不要把上游的自动下载当成工具功能。
- **不自动确认说话人**：`score` 输出的是参考片段余弦相似度/差值，只用于排序；不是概率、准确率或身份确认。
- **复核必须人工**：`review` 是前台本地 HTTP 服务；所有决策由人逐条给出。`export` 只导出 `decision=accept`。
- **不自动收入数据集**：`export` 只写显式 `--out`，不修改源媒体、不写其他仓库、不上传。
- **原子标签**：`labels.jsonl` 每次变更写入同目录临时文件、`fsync`、`os.replace`；单写者锁防止两个复核服务同时写。读取到损坏行会报错，不静默跳过。
- **时间与决策**：`reviewed_at` 必须是带时区 ISO 8601，超过当前时间 5 分钟会被拒绝；同一候选追加新决策时，`reviewed_at` 会单调推进，避免旧未来时间戳压住新决策。
- **复核 WAV 校验**：`review` 对已复核候选懒校验实际 WAV 存在与 SHA-256；修改/删除即 stale；页面显示 audio 加载失败提示。校验结果缓存，运行中修改 WAV 需重启复核会话。
- **候选指纹（stale）**：新标签写入 `candidate_fingerprint`，覆盖候选 ID、WAV 哈希、时长、转写、来源、语言、起止时间。任一字段变化，或旧标签缺少该字段，都会被视为 stale；`review` 标记、`labels stats` 计数、`export` 拒绝、`validate` 警告（`--strict` 下失败）。旧标签需要重新复核。
- **默认只绑回环**：复核服务固定 `127.0.0.1`（允许 `localhost`/`::1`），端口默认 `0`（系统分配），启动后默认打开浏览器。
- **validate 交叉核对**：`validate --export` 会核对候选、生效标签、`manifest.jsonl`、`metadata.csv`、WAV 哈希/时长、decision/stale 与 `export.json`。
- **输出路径受限**：`segment`/`score --out` 只接受 `.jsonl`，`review-html --out` 只接受 `.html`/`.htm`；拒绝写入 `media/`、`models/`、`work/audio/`、`work/candidates/clips/`；`--force` 不能绕过。
- **所有输出默认 ignored**：`work/`、`labels/`、`exports/`、`media/`、`models/` 以及常见媒体/模型扩展名都在 `.gitignore` 覆盖范围内。不要用 `git add -f` 提交。
- **Windows 与中文路径**：`--workspace`、媒体路径、参考音频路径、来源名可以使用中文和空格；生成文件名会过滤 Windows 非法字符并避开保留名。

## 安装

要求 Python 3.10+。核心安装**只使用 Python 标准库**，不安装 torch、av、whisper 等运行时依赖。

```bash
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1

# Linux / macOS
source .venv/bin/activate

python -m pip install -e .
extractvoice --help
```

可选能力分别安装，按需选择，且都在使用时延迟导入：

| extra | 安装命令 | 对应库 / 能力 | 说明 |
|---|---|---|---|
| `media` | `python -m pip install -e ".[media]"` | PyAV（`av`）+ numpy：`extract` | 不提供下载 |
| `asr` | `python -m pip install -e ".[asr]"` | faster-whisper：`transcribe` | 模型需本地路径或已缓存 |
| `separate` | `python -m pip install -e ".[separate]"` | Demucs：`separate` | 依赖链可能包含 torch；不进入 CI |
| `speaker` | `python -m pip install -e ".[speaker]"` | SpeechBrain + torch：`score` | 依赖链包含 torch；不进入 CI |

> `pyproject.toml` 中的 `all` 会安装全部可选依赖，包含 torch；本仓库 CI 不使用它。安装 extra 不等于获得模型或媒体权利。

## 快速开始（推荐 MVP 契约）

以下命令与当前 CLI 一致；首次发布前仍需按 [docs/development.md](docs/development.md) 做真实媒体/浏览器验收。示例先 `cd` 到工作区，因此相对路径都相对于工作区；也可以用 `--workspace` 或绝对路径。

```bash
# 0. 初始化工作区；创建 project.json、.gitignore 与默认目录
extractvoice init "D:/角色语音/试点 01"
cd "D:/角色语音/试点 01"

# 1. 环境检查；不创建、不下载
extractvoice doctor

# 2. 本地媒体 -> 16 kHz mono WAV（需要 media extra）
extractvoice extract \
  --input "/媒体/第01话.mkv" --name ep01

# 3. 可选：Demucs 人声分离（需要 separate extra）
extractvoice separate \
  --input work/audio/ep01.wav --model-dir models/demucs

# 4. 可选：本地转写（需要 asr extra；离线请把模型目录指向本地权重）
extractvoice transcribe \
  --input work/stems/ep01/vocals.wav --model-dir models/faster-whisper --language ja

# 5. 切候选片段（标准库；写 candidates.jsonl + clips）
extractvoice segment \
  --audio work/stems/ep01/vocals.wav \
  --transcript work/transcripts/ep01.json --name ep01

# 6. 可选：参考相似度排序（需要 speaker extra；只排序，不确认）
extractvoice score \
  --candidates work/candidates/candidates.jsonl \
  --reference "/参考/ref01.wav" --reference "/参考/ref02.wav" \
  --model-dir models/speechbrain \
  --out work/candidates/candidates.scored.jsonl

# 7. 前台本地复核；默认 127.0.0.1、port 0、自动开浏览器
extractvoice review \
  --candidates work/candidates/candidates.scored.jsonl \
  --labels labels/labels.jsonl

# 8. 离线兜底：生成单文件 HTML，下载 labels.jsonl 后显式导入
extractvoice review-html \
  --candidates work/candidates/candidates.scored.jsonl \
  --labels labels/labels.jsonl --out labels/review.html
extractvoice labels import \
  --input "<下载目录>/labels.jsonl" --labels labels/labels.jsonl

# 9. 只导出人工 accept
extractvoice export \
  --candidates work/candidates/candidates.scored.jsonl \
  --labels labels/labels.jsonl --out exports/run-01

# 10. 校验候选、标签、导出
extractvoice validate \
  --candidates work/candidates/candidates.scored.jsonl \
  --labels labels/labels.jsonl --export exports/run-01
```

没有 GPU 或不想安装可选依赖时，可以只使用 `init`、`doctor`、`segment`、`review`、`review-html`、`labels`、`export`、`validate` 等核心路径；`extract`/`separate`/`transcribe`/`score` 需要对应 extra。

## 人工复核

`review` 启动后终端会打印实际地址，例如：

```text
review: http://127.0.0.1:54321/
labels: D:\角色语音\试点 01\labels\labels.jsonl
按 Ctrl+C 停止；关闭页面不会结束服务。
```

复核页面提供：

- 候选 ID、来源、起止时间、时长、转写文本；
- 参考相似度，并标注“仅排序，不是说话人确认”；
- `accept` / `reject` / `unsure` 三个决策与备注；
- 已复核/未复核计数；
- 保存结果与错误状态；
- stale 标记：候选指纹（含转写、来源、语言、时间、哈希、时长等）与标签不一致，或旧标签缺少 `candidate_fingerprint` 时，旧 `accept` 不得导出。

只有 `accept` 会被 `export` 导出；`unsure` 不会自动升级，`reject` 不会进入输出。

离线 HTML 由 `review-html` 生成，页面不启动服务器、不加载外部资源；决策保存在浏览器内存，通过“下载 labels.jsonl”导出，再用 `labels import` 显式合并。详细规则见 [`docs/review.md`](docs/review.md)。

## 工作区布局

`init` 创建以下目录，全部属于本地产物，默认 ignored：

```text
<root>/
├── project.json              # schema/name/language/created_at/tool_version/layout_version
├── .gitignore                # 工作区级忽略规则
├── media/                    # 用户自备源媒体
├── models/                   # 用户自备本地权重
├── logs/
├── work/
│   ├── audio/<name>.wav      # 16 kHz mono
│   ├── audio/<name>.json
│   ├── stems/<name>/vocals.wav
│   ├── transcripts/<name>.json
│   └── candidates/
│       ├── candidates.jsonl
│       ├── candidates.scored.jsonl
│       └── clips/<candidate_id>.wav
├── labels/
│   ├── labels.jsonl
│   └── review.html           # 可选离线页
└── exports/
    └── <run>/
        ├── wavs/<candidate_id>.wav
        ├── metadata.csv
        ├── manifest.jsonl
        └── export.json
```

字段与格式见 [`docs/outputs.md`](docs/outputs.md)。

## CLI 能力

| 命令 | 额外依赖 | 作用 |
|---|---|---|
| `extractvoice init` | 无 | 创建工作区、`project.json`、工作区 `.gitignore` 与默认目录 |
| `extractvoice doctor` | 无 | Python/平台/工作区可写性/ffmpeg/可选依赖状态；只探测 |
| `extractvoice extract` | `media` | 本地媒体 → 16 kHz 单声道 WAV + sidecar |
| `extractvoice separate` | `separate` | 人声分离；模型来自本地目录 |
| `extractvoice transcribe` | `asr` | 本地 ASR，输出带时间戳 JSON |
| `extractvoice segment` | 无 | 按转写时间戳切候选，写 `candidates.jsonl` + clips |
| `extractvoice score` | `speaker` | 参考相似度排序；只写 `ranking_only` 分数，不判定 |
| `extractvoice review` | 无 | 前台本地 HTTP 复核；原子写 `labels.jsonl` |
| `extractvoice review-html` | 无 | 生成离线单文件复核页 |
| `extractvoice labels import` | 无 | 校验并合并离线 `labels.jsonl` |
| `extractvoice labels stats` | 无 | 复核进度/过期/未知统计 |
| `extractvoice export` | 无 | 只导出 `accept`，写 `wavs/`、`metadata.csv`、`manifest.jsonl` |
| `extractvoice validate` | 无 | 校验工作区、候选、标签、导出的一致性 |

完整参数、退出码与格式见 [`docs/cli.md`](docs/cli.md)。

## 验证状态

本节区分“已验证”“未验证”。不要用试点结果代替本仓库验收。

| 项目 | 状态 |
|---|---|
| 契约核心模块 + CLI | 160 项 pytest 通过；`compileall` 与 `extractvoice --help` 已实际执行（Windows 11 / Python 3.12） |
| 核心 CLI 冒烟 | 中文/空格根 + 合成 WAV：`init → segment → review-html → labels stats → export → validate` 均返回 0；新标签 `candidate_fingerprint` 为 64 位；改 transcript 后 stats stale=1、export 返回 4 |
| 可选 GPU 链路（`extract`/`separate`/`transcribe`/`score`） | 未做真实媒体端到端验收；CI 不安装、不运行 |
| Windows 与中文路径 | 测试与冒烟覆盖中文/空格根、中文候选 ID；未做浏览器端到端 |
| CI | 手动 `workflow_dispatch`；矩阵 Python 3.10/3.12；核心安装、`compileall`、`pytest`、`extractvoice --help`；不安装 torch；**尚未远端触发** |

仍未验证/需注意：

- `av`/`faster-whisper`/`Demucs`/`SpeechBrain` 的真实媒体/GPU 端到端；CI 不安装这些依赖。
- Python 3.10 未本机实跑；本机只验证 3.12，CI 矩阵未远端触发。
- 真实浏览器手工播放/Range；大候选集（>10,000 条）性能/内存。
- `separate --device auto` 仍解析为 CPU + warning；Demucs 模型目录只做启发式校验。
- HTTP handler 1s timeout；空闲 keep-alive 不阻塞退出；活跃长请求仍可能延迟关闭。
- `LabelsLock` 的陈旧锁接管存在 TOCTOU 窗口，尚未修复。
- 复核前端对同一候选快速连续操作时，响应乱序可能让旧响应覆盖新 UI 状态；服务端仍按单调时间完整落盘。
- `review-html` 在 Windows 绝对短路径（8.3）与长 Unicode 工作区路径混用时，相对 audio 路径可能错误；建议先 `cd` 到工作区用相对路径。
- 上游模型（faster-whisper/Demucs/SpeechBrain）的离线行为需自行验证。

首次发布前，应实际运行：

```bash
python -m compileall -q src
python -m pytest -q
extractvoice --help
```

并在有代表性的 Windows 中文路径工作区手动跑通 `init → segment → review → export → validate`。只有在记录中写明命令、环境和结果后，才能把对应行改为“已验证”。

## 许可与权利

| 内容 | 许可 | 文件 |
|---|---|---|
| 本仓库代码 | PolyForm Noncommercial 1.0.0 | [`LICENSE`](LICENSE) |
| 本仓库文档 | CC BY-NC-SA 4.0 | [`LICENSE-DOCS`](LICENSE-DOCS) |
| 用户自备媒体、模型、第三方依赖 | 各自条款；本仓库不授权 | [`ASSETS.md`](ASSETS.md) / [`NOTICE`](NOTICE) |
| 角色 IP、声优声音/姓名/肖像 | 不随本仓库授权 | [`ASSETS.md`](ASSETS.md) |

- 禁止商业使用、冒充声优或权利方、宣称获得授权。
- 导出片段不附带任何再分发权利；是否发布、如何发布由使用者自行核对来源作品与模型条款。
- 若权利方提出要求，相关文档与示例将下架。
- 商业授权：Anime2Real <anime2real@163.com>；见 [`COMMERCIAL.md`](COMMERCIAL.md)。

## 相关项目

| 仓库 | 关系 |
|---|---|
| [Chobits-Sumomo-Voice](https://github.com/Anime2Real/Chobits-Sumomo-Voice) | 使用同类人工复核思路构建的非商用语音数据集；本工具不包含其音频 |
| [Chobits-Sumomo-TTS](https://github.com/Anime2Real/Chobits-Sumomo-TTS) | 下游 TTS；本工具不训练模型 |
| [Chobits-Sumomo-AiBJD](https://github.com/Anime2Real/Chobits-Sumomo-AiBJD) | 整机项目；本工具是其数据准备环节的通用化尝试 |
| [Chobits-Chii-Voice](https://github.com/Anime2Real/Chobits-Chii-Voice) | 同组织的语音数据与复核流程参考 |

## 变更记录

| 日期 | 版本 | 内容 |
|---|---|---|
| 2026-11-29 | v0.1 | 建立仓库治理、许可、CLI 契约、复核与输出文档、手动 CI；不含媒体/模型/数据 |
