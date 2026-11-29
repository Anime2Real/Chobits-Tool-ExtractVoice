# 架构与数据流

- 版本：v0.1
- 日期：2026-11-29
- 状态：契约核心模块与 CLI 已实现；160 项 pytest 通过（本机 Python 3.12）；可选 GPU 链路未做真实媒体验收

## 1. 目标

构建一个**本地、角色无关、文件驱动**的语音提取工具：

1. 从用户自备的媒体提取候选语音片段；
2. 可选地做人声分离、ASR、参考相似度排序；
3. 通过前台本地 HTTP 服务进行**人工**逐条复核；
4. 只把人工 `accept` 的片段导出为 `exports/<run>/`；
5. 全程不下载媒体/模型、不自动确认说话人、不自动收入数据集。

## 2. 非目标

- 不做说话人验证、声纹认证或身份确认。
- 不做自动质量分级、自动接受、自动发布。
- 不做媒体下载、模型托管、云上传。
- 不绑定某个角色、作品、声优；不内置参考音频。
- 不提供多用户协作、远端数据库或后台守护进程。

## 3. 进程与依赖边界

**契约**：

- 单个 CLI 进程，无数据库、无消息队列、无后台服务。
- 核心包在模块导入时只依赖 Python 标准库；`torch`、`av`、`faster_whisper`、`demucs`、`speechbrain` 不在核心导入链上。
- 可选依赖在命令执行到实际后端调用时才导入；缺少时返回 `3` 并提示安装。
- `doctor` 只用 `importlib.util.find_spec` 探测，不导入、不加载模型、不联网、不创建目录。
- 核心依赖为空；`pyproject.toml` 的 `dependencies = []`。

当前契约模块：

```text
extractvoice/workspace.py    # init、project.json、doctor
extractvoice/candidate.py    # 候选 JSONL schema、segment、ID/路径
extractvoice/labelstore.py   # 标签 schema、原子快照、锁、import/stats
extractvoice/review_ui.py    # 前台 HTTP、离线 HTML
extractvoice/dataset.py      # accept-only 导出
extractvoice/check.py        # validate
extractvoice/paths.py        # Workspace、portable_name、path 越界
extractvoice/jsonio.py       # JSON/哈希/原子写
extractvoice/wavio.py        # 标准库 WAV 读写/切片/指标
extractvoice/errors.py       # 退出码 1/2/3/4/5
```

可选/待接线：

```text
extractvoice/media.py        # extract；函数内 import av/numpy
extractvoice/separation.py   # separate；子进程 Demucs
extractvoice/asr.py          # transcribe；函数内 import faster_whisper
extractvoice/speaker.py      # score；函数内 import speechbrain/torch
extractvoice/cli.py          # argparse；契约命令编排
```


## 4. 流水线

```text
[1] extract     媒体文件 ──av──▶ work/audio/<name>.wav（16k mono）+ .json
[2] separate    （可选）WAV ──demucs──▶ work/stems/<name>/vocals.wav + .json
[3] transcribe  （可选）WAV ──faster-whisper──▶ work/transcripts/<name>.json
[4] segment     WAV + 转写 ──标准库──▶ work/candidates/clips/*.wav + candidates.jsonl
[5] score       （可选）──speechbrain──▶ candidates.scored.jsonl（ranking_only）
[6] review      candidates JSONL + 人工 ──▶ labels/labels.jsonl（原子快照 + 锁）
[7] export      只读 accept ──▶ exports/<run>/（wavs + metadata + manifest + export.json）
[8] validate    候选/标签/导出一致性 ──▶ JSON 报告
```

### 4.1 阶段契约

| 阶段 | 输入 | 输出 | 依赖 | 是否可跳过 | 失败行为 |
|---|---|---|---|---|---|
| `init` | 路径 | `project.json`、目录、`.gitignore` | 无 | 否 | 已初始化且无 `--force` → 4 |
| `doctor` | 工作区 | JSON 状态 | 无 | 否 | 只读；可选依赖缺失只警告 |
| `extract` | 本地媒体 | 16k mono WAV + sidecar | `media` | 可直接使用已有 WAV | 非零退出；清理半成品 |
| `separate` | 工作区内 WAV | vocals + sidecar | `separate` + 本地 `.th`/`.yaml` 权重 | 是 | 外部输入/缺权重 → 3/4；调用 Demucs 前校验 |
| `transcribe` | WAV | 转写 JSON | `asr` + 本地模型 | 是；也可人工提供 | 非 PCM16/无模型 → 3/4；auto 对加载+推理失败尝试 CPU |
| `segment` | WAV + 转写 | 候选 WAV + `.jsonl` | 无 | 否 | 时间戳/哈希/路径错误 → 4；out 仅 `.jsonl` |
| `score` | 候选 + 参考 | 新候选 `.jsonl` | `speaker` | 是 | 缺参考/模型 → 3/4；推理错误可读包装；out 仅 `.jsonl` |
| `review` | 候选 + 标签 | `labels.jsonl`、HTTP 页面 | 无 | 否（人工闸门） | 标签损坏 → 4；锁冲突 → 5 |
| `review-html` | 候选 + 标签 | 单文件 `.html`/`.htm` | 无 | 是 | 扩展名/受保护目录/越界 → 4 |
| `labels import` | 离线 JSONL | 合并后的标签 | 无 | 是 | 非法行 → 4 |
| `export` | 候选 + 标签 | `exports/<run>/` | 无 | 否 | 无 accept/stale/文本非法 → 4 |
| `validate` | 工作区 | JSON 报告 | 无 | 否 | 有错误 → 4 |

### 4.2 覆盖与幂等

- `init` 默认拒绝已初始化；`--force` 补齐目录/重写元数据，不删除用户文件。
- `extract`/`separate`/`transcribe`/`segment` 默认拒绝覆盖已有输出；`--force` 才覆盖本阶段产物。
- `score` 默认写新文件，不原地修改输入。
- `review` 每次决策原子重写完整 `labels.jsonl`；最新 `reviewed_at` 生效。
- `export` 默认要求输出目录为空；`--force` 只覆盖已知文件，未知文件拒绝。
- `validate` 只报告，不修复。

## 5. 数据模型

### 5.1 工作区

- `project.json`：`schema_version`、`name`、`language`、`created_at`、`tool_version`、`layout_version`。
- 默认目录：`media/`、`models/`、`logs/`、`work/{audio,stems,transcripts,candidates/clips}`、`labels/`、`exports/`。
- 中文/空格路径支持；生成名 `portable_name` 过滤 Windows 非法字符。

### 5.2 候选（candidate）

- `candidates.jsonl` 每行一个候选；schema `1`。
- 关键字段：`candidate_id`、`audio_path`（相对）、`source`、`start_ms`、`end_ms`、`duration_ms`、`transcript`、`language`、`clip_sha256`、`source_sha256`、`similarity`、`reference_id`、`score_kind`、`created_at`、`tool_version`。
- `candidate_id = <source>-<start_ms:08d>-<end_ms:08d>`，最终 ≤120；长 source 保留原文，ID 用稳定短哈希；冲突加后缀。
- 长片段按词切分时，过短头部/尾部计入 `dropped.too_short` 并 warning。
- 候选不是标签；`similarity` 仅排序。

### 5.3 标签（label）

- `labels.jsonl` schema `1`；decision `accept`/`reject`/`unsure`。
- 关键字段：`candidate_id`、`decision`、`reviewed_at`、`reviewer`、`note`、`clip_sha256`、`candidate_duration_ms`、`similarity_at_review`、`candidate_fingerprint`、`tool_version`。
- `reviewed_at` 必须是带时区 ISO 8601，超过当前时间 5 分钟拒绝；同一候选追加新决策时单调推进。
- `candidate_fingerprint` 是候选 canonical 字段（candidate_id、clip_sha256、duration_ms、transcript、source、language、start_ms、end_ms）的 SHA-256；缺指纹/指纹变化即为 stale。旧标签仍可读，但缺指纹即 stale。
- `review`/`labels stats` 标记 stale，`export` 拒绝 stale，`validate` 警告（`--strict` 失败）。
- 同一候选最新 `reviewed_at` 生效；时间相同文件中靠后记录生效。
- 旧记录保留；不做物理去重。
- `labels import` 合并离线 JSONL；`labels stats` 统计 accept/reject/unsure/stale/unknown。

### 5.4 导出（export）

- `exports/<run>/wavs/<candidate_id>.wav`；只含 accept 且非 stale。
- `metadata.csv`：表头 `file|text|language|duration_ms|source`；5 字段。
- `manifest.jsonl`：候选 + 标签摘要 + 输出哈希。
- `export.json`：schema、时间、候选/标签 SHA-256、计数、选项。
- 不写数据集仓库、不生成 train/val/test、不上传。
- `validate --export` 交叉核对候选、生效标签、manifest、metadata、WAV 哈希/时长、decision/stale 与 export.json。

## 6. 不变量

1. **角色无关**：核心代码、默认值不硬编码角色名/作品名/声优名；`source` 是用户输入。
2. **无自动确认**：相似度只排序；不存在“超过阈值即 accept”的代码路径。
3. **无自动收入数据集**：`export` 只写显式 `--out`；不写其他仓库、不生成 splits、不上传。
4. **人工闸门**：没有 `decision=accept` 的候选不会进入导出；`unsure` 不等于接受。
5. **原子标签**：临时文件 + `fsync` + `os.replace`；跨进程单写者锁；同进程 `RLock`；`labels import` 使用同一锁；损坏行报错。
6. **指纹过期**：标签必须匹配候选 `candidate_fingerprint`；缺指纹或任一 canonical 字段变化 → stale，不得导出。
7. **默认回环**：复核服务只绑 `127.0.0.1`/`localhost`/`::1`；端口默认 `0`；Host 头校验；HTTP handler 1s timeout，空闲 keep-alive 不阻塞退出。
8. **输出路径受限**：`segment`/`score --out` 仅 `.jsonl`；`review-html --out` 仅 `.html`/`.htm`；拒绝 `media/`、`models/`、`work/audio/`、`work/candidates/clips/`；`--force` 不能绕过。
9. **输出 ignored**：`media/`、`models/`、`work/`、`labels/`、`exports/`、媒体/模型扩展名默认被 `.gitignore` 覆盖。
10. **失败可见**：缺依赖、缺文件、指纹/哈希/时长不一致、写入失败都返回非零并说明原因。
11. **可复现**：候选 ID 由来源 + 时间戳派生；重跑同输入得到同 ID。
12. **不重写历史**：标签只追加语义；导出只读生效记录。

## 7. 安全与隐私

- 复核服务单用户、本地、前台；不做鉴权，因为只绑回环；Host 头校验降低 DNS rebinding。
- `/media/<id>` 只按候选 ID 查表；拒绝 `/`、`\` 与清单外文件；`..` 路径段由 candidate_id 校验拒绝，`a..b` 合法。
- 页面不加载外部资源；JSON 嵌入转义 `<`/`>`/`&`；reviewer 做 HTML/JSON 转义；HTML 响应带 CSP 与 `nosniff`；日志关闭，不记录请求体。已复核候选懒校验实际 WAV 存在/SHA；修改/删除即 stale，页面显示 audio 错误，缓存需重启会话。
- 不设置 CORS；不做用户鉴权（只依赖回环 + Host）。`review-html` 缺 WAV 不阻断整页，缺失音频在浏览器中播放失败。
- 工作区可能包含受版权保护的音频/转写；默认 ignored，不随仓库分发。
- 上游模型可能联网拉取权重；严格离线需自备缓存并断网验证。

## 8. 退出码

| 退出码 | 含义 |
|---|---|
| `0` | 成功 |
| `1` | 运行时 I/O/后端错误 |
| `2` | 用法/输入错误 |
| `3` | 缺可选依赖/本地权重 |
| `4` | 数据校验失败 |
| `5` | 服务冲突/中断 |

`errors.py` 定义对应异常类；当前 CLI 使用 `exc.exit_code` 返回上表。

## 9. 可测试性设计

- 核心路径（`workspace`、`candidate`、`labelstore`、`review_ui`、`dataset`、`check`）为可注入路径/时钟的纯函数或类，测试不依赖 GPU/网络/真实媒体。
- WAV 用标准库 `wave` 在 `tmp_path` 生成；测试包含中文/空格根与中文候选 ID。
- 可选后端通过 fake 后端验证参数/回退/缺依赖，不需要 torch。
- HTTP 测试 `port=0`、`--no-browser`，覆盖分页、POST、并发串行化、指纹/音频 stale、Range、Host 403、CSP、路径穿越 404、1s timeout/空闲 keep-alive。
- 当前测试覆盖契约模块与 CLI（160 项，本机 Python 3.12）；仍需补真实媒体/浏览器验收。

## 10. 残余限制与未验证

- `LabelsLock` 陈旧锁接管存在 TOCTOU 窗口，尚未修复。
- 前端同一候选快速乱序响应未修复；服务端全落盘/单调，但 UI 可能旧响应覆盖。

- `av`/`faster-whisper`/`Demucs`/`SpeechBrain` 的真实媒体/GPU 端到端未验收；CI 不安装。
- 本机只验证 Python 3.12；CI 定义了 3.10/3.12 矩阵，但尚未远端触发。
- 真实浏览器手工播放/Range 未验收；大候选集（>10,000 条）性能/内存未测。
- `separate --device auto` 仍解析为 CPU + warning；Demucs 模型目录只做启发式校验，不保证与模型结构匹配。
- HTTP handler 1s timeout；空闲 keep-alive 不阻塞退出，活跃长请求仍可能延迟关闭。
- `review-html` 在 Windows 绝对短路径（8.3）与长 Unicode 工作区路径混用时，`os.path.relpath` 可能生成错误 audio 路径；建议 `cd` 到工作区用相对路径。
- `check.validate_workspace` 只记录 `strict` 标志；CLI 层在 `--strict` 且存在 warnings 时返回 `4`。
