# 开发、测试与合并

- 版本：v0.1
- 日期：2026-11-29
- 状态：契约核心模块与 CLI 已实现；160 项 pytest 通过（本机 Python 3.12）；可选 GPU 链路未做真实媒体验收
- 相关：[架构](architecture.md) · [CLI](cli.md) · [README](../README.md)

## 1. 范围与目录

```text
Anime2Real-Tool-ExtractVoice/
├── README.md
├── LICENSE / LICENSE-DOCS / NOTICE
├── ASSETS.md / COMMERCIAL.md / LICENSE-HISTORY.md
├── .gitignore
├── .github/workflows/ci.yml
├── docs/
├── pyproject.toml
├── src/extractvoice/
└── tests/
```

约束：

- Python `>=3.10`；源码使用 `src/` 布局。
- 核心运行时依赖为**空**：`dependencies = []`，只 import 标准库。
- extras：`media`（av + numpy）、`asr`（faster-whisper）、`separate`（demucs）、`speaker`（speechbrain + torch）；全部延迟导入。
- 不在核心/CI 安装 torch；GPU 链路不进 CI。
- 不提交媒体、模型、候选、标签、`exports/`、凭据、试点音频。

## 2. 本地环境

```bash
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1

# Linux / macOS
source .venv/bin/activate

python -m pip install -e .
python -m pip install pytest
```

需要可选后端时再单独安装：

```bash
python -m pip install -e ".[media]"
python -m pip install -e ".[asr]"
python -m pip install -e ".[separate]"
python -m pip install -e ".[speaker]"
```

不要把这些 extras 加入核心依赖，也不要在 CI 中安装。

## 3. 验证命令

最低验证集：

```bash
python -m compileall -q src
python -m pytest -q
extractvoice --help
```

当前实际结果（2026-11-29，Windows 11 / Python 3.12）：

```text
python -m compileall -q src      -> exit 0
python -m pytest -q              -> 160 passed
extractvoice --help              -> exit 0，显示契约命令
```

核心 CLI 冒烟（中文/空格根 + 合成 WAV）：`init → segment → export → validate` 为 0；新标签 fingerprint 为 64 位；仅修改 transcript 后 `labels stats` 的 stale=1，`export` 返回 4。

针对性验证（契约模块）：

```bash
python -m pytest tests/test_contract_workspace.py -q
python -m pytest tests/test_contract_candidates.py -q
python -m pytest tests/test_contract_labels.py -q
python -m pytest tests/test_contract_review.py -q
python -m pytest tests/test_contract_export.py -q
```

Windows PowerShell 示例：

```powershell
$env:PYTHONUTF8 = "1"
python -m compileall -q src
python -m pytest -q
extractvoice --help
```

### 3.1 测试分层

| 层 | 文件 | 是否依赖额外包 | 是否进 CI |
|---|---|---|---|
| 工作区/doctor | `test_contract_workspace.py`、`test_paths.py` | 否 | 是 |
| 候选/segment | `test_contract_candidates.py` | 否 | 是 |
| 标签/锁/导入 | `test_contract_labels.py` | 否 | 是 |
| 复核 HTTP/离线 HTML | `test_contract_review.py` | 否 | 是 |
| 导出 | `test_contract_export.py` | 否 | 是 |
| 校验 | `test_contract_validate.py`、`test_contract_cli.py` | 否 | 是 |
| 可选阶段包装 | `test_contract_stages.py` | 否（fake 后端） | 是 |
| 可选后端 | `test_media.py`、`test_asr.py`、`test_separation.py`、`test_speaker.py` | 否（fake） | 是 |
| 真实 GPU/媒体 | 无 | 是 | 否（人工验收） |

### 3.2 TDD 记录

当前最终运行：

```text
python -m pytest -q -> 160 passed
```

本次维护没有重新制造/保存“先红后绿”的逐步日志；不能把最终全绿当作完整 TDD 证据。新增功能仍要求：

1. 先写失败测试，运行并记录**红灯**命令与真实输出。
2. 写最小实现，运行同一测试，记录**绿灯**命令与真实输出。
3. 再补边界测试（损坏 JSONL、重复 candidate_id、路径穿越、中文/空格根、锁冲突、stale）。
4. 最后运行完整测试与 `--help`。

禁止：

- 为了让测试通过而删除/跳过有效测试；
- 用 mock 掩盖核心持久化/导出逻辑；
- 在测试中访问网络、下载模型或依赖 GPU；
- 把“代码已写”当作“测试已通过”。

### 3.3 契约测试清单

当前已有：

- [x] `portable_name` 保留中文、过滤 Windows 非法字符、避开保留名、长度截断。
- [x] `init` 创建文档布局；不覆盖用户文件；`--force` 补齐。
- [x] `doctor` 只读，报告 extras/ffmpeg/ffprobe/writable。
- [x] 候选 ID 稳定/可移植/冲突后缀；长 source ≤120 且保留原文；JSONL roundtrip/校验。
- [x] `segment` padding、收缩重叠、丢弃过短/过长、长词切分短头/尾计入 too_short、写 clips。
- [x] `segment`/`score --out` 仅 `.jsonl`；`review-html --out` 仅 `.html`/`.htm`；拒绝 media/models/audio/clips 目录，`--force` 不能绕过。
- [x] 标签 schema、accept/reject/unsure、带时区 reviewed_at、最新生效、时间相同后者优先。
- [x] `candidate_fingerprint`：新标签写入 canonical 指纹；transcript/source/language/时间变化或旧标签缺指纹 → stale。
- [x] 标签原子快照、损坏行不覆盖、跨进程锁、import 同锁、并发 POST 串行化、stats。
- [x] `reviewed_at` 带时区、未来 >5 分钟拒绝、append 对同候选单调推进。
- [x] 复核 HTTP：分页、POST、stale、Range、Host 403、路径穿越 404、CSP、reviewer/备注转义、缺 WAV 离线页、1s timeout/空闲 keep-alive。
- [x] 已复核候选实际 WAV 存在/SHA 懒校验、修改/删除 stale、缓存需重启。
- [x] 离线 HTML：相对音频、无外链、下载 labels。
- [x] 导出：只 accept、stale/旧指纹拒绝、5 字段 metadata（含 `|` 校验）、哈希、未知文件/目录外拒绝、case-only 路径。
- [x] `validate --export` 交叉核对候选/生效标签/manifest/metadata/hash/decision/stale。
- [x] 路径：中文/空格根、Windows 保留名、`..` 路径段拒绝、`a..b` 合法、case/NFC 冲突。

已覆盖但未做真实端到端：

- [x] 契约 CLI 的 `init/doctor/extract/segment/review/export/validate` 集成测试。
- [x] `check.py` 的独立测试（`test_contract_validate.py`）。
- [x] 同进程并发 POST 串行化、`labels import` 获取锁。
- [ ] `LabelsLock` 陈旧锁接管 TOCTOU 未修。
- [ ] 前端同候选快速乱序响应未修（服务端全落盘/单调，UI 可能旧响应覆盖）。
- [x] `validate --strict`：模块记录标志，CLI 层有 warnings 时返回 `4`。
- [x] `validate --export` 交叉核对候选/生效标签/manifest/metadata/hash/decision/stale。
- [x] `transcribe`/`score` 推理异常可读包装；transcribe auto 对加载+推理失败 CPU fallback。
- [x] `separate` 输入必须工作区内、模型目录 `.th`/`.yaml`、调用 Demucs 前校验。
- [ ] `av`/`faster-whisper`/`Demucs`/`SpeechBrain` 真实媒体/GPU 端到端。
- [ ] Python 3.10 本机实跑（CI 定义 3.10/3.12，未远端触发）。
- [ ] 真实浏览器手工播放/Range、大候选集性能。
- [ ] `review-html` 绝对短路径（8.3）与长 Unicode 混用时相对 audio 路径可能错误；建议 `cd` 到工作区用相对路径。
- [x] HTTP handler 1s timeout；空闲 keep-alive 不阻塞退出；活跃长请求仍可能延迟关闭。
- [ ] `separate --device auto` 仍是 CPU + warning；Demucs 模型目录只做启发式校验。

## 4. CI

工作流：`.github/workflows/ci.yml`

- 触发：仅 `workflow_dispatch`（手动）。
- 权限：`contents: read`。
- 矩阵：Python `3.10`、`3.12`。
- 步骤：checkout → setup-python → 核心安装 → `compileall` → `pytest` → `extractvoice --help`。
- 不安装 torch/av/faster-whisper/demucs/speechbrain；不下载模型；不访问媒体。
- 并发：同一 workflow/ref 取消旧运行。

本地模拟：

```bash
python -m pip install -e .
python -m pip install pytest
python -m compileall -q src
python -m pytest -q
extractvoice --help
```

CI 矩阵定义为 Python 3.10/3.12，但**尚未在远端触发**；本机只实跑 3.12。首次手动运行后，把结果写入 README 的“验证状态”，不要预先宣称通过。

## 5. Windows 与中文路径

契约：

- `--workspace`、媒体/参考路径、`source`/`name` 按 Unicode 处理；测试使用中文/空格临时根。
- `portable_name` 保留中文与空格；替换 `< > : " / \ | ? *`、控制字符；避开 Windows 保留名；超长截断加哈希。
- 使用 `pathlib.Path`；文件读写显式 `encoding="utf-8"`；JSONL 用 LF。
- 不使用 `os.system` 拼接路径；子进程用参数列表。
- 候选 `audio_path` 必须是相对工作区路径；`resolve_within` 拒绝越界。`candidate_id` 不能是绝对路径/盘符/UNC/`..` 路径段；`a..b` 合法。
- 生成名与路径比较使用 `name_key`/`path_key`（大小写与 NFC 不敏感），避免 Windows case-only 覆盖。
- 跨盘符无法计算相对路径时，离线 HTML 明确报错。
- 测试包含中文目录、空格目录、Windows 保留名、`..` 越界。

建议环境：

```powershell
$env:PYTHONUTF8 = "1"
chcp 65001   # 可选；仅影响控制台显示
```

不要在代码中依赖 `chcp`；它只是终端显示设置。CLI 启动时会把 stdout/stderr 重配为 UTF-8；仍建议在 Windows PowerShell 中设置 `PYTHONUTF8=1` 以统一 Python 行为。

## 6. 依赖与接口变更

- 新增运行时依赖：默认拒绝；确有必要时说明理由、许可、平台 wheel 体积，并更新 extra、文档与 CI。
- 核心依赖必须保持为空；可选依赖不得在模块顶层 import。
- CLI 参数/默认值/字段/退出码变更：同步 [cli.md](cli.md)、[outputs.md](outputs.md)、[review.md](review.md) 与测试。
- 候选/标签/导出 schema 变更：提升 `schema_version`，提供旧数据读取或迁移说明；不得静默改写旧文件。
- `candidate_fingerprint` 是兼容性字段：旧标签可缺失但必须按 stale 处理；新增/修改指纹覆盖字段需同步 [review.md](review.md) 与测试。
- 安全默认值（回环、端口 0、无自动接受、原子快照、单写者锁）不得为了便利而放宽。

## 7. 提交与评审清单

提交前：

- [ ] `git status --porcelain` 只包含预期文件；没有媒体/模型/凭据/临时文件。
- [ ] 没有 `__pycache__`、`.pytest_cache`、`.venv`、日志、`work/`、`labels/`、`exports/` 被跟踪。
- [ ] `python -m compileall -q src` 通过。
- [ ] `python -m pytest -q` 通过（当前 160 项）；红灯/绿灯记录已保存。
- [ ] `extractvoice --help` 与至少一个契约核心命令实际运行。
- [ ] 文档中的命令与实现一致；未验证项没有被写成“已通过”。
- [ ] 许可/权利表述与 [rights.md](rights.md)、[ASSETS.md](../ASSETS.md)、[NOTICE](../NOTICE) 一致。

评审时重点看：

- 是否存在任何自动接受/阈值接受路径；
- 是否存在本工具主动联网/下载路径（上游行为需单独说明）；
- 标签写入是否原子快照 + 锁；损坏行是否报错；
- 导出是否只读 `accept` 且校验哈希/stale；
- 路径是否可移植、是否有穿越风险；
- 可选依赖是否延迟导入，缺依赖是否给出可操作错误；
- 是否有真实媒体/模型/凭据被误提交；
- 契约 CLI 与模块是否一致，退出码是否使用 `exc.exit_code`。

## 8. 发布清单

- [ ] 版本号与 `LICENSE-HISTORY.md` 更新。
- [ ] README“验证状态”按实际运行结果更新；未验证项保留。
- [ ] CI 手动运行通过（核心、无 torch）。
- [ ] 在 Windows 中文路径工作区跑通 `init → segment → review → export → validate`；确认旧标签缺 `candidate_fingerprint` 为 stale。
- [ ] 真实浏览器手工播放/Range；大候选集性能。
- [ ] 检查 `exports/` 不含源媒体、模型、标签或不需要的中间文件。
- [ ] 确认仓库无媒体/模型/凭据；`git status` 干净。
- [ ] 商业授权与下架联系方式可用。

## 9. 文档-only 变更的验证

只改文档/治理文件时，至少执行：

```bash
# 检查 Markdown 相对链接目标存在 + 代码围栏成对
python - <<'PY'
from pathlib import Path
import re, sys
root = Path('.')
errors = []
for md in list(root.glob('*.md')) + list(root.glob('docs/*.md')):
    text = md.read_text(encoding='utf-8')
    if text.count(chr(96) * 3) % 2:
        errors.append(f'{md}: unbalanced code fences')
    for target in re.findall(r'\]\(([^)]+)\)', text):
        if target.startswith(('http://', 'https://', '#', 'mailto:')):
            continue
        path = (md.parent / target.split('#', 1)[0]).resolve()
        if not path.exists():
            errors.append(f'{md}: {target}')
print('\n'.join(errors) or 'links ok')
sys.exit(1 if errors else 0)
PY

# 检查 workflow YAML 可解析（需要 PyYAML，仅本地检查，不是项目依赖）
python -c "import yaml; yaml.safe_load(open('.github/workflows/ci.yml', encoding='utf-8')); print('yaml ok')"
```

这些检查不能替代实现测试。
