# 工作区与输出格式

- 版本：v0.1
- 日期：2026-11-29
- 状态：与 `candidate.py` / `labelstore.py` / `dataset.py` / `workspace.py` 对齐；CLI 已接线；160 项测试通过（本机 Python 3.12）
- 相关：[CLI](cli.md) · [复核](review.md) · [架构](architecture.md)

## 1. 工作区布局

`init` 创建：

```text
<root>/
├── project.json
├── .gitignore
├── media/
├── models/
├── logs/
├── work/
│   ├── audio/<name>.wav
│   ├── audio/<name>.json
│   ├── stems/<name>/vocals.wav
│   ├── stems/<name>/no_vocals.wav
│   ├── stems/<name>/separate.json
│   ├── transcripts/<name>.json
│   └── candidates/
│       ├── candidates.jsonl
│       ├── candidates.scored.jsonl
│       └── clips/<candidate_id>.wav
├── labels/
│   ├── labels.jsonl
│   └── review.html
└── exports/
    └── <run>/
        ├── wavs/<candidate_id>.wav
        ├── metadata.csv
        ├── manifest.jsonl
        └── export.json
```

- `media/`、`models/`、`work/`、`labels/`、`exports/`、`logs/` 默认 ignored。
- 工作区根路径可含中文/空格；生成名由 `portable_name` 过滤 Windows 非法字符、避开保留名。
- 不把源媒体复制进仓库；不把 `exports/` 提交到 Git。

## 2. `project.json`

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

- `name` 由 `portable_name` 处理；保留中文。
- 不含用户名、绝对路径、令牌、媒体哈希。
- `schema_version`/`layout_version` 变化时必须提供迁移说明；当前只支持 `1`。

## 3. 音频中间产物

### 3.1 `work/audio/<name>.wav`

| 属性 | 值 |
|---|---|
| 容器 | WAV（RIFF） |
| 编码 | PCM 16-bit little-endian |
| 采样率 | 默认 16000 Hz（`--sample-rate`） |
| 声道 | 默认 1（`--channels`） |
| 命名 | `--name` 或输入 stem；`portable_name` 过滤 |

`work/audio/<name>.json`：

```json
{
  "schema_version": 1,
  "name": "ep01",
  "source_name": "第01话.mkv",
  "duration_ms": 1450000,
  "sample_rate": 16000,
  "channels": 1,
  "sample_width_bytes": 2,
  "wav_sha256": "…",
  "created_at": "2026-11-29T00:00:00+00:00",
  "tool_version": "0.1.0"
}
```

- 不记录源媒体绝对路径；`source_name` 只用于人读。
- 需要溯源时自行保留源媒体与提取参数。

### 3.2 `work/transcripts/<name>.json`

`segment` 依赖的最小结构：

```json
{
  "schema_version": 1,
  "source_sha256": "…",
  "duration_ms": 1450000,
  "language": "ja",
  "segments": [
    {"start_ms": 12340, "end_ms": 15820, "text": "……", "words": [{"start_ms": 12340, "end_ms": 13000, "text": "…"}]}
  ],
  "created_at": "2026-11-29T00:00:00+00:00",
  "tool_version": "0.1.0"
}
```

- `words` 可省略或为 `null`；存在时用于长片段切分。
- `duration_ms` 与音频时长差 >50 ms 时 `segment` 报错。
- 空语音为 `segments: []`，不是错误。
- 文本保留原语言；不自动翻译、不自动改写。

## 4. 候选清单 `work/candidates/candidates.jsonl`

UTF-8、无 BOM、每行一个对象、LF。

```json
{"schema_version":1,"candidate_id":"ep01-00012340-00015820","audio_path":"work/candidates/clips/ep01-00012340-00015820.wav","source":"ep01","start_ms":12340,"end_ms":15820,"duration_ms":3480,"transcript":"……","language":"ja","clip_sha256":"…","source_sha256":"…","similarity":null,"reference_id":null,"score_kind":null,"created_at":"2026-11-29T00:00:00+00:00","tool_version":"0.1.0"}
```

| 字段 | 类型 | 必填 | 规则 |
|---|---|---|---|
| `schema_version` | int | 是 | `1` |
| `candidate_id` | string | 是 | 唯一；`<source>-<start_ms:08d>-<end_ms:08d>`；中文/空格保留，非法字符替换；冲突加后缀 |
| `audio_path` | string | 是 | 相对工作区、`/` 分隔；不得绝对或含 `..` |
| `source` | string | 是 | 来源标识；`portable_name` 处理；不含绝对路径 |
| `start_ms` / `end_ms` | int | 是 | `0 <= start < end` |
| `duration_ms` | int | 是 | 必须等于 `end_ms - start_ms` |
| `transcript` | string | 是 | 可为空；导出默认拒绝空文本 |
| `language` | string | 是 | 简化 BCP 47，如 `ja` |
| `clip_sha256` | string | 是 | 64 位小写十六进制 |
| `source_sha256` | string | 是 | 64 位小写十六进制 |
| `similarity` | number/null | 是 | 未评分为 null；建议 `[-1,1]` |
| `reference_id` | string/null | 是 | 最接近参考；不是身份 |
| `score_kind` | string/null | 是 | 有评分时必须 `ranking_only` |
| `created_at` | string | 是 | ISO 8601 |
| `tool_version` | string | 是 | 生成版本 |

约束：

- 所有候选保留；低分不删除。
- 没有 `decision`/`accepted`/`speaker_confirmed` 字段；候选本身不代表接受。
- 重复 `candidate_id` → `validate`/`export` 拒绝。
- 清单不得出现绝对路径、盘符、UNC 或 `..` 越界。
- 空行可跳过；空白行不计入候选。

### 4.1 候选 ID

- `candidate_id = <source>-<start_ms:08d>-<end_ms:08d>`。
- `source` 由 `portable_name` 处理：保留中文/空格，替换 `< > : " / \ | ? *` 与控制字符，避开 Windows 保留名。
- 冲突时追加 `-2`、`-3`。
- 重跑同一音频/时间戳应得到同一 ID；修改切分参数可能产生新 ID。
- `candidate_id` 最长 120 字符、NFC；不能是绝对路径/盘符/UNC，不能含 `/`、`\` 或以 `..` 作为路径段；`a..b` 这类普通名字合法。
- 长 `source` 在候选 JSON 中保留原文；`candidate_id` 只取截断后的 source + 稳定短哈希，最终 ≤120 字符。
- 长片段按词切分时，过短头部/尾部片段计入 `dropped.too_short` 并产生 warning。
- 候选 ID/路径比较使用大小写与 NFC 不敏感的 `name_key`/`path_key`，避免 Windows case-only 覆盖。

## 5. 标签 `labels/labels.jsonl`

格式与生效规则见 [review.md](review.md#4-labelsjsonl-格式)。摘要：

```json
{"schema_version":1,"candidate_id":"ep01-00012340-00015820","decision":"accept","reviewed_at":"2026-11-29T12:34:56+00:00","reviewer":"local","note":"","clip_sha256":"…","candidate_duration_ms":3480,"similarity_at_review":0.71,"candidate_fingerprint":"…","tool_version":"0.1.0"}
```

- 同一候选多条记录时，最新 `reviewed_at` 生效；时间相同文件中靠后记录生效。追加新决策时 `reviewed_at` 单调推进，避免旧未来时间戳压住新决策。
- 文件是审计日志，不物理去重。
- 未知候选标签保留但统计/validate 报告。
- stale（`candidate_fingerprint` 缺失/不匹配）不得导出；指纹覆盖候选 ID、WAV 哈希、时长、转写、来源、语言、起止时间。
- 旧标签（没有 `candidate_fingerprint`）仍可解析，但一律视为 stale，需要重新复核。
- `reviewed_at` 必须是带时区 ISO 8601；超过当前时间 5 分钟拒绝。

## 6. 导出目录 `exports/<run>/`

```text
exports/<run>/
├── wavs/<candidate_id>.wav
├── metadata.csv
├── manifest.jsonl
└── export.json
```

### 6.1 `wavs/`

- 只包含 `decision=accept` 且 `candidate_fingerprint` 匹配（非 stale）的候选。
- 复制候选 WAV 字节，不转码；保持 PCM16/采样率/声道。
- 文件名 `<candidate_id>.wav`；复制后重新计算 SHA-256 并比对。
- 不含源媒体、人声轨、模型、标签或日志。

### 6.2 `metadata.csv`

UTF-8、无 BOM、LF；表头：

```csv
file|text|language|duration_ms|source
wavs/ep01-00012340-00015820.wav|……|ja|3480|ep01
```

- 固定 5 字段；分隔符 `|`。
- `transcript` 中的换行规范为空格；`candidate_id`/`source`/`language`/`transcript` 任一包含 `|` 时拒绝导出（返回 `4`）；`candidate_id`/`source`/`language` 含换行也拒绝。
- 空文本默认拒绝；`--allow-empty-text` 显式放行并记录。
- 顺序按候选清单顺序；不额外加引号。

### 6.3 `manifest.jsonl`

每行一个导出对象：

```json
{"schema_version":1,"candidate_id":"ep01-00012340-00015820","output_path":"wavs/ep01-00012340-00015820.wav","clip_sha256":"…","output_sha256":"…","source":"ep01","start_ms":12340,"end_ms":15820,"duration_ms":3480,"transcript":"……","language":"ja","label":{"decision":"accept","reviewed_at":"2026-11-29T12:34:56+00:00","reviewer":"local","note":""},"tool_version":"0.1.0"}
```

- `label` 只记录生效的 `accept` 摘要。
- 不写绝对路径/模型路径/凭据。

### 6.4 `export.json`

```json
{
  "schema_version": 1,
  "created_at": "2026-11-29T13:00:00+00:00",
  "tool_version": "0.1.0",
  "candidates_sha256": "…",
  "labels_sha256": "…",
  "counts": {"candidates": 128, "accept": 42, "exported": 42, "skipped": 86},
  "options": {"allow_empty_text": false},
  "warnings": []
}
```

- `skipped` 包含 reject/unsure/未复核/过期；明细可由 `validate` 报告。
- `--force` 只覆盖本工具已知文件，并只清理 manifest 登记的旧 wavs；不会删除输出目录外的文件，未知文件仍拒绝。
- `validate --export` 会交叉核对候选、生效标签、manifest、metadata、WAV 哈希/时长、decision/stale 与 export.json。
- 生成后不自动修改；重新导出应使用新目录或 `--force`。

## 7. 哈希与溯源

- 所有哈希为 SHA-256，小写十六进制，流式计算。
- 候选哈希用于检测 stale、导出复制完整性、页面一致性。
- 源 WAV 哈希用于候选溯源；不要求源媒体哈希。
- 哈希不是加密；工作区权限自行管理。

## 8. 路径、命名与编码

### 8.1 中文与 Windows

契约：

- CLI 参数按 Unicode 处理；不假设 ASCII/GBK。
- 使用 `pathlib.Path`；文件读写显式 `encoding="utf-8"`；JSONL 用 LF。
- `portable_name`：
  - 保留中文、空格、字母、数字、`-`、`_`、`.`；
  - 替换 `< > : " / \ | ? *` 与控制字符为 `_`；
  - 去除首尾空格/点；
  - Windows 保留名（`CON`、`PRN`、`AUX`、`NUL`、`COM1`…`COM9`、`LPT1`…`LPT9`）加 `_` 前缀；
  - 超过 120 字符截断并加 8 位哈希。
- 候选 `audio_path` 用 `/`；读取时兼容 `\`，写出统一 `/`。
- 跨盘符相对路径无法计算时，离线 HTML 明确报错。
- `segment`/`score --out` 必须是 `.jsonl`；`review-html --out` 必须是 `.html`/`.htm`；拒绝 `media/`、`models/`、`work/audio/`、`work/candidates/clips/`；`--force` 不能绕过。
- 候选 ID/路径比较使用大小写与 NFC 不敏感键（Windows case-only 冲突会被拒绝或复用同一路径）。

### 8.2 编码

| 文件 | 编码 | 换行 |
|---|---|---|
| `project.json` | UTF-8 无 BOM | LF |
| `candidates.jsonl` | UTF-8 无 BOM | LF |
| `labels.jsonl` | UTF-8 无 BOM | LF |
| `manifest.jsonl` | UTF-8 无 BOM | LF |
| `metadata.csv` | UTF-8 无 BOM | LF |
| `export.json` | UTF-8 无 BOM | LF |
| 日志/终端 | UTF-8（建议 `PYTHONUTF8=1`） | 平台默认 |

不要输出 BOM；不要用本地代码页。

## 9. 默认忽略规则

仓库根与工作区 `.gitignore` 覆盖：

- `media/`、`models/`、`work/`、`labels/`、`exports/`、`logs/`；
- `*.wav`、`*.flac`、`*.mp3`、`*.m4a`、`*.aac`、`*.mp4`、`*.mkv`、`*.mov`、`*.avi`、`*.webm`；
- `*.pth`、`*.pt`、`*.ckpt`、`*.safetensors`、`*.onnx`、`*.bin`；
- `labels*.jsonl`、`candidates*.jsonl`、`review.html`、`review_labels_*.json`、`labels*.lock`；
- `__pycache__/`、`.venv/`、`.pytest_cache/`、`*.egg-info/`、`build/`、`dist/`；
- `.tmp-*`、`*.tmp`、`*.part`。

**不要**：

- `git add -f` 任何媒体、模型、候选、标签、导出；
- 把 `labels.jsonl` 当作“代码”提交；
- 在 issue/PR 上传真实音频、模型或转写。

## 10. 清理与保留

- `work/` 可删除后重建；删除前确认没有正在复核的包。
- `labels/` 是人工成果；删除不可恢复；导出前复制备份。
- `exports/` 是交付物；不要放在仓库内。
- `media/`、`models/` 由用户管理；工具不自动删除。
- 不提供“自动清理旧候选”；避免误删人工成果。
