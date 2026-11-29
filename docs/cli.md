# CLI 契约

- 版本：v0.1
- 日期：2026-11-29
- 状态：与当前契约 CLI 对齐；160 项 pytest 通过（本机 Python 3.12）；可选 GPU 链路未做真实媒体验收
- 相关：[README](../README.md) · [架构](architecture.md) · [复核](review.md) · [输出格式](outputs.md)

本文按当前 `extractvoice --help` 描述目标 CLI。核心契约模块与 CLI 已接线；首次发布前仍需按实际媒体/浏览器逐项验收，未验收项见文末。

## 1. 全局约定

```text
extractvoice [--workspace PATH] [--version] <command> [options]
```

| 约定 | 规则 |
|---|---|
| Python | 3.10+ |
| 工作区 | `--workspace` 默认 `.`；可放在子命令前或后，建议放在前面 |
| 输入 | 只接受本地文件路径；拒绝 `http://`、`https://` 等 URL |
| 路径 | `--workspace`、媒体、参考音频、来源名可含中文/空格；生成名过滤 Windows 非法字符 |
| 相对路径 | 输入/`--candidates`/`--out` 等按**当前目录**解析，不自动相对 `--workspace`；建议先 `cd` 到工作区或传绝对路径 |
| 输出 | 人类可读摘要/JSON 写 stdout；错误与进度写 stderr |
| 覆盖 | 默认拒绝覆盖已有输出；`--force` 只覆盖该命令自己的产物，不允许覆盖输入媒体/转写/候选/参考、`project.json`、`labels.jsonl`；清理限制在输出目录内 |
| 输出扩展名/目录 | `segment`/`score --out` 仅 `.jsonl`；`review-html --out` 仅 `.html`/`.htm`；拒绝写入 `media/`、`models/`、`work/audio/`、`work/candidates/clips/`；`--force` 不能绕过 |
| 网络 | 工具自身不提供媒体下载；可选后端是否联网取决于上游库与本地缓存 |
| 颜色 | 不使用颜色；输出为纯文本/JSON |

### 1.1 退出码

`errors.py` 定义的契约：

| 退出码 | 含义 | 典型场景 |
|---|---|---|
| `0` | 成功 | 命令完成；`validate` 无错误 |
| `1` | 运行时 I/O/后端错误 | 解码失败、磁盘写入失败、子进程失败 |
| `2` | 用法/输入错误 | 未知参数、非法选项、URL 输入 |
| `3` | 缺少可选依赖或本地权重 | 未安装 extra；模型目录不存在 |
| `4` | 数据校验失败 | 非法时间戳、候选/标签/导出不一致、stale、无 `accept` |
| `5` | 服务冲突或中断 | 标签锁被占用、端口占用、Ctrl+C |

> 当前 CLI 已使用 `exc.exit_code` 返回上表；脚本可以依赖这些退出码。

### 1.2 可选依赖与延迟导入

| extra | 库 | 使用命令 | 说明 |
|---|---|---|---|
| `media` | PyAV + numpy | `extract` | 缺依赖时提示 `extractvoice[media]` |
| `asr` | faster-whisper | `transcribe` | 需要模型；可用本地目录 |
| `separate` | Demucs | `separate` | 依赖链可能含 torch |
| `speaker` | SpeechBrain + torch | `score` | 依赖链含 torch |

核心命令（`init`、`doctor`、`segment`、`review`、`review-html`、`labels`、`export`、`validate`）不导入这些库。`doctor` 只用 `importlib.util.find_spec` 探测，不导入、不下载、不创建目录。

### 1.3 编码

CLI 启动时会把 stdout/stderr 重配为 UTF-8；一般无需额外设置。仍建议在 Windows PowerShell 中设置 `$env:PYTHONUTF8 = "1"` 以统一 Python 行为：

```powershell
$env:PYTHONUTF8 = "1"
extractvoice --help
```

## 2. 命令总览

| 命令 | 额外依赖 | 作用 |
|---|---|---|
| `init` | 无 | 创建工作区 |
| `doctor` | 无 | 环境探测 |
| `extract` | `media` | 媒体 → 16 kHz WAV |
| `separate` | `separate` | 人声分离 |
| `transcribe` | `asr` | 本地 ASR |
| `segment` | 无 | 切候选，写 `candidates.jsonl` |
| `score` | `speaker` | 参考相似度排序 |
| `review` | 无 | 前台本地 HTTP 复核 |
| `review-html` | 无 | 离线单文件复核页 |
| `labels import` | 无 | 合并离线标签 |
| `labels stats` | 无 | 复核统计 |
| `export` | 无 | 只导出 `accept` |
| `validate` | 无 | 一致性检查 |

## 3. `init`

```bash
extractvoice init PATH [--name NAME] [--language ja] [--force] [--json]
```

创建：

```text
PATH/
├── project.json
├── .gitignore
├── media/
├── models/
├── logs/
├── work/{audio,stems,transcripts,candidates/clips}
├── labels/
└── exports/
```

`project.json`：

```json
{
  "schema_version": 1,
  "name": "试点 01",
  "language": "ja",
  "created_at": "2026-11-29T00:00:00+00:00",
  "tool_version": "0.1.0",
  "layout_version": 1
}
```

行为：

- 不创建示例媒体、模型、音频或标签。
- 不覆盖已有 `project.json`；`--force` 补齐缺失目录并重写 `project.json`/`.gitignore`，**不删除**用户文件。
- `.gitignore` 覆盖 `media/`、`models/`、`work/`、`labels/`、`exports/`、`logs/`、媒体/模型扩展名、`labels*.jsonl`、`candidates*.jsonl`、`review.html` 等。
- 路径可含中文/空格；`name` 由 `portable_name` 过滤 Windows 非法字符并避开保留名。
- 失败（不可写/已初始化且无 `--force`）返回 `4`/`1`。

## 4. `doctor`

```bash
extractvoice --workspace PATH doctor [--json]
```

输出字段：

```json
{
  "python": "3.12.10",
  "platform": "Windows-11",
  "workspace": "D:/角色语音/试点 01",
  "writable": true,
  "ffmpeg": null,
  "ffprobe": null,
  "extras": {"media": false, "asr": false, "separate": false, "speaker": false},
  "warnings": ["optional extra 'media' is not installed", "ffmpeg not found on PATH (optional; only a hint)"],
  "python_supported": true
}
```

行为：

- 不创建目录、不安装、不下载、不加载模型。
- `workspace` 是解析后的绝对路径；`writable` 检查最近存在的父目录。
- 可选依赖缺失只警告；Python 过旧或工作区不可写时返回 `1`（`python_supported=false`/`writable=false`）。

## 5. `extract`

```bash
extractvoice --workspace PATH extract --input MEDIA [--input MEDIA ...] \
  [--name NAME] [--force] [--json]
```

- 需要 `media` extra；缺少返回 `3`。
- 输入只接受本地文件；URL 返回 `2`，目录/不存在文件返回 `4`。
- 输出：

```text
work/audio/<name>.wav     # PCM16，16 kHz，mono
work/audio/<name>.json    # 来源名、时长、采样率、声道、WAV SHA-256、工具版本
```

- `--name` 仅单输入可用；多输入时用各自 stem；重名需显式 `--name` 或报错。
- `--sample-rate`/`--channels` 控制输出 WAV；默认 16 kHz mono，`--channels` 只支持 1/2。
- `--force` 只覆盖本阶段输出；不会覆盖输入媒体、`project.json` 或 `labels.jsonl`（路径受保护）。
- 不切分、不转写、不判定角色；不联网。

## 6. `separate`

```bash
extractvoice --workspace PATH separate --input WAV \
  [--name NAME] --model-dir DIR [--device auto|cpu|cuda|mps] [--force]
```

输出：

```text
work/stems/<name>/vocals.wav
work/stems/<name>/no_vocals.wav   # 模型提供时
work/stems/<name>/separate.json
```

- 需要 `separate` extra；缺少返回 `3`。
- `--model-dir` 必须是工作区内的本地 Demucs 目录，仅接受 `.th`/`.yaml` 权重文件；缺失/不完整返回 `3`，提示“本工具不下载模型”。检查是启发式，不保证与模型结构匹配。
- 输入 WAV 必须位于工作区内，并在调用 Demucs 前校验；外部输入返回 `4`。
- 实现必须避免上游自动下载；若上游仍尝试联网，视为配置错误并失败。
- 分离结果是候选素材，不写标签、不判定说话人。
- `--device` 默认 `cpu`；`auto` 当前解析为 `cpu` 并输出 warning（未做 GPU 自动选择验证）；CI 不覆盖。

## 7. `transcribe`

```bash
extractvoice --workspace PATH transcribe --input WAV --model-dir DIR \
  [--name NAME] [--language ja|auto] [--device auto|cpu|cuda] \
  [--beam-size 5] [--vad-filter] [--force] [--json]
```

输出：

```text
work/transcripts/<name>.json
```

JSON 顶层：

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema_version` | int | `1` |
| `source_sha256` | string | 输入 WAV SHA-256 |
| `duration_ms` | int | 输入时长 |
| `language` | string | 检测/指定语言 |
| `language_probability` | number/null | 后端提供时记录 |
| `model` | string | 本地模型标识 |
| `device` | string | `cpu`/`cuda`/`mps` |
| `segments` | array | `{start_ms,end_ms,text,words?}` |
| `created_at` / `tool_version` | string | 版本信息 |

- 需要 `asr` extra；缺少返回 `3`。
- `--model-dir` 必须是本地模型目录；实现使用 `local_files_only=True` 等机制避免下载。
- 加载/推理异常会包装成可读错误（无 traceback）；`--device auto` 对加载**和推理**失败都会尝试 CPU fallback。
- `--force` 只覆盖转写输出；不会覆盖输入 WAV、`project.json` 或 `labels.jsonl`。
- 无语音返回 `0` 并写空 `segments`；不伪造文本。
- 不自动筛选说话人、不写标签、不导出数据集。
- `segment` 需要 `duration_ms` 与 `segments[].start_ms/end_ms/text`；词级信息用于长片段切分。

## 8. `segment`

```bash
extractvoice --workspace PATH segment --audio WAV --transcript JSON \
  [--name NAME] [--out JSONL] [--clips-dir DIR] \
  [--min-ms 800] [--max-ms 10000] [--pad-ms 150] [--force] [--json]
```

默认：

- `--out`：`work/candidates/candidates.jsonl`（必须是 `.jsonl`；拒绝 `media/`、`models/`、`work/audio/`、`work/candidates/clips/`；`--force` 不能绕过）
- `--clips-dir`：`work/candidates/clips`
- `--name`：音频 stem（`portable_name` 保留中文、过滤 Windows 非法字符）

行为：

- 纯标准库；输入必须是 PCM16 WAV。
- 校验转写时间戳：负数、`end <= start`、超出音频时长、`duration_ms` 与音频差 >50 ms → 返回 `4`。
- 加 padding 后裁剪到 `[0, duration]`；相邻候选不得重叠，必要时收缩到中点并记录 warning。
- padding 后超过 `max-ms` 时，优先收缩 padding；原片段本身超过 `max-ms` 则丢弃并计数，不会静默生成超长片段。
- 时长 `< min-ms` 丢弃并计数；`> max-ms` 优先按词边界切分，无法安全切分则丢弃并报告，不静默截断。
- 候选 ID：`<source>-<start_ms:08d>-<end_ms:08d>`；最终长度 ≤120；长 source 保留原文并用稳定短哈希截断；中文/空格保留，Windows 非法字符替换为 `_`；冲突加 `-2`、`-3`。
- 长片段按词切分时，过短的头部/尾部片段计入 `dropped.too_short` 并产生 warning。
- `candidate_id` 不能是绝对路径/盘符/UNC 或含 `..` 路径段；`a..b` 合法；大小写/NFC 仅不同的 ID 视为冲突。
- 写候选 WAV 与 `candidates.jsonl`；先写临时文件，再以备份 + `os.replace` 提交；失败时恢复旧 clip、清理临时文件。
- `--force` 不允许覆盖输入 WAV、转写、`project.json`、`labels.jsonl`；大小写/NFC 仅不同的候选 ID 视为冲突。
- 不清空已有候选目录；`--force` 才覆盖同名文件/清单。
- 输出 `similarity=null`、`reference_id=null`、`score_kind=null`。

## 9. `score`

```bash
extractvoice --workspace PATH score --candidates JSONL \
  --reference PATH [--reference PATH ...] --model-dir DIR \
  [--out JSONL] [--device auto|cpu|cuda] [--force] [--json]
```

默认 `--out`：`work/candidates/candidates.scored.jsonl`。

- 需要 `speaker` extra；缺少返回 `3`。
- 参考音频必须存在、可读、至少 0.5 s；不足返回 `4`。
- 计算候选与每条参考的余弦相似度；`similarity` 取最高分，`reference_id` 记录最接近参考；`score_kind` 固定 `"ranking_only"`。
- 不设阈值、不写 decision、不删除低分候选；所有候选保留。
- 输入候选清单不被原地修改；输出原子写入。
- `--model-dir` 必须是本地权重；不下载；加载/推理异常包装成可读错误（无 traceback）。
- `--out` 必须是 `.jsonl`，且不能写入 `media/`、`models/`、`work/audio/`、`work/candidates/clips/`；`--force` 不能绕过。
- 没有参考返回 `4`；空候选清单会写出空 scored 文件（`validate` 可报告）。

## 10. `review`

```bash
extractvoice --workspace PATH review --candidates JSONL \
  [--labels labels/labels.jsonl] [--port 0] [--no-browser] \
  [--reviewer local]
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--candidates` | 必填 | 候选 JSONL |
| `--labels` | `labels/labels.jsonl` | 标签文件；不存在则创建 |
| `--port` | `0` | 系统分配；被占用返回 `5` |
| `--no-browser` | 否 | 不自动打开浏览器；仍打印 URL |
| `--reviewer` | `local` | 写入标签的本地标识；不要求真实姓名 |

`--json` 是全局参数；启动成功时 stdout 输出一行 `{"url","labels","candidates"}`，随后继续前台服务。

行为：

- 固定 `127.0.0.1`（允许 `localhost`/`::1`）；**不提供**对外监听选项。
- 前台运行；打印 URL 与标签路径；默认打开浏览器；`Ctrl+C` 退出。
- 启动时加载/校验候选与标签；标签损坏返回 `4`，不覆盖。旧标签缺 `candidate_fingerprint` 会显示 stale，不能直接导出。
- 对已复核候选懒校验实际 WAV 存在性与 SHA-256；修改/删除 WAV 即 stale；页面含音频加载失败提示；校验结果缓存，运行中修改需重启会话才能看到。
- 同一标签文件用 `.lock` 独占；已被活进程占用返回 `5`；陈旧锁会清理。`labels import` 非 dry-run 也获取同一锁。
- 每次决策：`make_label`（写入 `candidate_fingerprint`）→ `append_label`（临时文件 + `os.replace`）→ 返回成功后页面才显示“已保存”。`reviewed_at` 超过 now+5 分钟拒绝；同候选追加时时间单调推进。
- 同进程并发 POST 由 `ReviewSession` 的 `RLock` 串行化；跨进程仍只允许一个写者（退出码 `5`）。
- 页面 HTML 带 CSP；reviewer/候选文本做 HTML/JSON 转义。HTTP handler `timeout=1.0`，空闲 keep-alive 不阻塞退出；活跃长请求仍可能延迟关闭。
- 前端对同一候选快速连续操作时，响应乱序可能让旧响应覆盖新 UI；服务端仍完整落盘并按单调时间生效（残余 UI 风险）。
- 不自动接受、不自动跳过、不删除 `reject`。
- 页面/API 见 [review.md](review.md)。

## 11. `review-html`

```bash
extractvoice --workspace PATH review-html --candidates JSONL \
  [--labels labels/labels.jsonl] --out labels/review.html [--reviewer local] [--force]
```

- 纯标准库；生成单文件 HTML，内联 CSS/JS，无 CDN/远程字体/外链。`--out` 仅 `.html`/`.htm`，拒绝 `media/`、`models/`、`work/audio/`、`work/candidates/clips/`；`--force` 不能绕过。
- 音频通过相对路径引用候选 WAV；HTML 必须在工作区内，跨盘符返回 `4`。
- 决策保存在浏览器内存；提供“下载 labels.jsonl”，不自动写磁盘、不联网。页面含 audio 加载失败提示；缺失/修改 WAV 的已复核项标为 stale。
- 下载后必须 `labels import`；文档不得暗示“下载即保存”。
- 缺失候选 WAV 不会导致整页失败；页面仍生成，缺失音频在浏览器中播放失败。
- reviewer/候选文本做 HTML/JSON 转义；备注 `maxlength=2000`，服务端同样限制。
- `--force` 覆盖已有 HTML；不复制/嵌入音频。

## 12. `labels`

### 12.1 `labels import`

```bash
extractvoice --workspace PATH labels import --input FILE \
  [--labels labels/labels.jsonl] [--candidates JSONL] \
  [--reviewer local] [--dry-run] [--json]
```

- 校验输入 JSONL schema、decision、带时区的 `reviewed_at`、哈希、时长、`candidate_fingerprint`（若存在）。
- 可选 `--candidates`：未知候选 ID → 返回 `4`；不提供时允许导入，`labels stats`/`validate` 警告。
- 合并：现有 + 导入，最新 `reviewed_at` 生效；时间相同文件中靠后记录生效。旧标签缺少 `candidate_fingerprint` 可导入，但随后为 stale。
- `reviewed_at` 超过当前时间 5 分钟拒绝；同一候选新决策的 `reviewed_at` 会单调推进，确保新决策生效。
- 非 dry-run 获取 `LabelsLock`；不会绕过正在运行的复核服务。
- 不物理去重；保留审计轨迹；原子重写。
- `--dry-run` 只报告 `imported/existing/written`，不写。
- 输入损坏 → 整体拒绝，不部分导入。

### 12.2 `labels stats`

```bash
extractvoice --workspace PATH labels stats [--labels labels/labels.jsonl] \
  [--candidates JSONL] [--json]
```

输出：候选总数、已复核、`accept`/`reject`/`unsure`、未复核、stale、未知候选。stale 由 `candidate_fingerprint`/哈希/时长判定；只读。

## 13. `export`

```bash
extractvoice --workspace PATH export --candidates JSONL --labels labels/labels.jsonl \
  --out DIR [--force] [--allow-empty-text] [--dry-run] [--json]
```

输出：

```text
DIR/
├── wavs/<candidate_id>.wav
├── metadata.csv
├── manifest.jsonl
└── export.json
```

- 只导出 `decision=accept`；`reject`/`unsure`/未复核不导出。
- 校验候选存在、`candidate_fingerprint`/哈希/时长与候选一致；stale（含旧标签缺 fingerprint）返回 `4`，要求重新复核。
- 默认要求 `transcript` 非空；`--allow-empty-text` 显式放行并记录。
- 复制 WAV 字节，不转码；复制后校验 SHA-256。
- `metadata.csv`：UTF-8、LF、表头 `file|text|language|duration_ms|source`；每行 5 字段；`file` 为 `wavs/<id>.wav`。
- `transcript` 的换行规范为空格；`candidate_id`/`source`/`language`/`transcript` 任一含 `|` 返回 `4`；`candidate_id`/`source`/`language` 含换行也拒绝。
- `manifest.jsonl`：候选字段 + 标签摘要 + 输出路径/哈希 + 工具版本。
- `export.json`：schema、时间、候选/标签 SHA-256、计数、选项。
- 输出目录必须不存在或为空；`--force` 只覆盖已知文件，遇到未知文件仍拒绝；不会删除输出目录外的文件。
- 路径/文件名比较大小写与 NFC 不敏感，避免 Windows case-only 覆盖。
- 无 `accept` 返回 `4`，不创建空导出。
- 不写数据集仓库、不生成 train/val/test、不上传。

## 14. `validate`

```bash
extractvoice --workspace PATH validate \
  [--candidates JSONL] [--labels PATH] [--export DIR] [--json]
```

检查：

- `project.json` 可解析、schema/layout 版本受支持；
- 候选 JSONL 每行合法、ID 唯一、时间戳/时长自洽、`audio_path` 在工作区内、WAV 存在且哈希匹配；
- 标签合法、decision 枚举、带时区时间戳（未来 >5 分钟拒绝）、哈希/时长、`candidate_fingerprint`；
- 未知候选/过期标签/多条记录；旧标签缺 fingerprint 计为 stale warning；
- `--export` 时交叉核对候选、生效标签、`manifest.jsonl`、`metadata.csv`（5 字段）、WAV 哈希/时长、decision/stale 与 `export.json`；
- 不检查 Git 跟踪状态。

行为：

- 只读；不修复、不删除、不重写。
- 有错误返回 `4`；只有 warning 返回 `0`；`--strict` 下 warning（含 stale/未知标签）也返回 `4`。
- `--json` 输出结构化报告（`ok`、`errors`、`warnings`、`counts`）。

## 15. 残余限制与未验证项

- `LabelsLock` 陈旧锁接管存在 TOCTOU 窗口，尚未修复。
- 复核前端同一候选快速乱序响应未修复；服务端全落盘/单调，但 UI 可能被旧响应覆盖。
- `av`/`faster-whisper`/`Demucs`/`SpeechBrain` 的真实媒体/GPU 端到端；
- Python 3.10 未本机实跑（CI 定义了 3.10/3.12 矩阵，但未远端触发；本机仅 3.12）；
- 真实浏览器手工播放/Range 验收；
- 大候选集（>10,000 条）性能/内存未测；
- `separate --device auto` 仍是 CPU + warning；
- Demucs 模型目录只做启发式校验（非空 + 权重扩展名），不能证明与模型结构匹配；
- HTTP handler 1s timeout；空闲 keep-alive 不阻塞退出，活跃长请求仍可能延迟关闭；
- 上游库离线行为（SpeechBrain/Demucs/faster-whisper）；
- `review-html` 在 Windows 绝对短路径（8.3）与长 Unicode 工作区路径混用时，相对 audio 路径可能错误（建议 `cd` 到工作区用相对路径）。
