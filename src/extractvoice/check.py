"""Read-only workspace consistency checks that never trust the export manifest."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .candidate import candidate_is_stale, read_candidates
from .errors import ValidationError
from .jsonio import read_json, sha256_file
from .labelstore import effective_labels, labels_stats, read_labels
from .paths import Workspace, path_key, resolve_within
from .wavio import wav_info
from .workspace import read_project

HASH_RE = re.compile(r"^[0-9a-f]{64}$")
METADATA_HEADER = "file|text|language|duration_ms|source"


def _check_candidates(workspace: Workspace, path: Path, errors: list[str], warnings: list[str]) -> list[dict]:
    if not path.is_file():
        errors.append(f"缺少候选清单: {path}")
        return []
    try:
        rows = read_candidates(path, workspace=workspace, check_audio=False)
    except (ValidationError, OSError, UnicodeDecodeError, ValueError) as exc:
        errors.append(f"候选清单无法解析: {exc}")
        return []
    for row in rows:
        audio = workspace.root / row["audio_path"]
        if not audio.is_file():
            errors.append(f"{row['candidate_id']}: 候选 WAV 不存在 {audio}")
            continue
        try:
            info = wav_info(audio)
            digest = sha256_file(audio)
        except Exception as exc:  # noqa: BLE001 - malformed media becomes a validation error
            errors.append(f"{row['candidate_id']}: 无法读取 WAV: {exc}")
            continue
        if info["sample_width_bits"] != 16:
            errors.append(f"{row['candidate_id']}: 候选 WAV 不是 PCM16")
        if abs(info["duration_s"] * 1000 - row["duration_ms"]) > 2:
            errors.append(f"{row['candidate_id']}: WAV 时长与 duration_ms 不一致")
        if digest != row["clip_sha256"]:
            errors.append(f"{row['candidate_id']}: 候选 WAV 哈希与清单不一致")
    return rows


def _read_jsonl(path: Path, errors: list[str], label: str) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"{label} 无法读取: {exc}")
        return []
    rows = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            errors.append(f"{label}:{lineno}: 不是合法 JSON")
            continue
        if not isinstance(row, dict):
            errors.append(f"{label}:{lineno}: 必须是 JSON 对象")
            continue
        rows.append(row)
    return rows


def _check_export(
    workspace: Workspace,
    export_dir: Path,
    errors: list[str],
    *,
    candidates_path: Path,
    labels_path: Path,
    candidates: list[dict] | None = None,
    label_events: list[dict] | None = None,
) -> dict:
    export_json = export_dir / "export.json"
    metadata = export_dir / "metadata.csv"
    manifest = export_dir / "manifest.jsonl"
    for path in (export_json, metadata, manifest):
        if not path.is_file():
            errors.append(f"导出目录缺少 {path.name}")
    if not export_json.is_file() or not metadata.is_file() or not manifest.is_file():
        return {"files": 0}

    try:
        export = read_json(export_json)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"export.json 无法解析: {exc}")
        return {"files": 0}
    if not isinstance(export, dict):
        errors.append("export.json 必须是 JSON 对象")
        return {"files": 0}

    manifest_rows = _read_jsonl(manifest, errors, "manifest.jsonl")
    try:
        metadata_text = metadata.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"metadata.csv 无法读取: {exc}")
        return {"files": 0}
    metadata_rows: dict[str, list[str]] = {}
    for lineno, line in enumerate(metadata_text.splitlines(), start=1):
        if not line:
            continue
        if lineno == 1:
            if line != METADATA_HEADER:
                errors.append("metadata.csv 表头不符合契约")
            continue
        parts = line.split("|")
        if len(parts) != 5:
            errors.append(f"metadata.csv:{lineno}: 字段数不是 5")
            continue
        key = path_key(export_dir / parts[0])
        if key in metadata_rows:
            errors.append(f"metadata.csv:{lineno}: 重复路径 {parts[0]}")
        metadata_rows[key] = parts

    seen: set[str] = set()
    manifest_by_key: dict[str, dict] = {}
    candidate_by_id = {row["candidate_id"]: row for row in (candidates or [])}
    state = effective_labels(label_events or [])
    wavs = export_dir / "wavs"
    for row in manifest_rows:
        output_path = row.get("output_path")
        if not isinstance(output_path, str) or not output_path.startswith("wavs/"):
            errors.append(f"manifest.jsonl: 非法 output_path {output_path!r}")
            continue
        name = output_path[len("wavs/") :]
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            errors.append(f"manifest.jsonl: 非法 output_path {output_path!r}")
            continue
        try:
            output = resolve_within(wavs, name)
        except Exception:  # noqa: BLE001
            errors.append(f"manifest.jsonl: output_path 越界 {output_path!r}")
            continue
        key = path_key(output)
        if key in seen:
            errors.append(f"manifest.jsonl: 重复 output_path {output_path}")
            continue
        seen.add(key)
        manifest_by_key[key] = row
        label = row.get("label")
        if not isinstance(label, dict) or label.get("decision") != "accept":
            errors.append(f"manifest.jsonl: {output_path} 的 label.decision 不是 accept")
        clip_sha = row.get("clip_sha256")
        output_sha = row.get("output_sha256")
        if not isinstance(clip_sha, str) or not HASH_RE.match(clip_sha):
            errors.append(f"manifest.jsonl: {output_path} 的 clip_sha256 非法")
        if not isinstance(output_sha, str) or not HASH_RE.match(output_sha):
            errors.append(f"manifest.jsonl: {output_path} 的 output_sha256 非法")
        if clip_sha != output_sha:
            errors.append(f"manifest.jsonl: {output_path} 的 clip_sha256 != output_sha256")
        if not output.is_file():
            errors.append(f"导出 WAV 不存在: {output}")
            continue
        try:
            info = wav_info(output)
            actual_sha = sha256_file(output)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"导出 WAV 无法读取 {output}: {exc}")
            continue
        if info["sample_width_bits"] != 16:
            errors.append(f"导出 WAV 不是 PCM16: {output}")
        duration = row.get("duration_ms")
        if not isinstance(duration, int) or abs(info["duration_s"] * 1000 - duration) > 2:
            errors.append(f"导出 WAV 时长与 manifest 不一致: {output}")
        if actual_sha != output_sha:
            errors.append(f"导出 WAV 哈希不一致: {output}")

    metadata_keys = set(metadata_rows)
    if metadata_keys != set(manifest_by_key):
        errors.append("metadata.csv 与 manifest.jsonl 文件集合不一致")
    for key, row in manifest_by_key.items():
        parts = metadata_rows.get(key)
        if parts is None:
            continue
        output_path, text, language, duration_ms, source = parts
        if row.get("output_path") != output_path:
            errors.append(f"metadata.csv 与 manifest 路径不一致: {output_path}")
        if str(row.get("transcript", "")) != text:
            errors.append(f"metadata.csv 与 manifest text 不一致: {output_path}")
        if str(row.get("language", "")) != language:
            errors.append(f"metadata.csv 与 manifest language 不一致: {output_path}")
        if str(row.get("duration_ms", "")) != duration_ms:
            errors.append(f"metadata.csv 与 manifest duration_ms 不一致: {output_path}")
        if str(row.get("source", "")) != source:
            errors.append(f"metadata.csv 与 manifest source 不一致: {output_path}")

    for key, row in manifest_by_key.items():
        candidate_id = row.get("candidate_id")
        output_path = row.get("output_path")
        candidate = candidate_by_id.get(candidate_id) if isinstance(candidate_id, str) else None
        if candidate is None:
            errors.append(f"manifest.jsonl: candidate_id 不存在于候选清单: {candidate_id!r}")
            continue
        if output_path != f"wavs/{candidate_id}.wav":
            errors.append(f"manifest.jsonl: output_path 与 candidate_id 不一致: {output_path}")
        if row.get("clip_sha256") != candidate["clip_sha256"]:
            errors.append(f"manifest.jsonl: {candidate_id} clip_sha256 与候选不一致")
        if row.get("output_sha256") != candidate["clip_sha256"]:
            errors.append(f"manifest.jsonl: {candidate_id} output_sha256 与候选不一致")
        expected_text = candidate["transcript"].replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
        for field, expected in (
            ("transcript", expected_text),
            ("source", candidate["source"]),
            ("language", candidate["language"]),
            ("duration_ms", candidate["duration_ms"]),
            ("start_ms", candidate["start_ms"]),
            ("end_ms", candidate["end_ms"]),
        ):
            if row.get(field) != expected:
                errors.append(f"manifest.jsonl: {candidate_id} {field} 与候选不一致")
        record = state.get(candidate_id)
        if record is None or record.get("decision") != "accept":
            errors.append(f"manifest.jsonl: {candidate_id} 没有生效的 accept 标签")
        elif candidate_is_stale(candidate, record):
            errors.append(f"manifest.jsonl: {candidate_id} 的标签已过期 (stale)")

    if wavs.is_dir():
        extra = {path_key(p) for p in wavs.glob("*.wav")} - set(manifest_by_key)
        if extra:
            errors.append(f"导出目录含未登记 WAV: {sorted(extra)[:5]}")
    if not isinstance(export.get("counts"), dict) or export["counts"].get("exported") != len(
        manifest_by_key
    ):
        errors.append("export.json counts.exported 与 manifest 行数不一致")
    if candidates_path.is_file() and export.get("candidates_sha256") != sha256_file(candidates_path):
        errors.append("export.json 记录的候选哈希与当前候选清单不一致")
    if labels_path.is_file() and export.get("labels_sha256") != sha256_file(labels_path):
        errors.append("export.json 记录的标签哈希与当前标签不一致")
    return {"files": len(manifest_by_key)}


def validate_workspace(
    workspace: Workspace,
    *,
    candidates_path: str | Path | None = None,
    labels_path: str | Path | None = None,
    export_dir: str | Path | None = None,
    strict: bool = False,
) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    try:
        read_project(workspace)
    except Exception as exc:  # noqa: BLE001 - malformed project is a validation error
        errors.append(f"project.json 无法读取: {exc}")
    candidates_file = Path(candidates_path) if candidates_path else workspace.contract_candidates_dir / "candidates.jsonl"
    labels_file = Path(labels_path) if labels_path else workspace.labels_file
    candidates = _check_candidates(workspace, candidates_file, errors, warnings)
    events: list[dict] = []
    if not labels_file.is_file():
        warnings.append(f"标签文件不存在: {labels_file}")
    else:
        try:
            events = read_labels(labels_file)
        except (ValidationError, OSError, UnicodeDecodeError, ValueError) as exc:
            errors.append(f"标签文件无法解析: {exc}")
    if events:
        try:
            stats = labels_stats(labels_file, candidates=candidates)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"标签统计失败: {exc}")
        else:
            if stats["unknown"]:
                warnings.append(f"有 {stats['unknown']} 条标签引用未知候选")
            if stats["stale"]:
                warnings.append(f"有 {stats['stale']} 条标签已过期 (stale)")
            if len(events) != len(effective_labels(events)):
                warnings.append("同一候选存在多条标签记录；最新记录生效")
    export_summary = {"files": 0}
    if export_dir is not None:
        export_path = Path(export_dir)
        if not export_path.is_dir():
            errors.append(f"导出目录不存在: {export_path}")
        else:
            try:
                export_summary = _check_export(
                    workspace,
                    export_path,
                    errors,
                    candidates_path=candidates_file,
                    labels_path=labels_file,
                    candidates=candidates,
                    label_events=events,
                )
            except Exception as exc:  # noqa: BLE001 - never traceback from validate
                errors.append(f"导出目录校验失败: {exc}")
    report = {
        "ok": not errors,
        "strict": bool(strict),
        "errors": errors,
        "warnings": warnings,
        "counts": {
            "candidates": len(candidates),
            "labels": len(events),
            "effective_labels": len(effective_labels(events)),
            "export_files": export_summary["files"],
        },
    }
    return report
