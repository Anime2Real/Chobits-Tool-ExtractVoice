# 人工复核与标签持久化

- 版本：v0.1
- 日期：2026-11-29
- 状态：与 `review_ui.py` / `labelstore.py` 对齐；160 项 pytest 通过（本机 Python 3.12），CLI 已接线
- 相关：[CLI](cli.md) · [输出格式](outputs.md) · [架构](architecture.md)

## 1. 人工闸门

复核是导出前**唯一**的接受机制：

- `score` 的相似度只能排序，不能给出 `accept`。
- 只有人工写入 `decision=accept` 的候选才可能被 `export` 导出。
- `reject`、`unsure` 都不是接受；`unsure` 不会被自动升级。
- 工具不提供“全部接受”“按阈值接受”“自动接受高分”的批量路径。
- 复核不是说话人确认；页面明确写“相似度仅用于排序，不是说话人确认”。

复核服务是**前台、本地、单用户**进程；不后台驻留、不随系统启动、不提供多用户账户。

## 2. 启动与默认值

```bash
extractvoice --workspace "D:/角色语音/试点 01" review \
  --candidates work/candidates/candidates.scored.jsonl \
  --labels labels/labels.jsonl
```

| 项 | 默认 | 说明 |
|---|---|---|
| 监听地址 | `127.0.0.1` | 允许 `localhost`/`::1`；不提供 `0.0.0.0` |
| 端口 | `0` | 系统分配；启动后打印实际 URL |
| 浏览器 | 自动打开 | `--no-browser` 关闭；打开失败只警告 |
| 标签文件 | `labels/labels.jsonl` | 不存在则创建；父目录必须可写 |
| 复核人 | `local` | 写入记录；不要求真实姓名 |
| 运行方式 | 前台 | `Ctrl+C` 退出；关闭浏览器不会停止服务 |

启动流程：

1. 读取并校验候选 JSONL；任何非法行 → 返回 `4`，不启动。
2. 读取已有标签；非法行 → 返回 `4`，不覆盖。
3. 获取 `labels.jsonl.lock` 独占锁；被活进程占用 → 返回 `5`；陈旧锁清理。
4. 绑定 `127.0.0.1:0`，打印 URL 与标签路径，尝试打开浏览器。
5. 进入请求循环，直到 `Ctrl+C` 或致命错误。
6. 退出时释放锁；已落盘标签保持不变。
7. `Ctrl+C` 后 `server_close()` 会等待活跃请求；HTTP handler `timeout=1.0`，空闲 keep-alive 不阻塞退出，活跃长请求仍可能延迟。

终端示例：

```text
review: http://127.0.0.1:54321/
labels: D:\角色语音\试点 01\labels\labels.jsonl
candidates: 128 total, 37 reviewed, 91 unreviewed
similarity is ranking only, not speaker verification.
press Ctrl+C to stop.
```

## 3. 页面要求

### 3.1 列表与详情

页面至少展示：

- 候选 ID、来源、起止时间、时长；
- 转写文本（可为空）；
- 参考相似度与 `reference_id`，并标注“ranking only, not speaker verification”；
- 当前决策（未复核/accept/reject/unsure）与备注；
- stale 标记（`candidate_fingerprint` 缺失/不一致；它覆盖候选 ID、WAV 哈希、时长、转写、来源、语言、起止时间）；
- 已复核/未复核计数与筛选。

音频要求：

- 播放候选 WAV；
- 支持进度拖动（HTTP `Range`，测试覆盖 `bytes=0-99` → 206）；
- 不自动播放、不自动连播；
- 加载失败显示错误，不把失败当静音。

### 3.2 决策

| 决策 | 含义 | 是否可导出 |
|---|---|---|
| `accept` | 人工确认可用于本次导出 | 是 |
| `reject` | 人工确认不采用 | 否 |
| `unsure` | 暂不确定，留待复查 | 否 |

要求：

- 选择后立即 POST；服务端原子落盘并返回记录后，页面显示“已保存”。
- 保存失败时回滚页面状态并显示错误；不得静默丢失。
- 修改决策追加新记录；旧记录保留；最新 `reviewed_at` 生效，时间相同文件中靠后记录生效。
- 备注默认限制 2000 字符；拒绝 NUL。
- 对已复核候选懒校验实际 WAV 存在性与 SHA-256；修改/删除 WAV 即 stale；页面显示 audio 加载失败提示。校验结果缓存，运行中修改 WAV 需重启复核会话才能看到。
- 页面不得提供“接受全部”“按阈值接受”按钮。
- 页面不得把相似度显示成“匹配/确认/同一人”。

### 3.3 离线 HTML

- `review-html` 生成单文件 HTML；内联 CSS/JS，无 CDN/远程字体/外链图片。`--out` 仅 `.html`/`.htm`，拒绝 `media/`、`models/`、`work/audio/`、`work/candidates/clips/`；`--force` 不能绕过。
- 音频 `src` 是相对路径；HTML 必须在工作区内，保持目录结构。
- 决策保存在浏览器内存；刷新会丢失（未实现 localStorage）。
- 前端同一候选快速连续操作时，响应乱序可能让旧响应覆盖新 UI 状态；服务端仍完整落盘并按单调时间生效（残余 UI 风险）。
- 候选 WAV 缺失/被修改不会导致整页生成失败；已复核项会标 stale，页面仍生成，缺失/损坏音频在浏览器中播放失败。
- reviewer 名称与候选文本会做 HTML/JSON 转义，不能通过 `__CANDIDATES__` 等 token 注入脚本。
- “下载 labels.jsonl”只导出已复核候选（`decision != unreviewed`），由浏览器生成 Blob。
- 下载不等于写入工作区；必须显式导入：

```bash
extractvoice --workspace "D:/角色语音/试点 01" labels import \
  --input "<下载目录>/labels.jsonl" --labels labels/labels.jsonl
```

导入先完整校验；有非法行整体拒绝，不部分合并。非 dry-run 导入会获取 `LabelsLock`，不会绕过正在运行的复核服务；旧标签缺 `candidate_fingerprint` 可导入，但随后为 stale。

## 4. `labels.jsonl` 格式

### 4.1 行格式

UTF-8、无 BOM、每行一个 JSON、LF：

```json
{"schema_version":1,"candidate_id":"ep01-00012340-00015820","decision":"accept","reviewed_at":"2026-11-29T12:34:56+00:00","reviewer":"local","note":"","clip_sha256":"…","candidate_duration_ms":3480,"similarity_at_review":0.7123,"candidate_fingerprint":"…","tool_version":"0.1.0"}
```

| 字段 | 必填 | 规则 |
|---|---|---|
| `schema_version` | 是 | 当前 `1` |
| `candidate_id` | 是 | 非空；必须能在候选清单中找到（导入时可暂不校验） |
| `decision` | 是 | `accept` / `reject` / `unsure` |
| `reviewed_at` | 是 | 带时区的 ISO 8601；服务端生成；导入保留；naive 时间拒绝；超过 now+5 分钟拒绝 |
| `reviewer` | 是 | 非空；默认 `local` |
| `note` | 否 | 字符串；≤2000 字符；默认空 |
| `clip_sha256` | 是 | 决策时候选 WAV 的 SHA-256（64 位小写十六进制） |
| `candidate_duration_ms` | 是 | 决策时候选时长（正整数） |
| `similarity_at_review` | 否 | 数字或 `null`；仅审计 |
| `candidate_fingerprint` | 新记录必有 | 64 位小写十六进制；候选 canonical 字段哈希。旧标签可缺失，但缺失即视为 stale |
| `tool_version` | 是 | 写入记录的版本 |

服务端接收的最小请求体：

```json
{"candidate_id":"ep01-00012340-00015820","decision":"accept","note":""}
```

`reviewed_at`、哈希、时长、相似度、`reviewer` 由服务端填充；客户端不能伪造 `reviewed_at` 覆盖历史。

### 4.2 生效规则

- 同一 `candidate_id` 有多条记录时，`reviewed_at` 最新的一条生效；时间相同则文件中靠后的记录生效（`effective_labels`）。`append_label` 对同候选做单调时间保证，新决策不会被旧未来时间戳压住。
- `candidate_fingerprint` 对候选的 `candidate_id`、`clip_sha256`、`duration_ms`、`transcript`、`source`、`language`、`start_ms`、`end_ms` 做 canonical JSON 哈希。上述任一字段变化、或标签缺少 fingerprint，均为 stale。
- `review`/`labels stats` 标记 stale；`export` 对 stale 的 `accept` 直接失败（退出码 `4`）；`validate` 将其列为 warning（`--strict` 下退出码 `4`）。
- `labels.jsonl` 是审计日志，不做物理去重；`labels stats`/`export` 按生效记录计算。
- 未知候选标签保留，但 `labels stats`/`validate` 报告；`export` 忽略。
- 不允许删除记录来“清空”决策；如需新决策，追加记录。
- 手工编辑必须一行一个 JSON；格式错误会导致读取失败。

## 5. 原子持久化与锁

### 5.1 写入算法（`labelstore.append_label`）

1. 读取并校验现有 `labels.jsonl`；任何非法行 → 中止，不写。
2. 校验新记录；追加到内存列表。
3. `atomic_write_text`：同目录临时文件 → 写入全部记录 → `flush` + `os.fsync` → `os.replace`。
4. POSIX 上目录 fsync 未显式实现；断电持久性属于未验证项。
5. 任一步失败：删除临时文件，旧 `labels.jsonl` 保持完整。

性质：

- 每次变更都是完整快照；读取者要么看到旧文件，要么看到新文件。
- 单写者锁 `LabelsLock`：原子创建 `<labels>.lock` 写入 PID；发现活进程占用 → `ServiceConflictError`（退出码 `5`）；陈旧锁清理。
- 不是逐行追加；文件会随历史增长，`labels import` 直接合并。
- 进程崩溃可能留下 `.tmp-*`；旧快照仍可用。
- `ReviewSession` 使用 `RLock` 序列化同进程的 POST 读-改-写；`labels import` 非 dry-run 也使用 `LabelsLock`，不会绕过复核锁。
- `LabelsLock` 的陈旧锁接管存在 TOCTOU 窗口（检查 PID 与 unlink 之间），尚未修复；不要把锁文件放在不可信目录。
- 跨进程仍只允许一个写者；第二个服务/导入会得到退出码 `5`。

### 5.2 崩溃与磁盘满

- 磁盘满/写入失败：接口返回错误，页面回滚；旧快照保持可用。
- 崩溃留下的 `.tmp-*`：可清理本工具命名模式的临时文件；不得删除用户文件。
- Windows 上 `os.replace` 目标被占用时可能失败；应重试有限次数后报错，不破坏旧文件。
- 不做自动“修复”或截断；损坏文件交由用户备份后处理。

## 6. HTTP 契约

服务只绑定回环；`create_server` 拒绝非回环 host。所有响应 `Cache-Control: no-store`。

| 方法 | 路径 | 作用 |
|---|---|---|
| `GET` | `/` | 复核页面（内联 CSS/JS） |
| `GET` | `/api/session` | 候选/已复核/未复核/stale/标签路径/复核人/版本 |
| `GET` | `/api/candidates?offset=0&limit=100` | 候选分页；`limit` 上限 1000 |
| `GET` | `/api/candidates/<id>` | 单条候选 |
| `GET` | `/api/labels` | 生效标签 + stats |
| `POST` | `/api/labels` | 写入一条决策；返回 `{label}` |
| `GET` | `/media/<id>` | 候选 WAV；只允许清单内 ID |
| `GET` | `/healthz` | `{"status":"ok"}` |

要求：

- 校验 `Host` 头只接受 `127.0.0.1` / `localhost` / `::1`（含端口）；否则 403。
- `POST` 只接受 `application/json`；请求体上限 16 KiB；非法 JSON/非对象 → 400。
- 未知 `candidate_id` → 404；非法 decision/字段 → 400；成功 → 201。
- `/media/<id>` 通过候选 ID 查表；拒绝 `/`、`\` 与清单外文件；`..` 作为路径段由 candidate_id 校验拒绝，`a..b` 合法。
- 支持 `Range`/206；不支持时也能完整播放。
- 不设置 CORS；页面不加载外部资源；HTML 响应带 CSP（`default-src 'self'`、内联样式/脚本、`media-src 'self'`）和 `X-Content-Type-Options: nosniff`。HTTP handler `timeout=1.0`，空闲 keep-alive 不阻塞退出；活跃长请求仍可能延迟关闭。
- 日志关闭（`log_message` 空实现），不记录请求体。
- 不做用户鉴权；只依赖回环绑定 + Host 校验。不要通过反向代理/隧道暴露。

## 7. 安全与隐私

| 风险 | 处置 |
|---|---|
| 服务被局域网访问 | 只绑回环；`create_server` 拒绝非回环 |
| DNS rebinding | 校验 `Host` 头 |
| 路径穿越 | 候选 ID 查表；拒绝 `/`、`\` 与路径段 `..`；`a..b` 合法 |
| 页面注入 | 转写/备注按文本渲染；JSON 嵌入转义 `<`/`>`/`&`；reviewer 同时做 HTML/JSON 转义；CSP 限制资源 |
| 隐私泄露 | 无遥测、无上传；日志关闭；输出默认 ignored |
| 误接受 | 无自动接受；导出只读 `accept` |
| 标签损坏 | 读取报错；原子快照；损坏时拒绝写入 |
| 多实例写冲突 | `.lock` + PID；活进程占用 → 退出码 5 |
| 同进程并发 | `ReviewSession` RLock 串行化 POST；测试覆盖并发写 |
| 旧标签/缺指纹 | 旧标签仍可读，但缺 `candidate_fingerprint` 即 stale，需重新复核 |
| 浏览器缓存音频 | `Cache-Control: no-store` |

不要通过反向代理、隧道或端口转发把复核服务暴露到公网。

## 8. 恢复手册

| 情况 | 处理 |
|---|---|
| 标签文件损坏，服务拒绝启动 | 先复制备份；用 `validate`/报错行号定位；修复或删除损坏行 |
| 崩溃后留下 `.tmp-*` | 确认无服务运行后可删除；旧标签应仍可用 |
| 锁文件残留 | 确认没有复核服务进程；删除 `.lock` 后重启 |
| 磁盘满 | 释放空间；旧快照应完整；重新提交失败决策 |
| 浏览器打不开 | 复制终端 URL 手动访问；检查只绑回环；尝试 `--no-browser` |
| 音频无法播放 | 确认候选 WAV 存在、哈希匹配、路径未移动 |
| 离线标签未生效 | 确认已运行 `labels import`，检查 `labels stats` |

## 9. 残余限制与未验证项

- `LabelsLock` 陈旧锁接管存在 TOCTOU 窗口，尚未修复。
- 前端同一候选快速乱序响应未修复；服务端全落盘/单调，但 UI 可能旧响应覆盖新状态。
- `av`/`faster-whisper`/`Demucs`/`SpeechBrain` 真实媒体/GPU 端到端；
- Python 3.10 本机未实跑；CI 3.10/3.12 矩阵未远端触发；
- `separate --device auto` 仍是 CPU+warning；Demucs 模型目录只做 `.th`/`.yaml` 启发式校验；
- 真实浏览器（Chrome/Edge/Firefox/Safari）在 Windows 中文路径下的手工播放/Range/下载；
- 大候选集（>10,000 条）分页/内存/响应时间（页面一次性嵌入所有候选）；
- 断电/强制结束下的 `os.replace`/fsync 持久性；
- HTTP handler `timeout=1.0`；空闲 keep-alive 不阻塞退出，活跃长请求仍可能延迟关闭。
- `review-html` 在 Windows 绝对短路径（8.3）与长 Unicode 工作区路径混用时，相对 audio 路径可能错误；建议 `cd` 到工作区用相对路径。
