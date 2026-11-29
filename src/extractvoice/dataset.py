"""Accept-only export with the documented output directory contract."""

from __future__ import annotations

import json
from pathlib import Path

from . import __version__
from .candidate import candidate_is_stale, read_candidates
from .errors import ValidationError
from .jsonio import atomic_write_bytes, atomic_write_text, read_json, sha256_file, utc_now
from .labelstore import effective_labels, read_labels
from .paths import Workspace, path_key, resolve_within
from .wavio import wav_info

EXPORT_SCHEMA = 1
METADATA_HEADER = "file|text|language|duration_ms|source"


def _existing_known_files(out: Path) -> set[str]:
    manifest = out / "manifest.jsonl"
    if not manifest.is_file():
        return set()
    known = set()
    try:
        text = manifest.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return known
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        value = row.get("output_path")
        if not isinstance(value, str) or not value.startswith("wavs/"):
            continue
        name = value[len("wavs/") :]
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            continue
        known.add(value)
    return known


def export_accepts(
    workspace: Workspace,
    *,
    candidates_path: str | Path,
    labels_path: str | Path,
    out_dir: str | Path,
    force: bool = False,
    allow_empty_text: bool = False,
    dry_run: bool = False,
) -> dict:
    candidates_path = Path(candidates_path)
    labels_path = Path(labels_path)
    out = Path(out_dir)
    candidates = read_candidates(candidates_path, workspace=workspace, check_audio=True)
    events = read_labels(labels_path)
    state = effective_labels(events)
    selected = []
    stale = []
    for candidate in candidates:
        record = state.get(candidate["candidate_id"])
        if not record or record["decision"] != "accept":
            continue
        if candidate_is_stale(candidate, record):
            stale.append(candidate["candidate_id"])
            continue
        for field in ("candidate_id", "source", "language"):
            value = str(candidate[field])
            if "|" in value or "\n" in value or "\r" in value:
                raise ValidationError(
                    f"{candidate['candidate_id']}: {field} 含 '|' 或换行，无法写 metadata.csv"
                )
        text = candidate["transcript"].replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
        if "|" in text:
            raise ValidationError(
                f"{candidate['candidate_id']}: 文本包含 '|'，无法写 metadata.csv"
            )
        if not text and not allow_empty_text:
            raise ValidationError(f"{candidate['candidate_id']}: 空文本；使用 --allow-empty-text")
        selected.append((candidate, record, text))
    if stale:
        raise ValidationError(f"标签已过期 (stale)，请重新复核: {sorted(stale)[:5]}")
    if not selected:
        raise ValidationError("没有 decision=accept 的候选；不会创建空导出")

    if out.exists() and not out.is_dir():
        raise ValidationError(f"导出路径不是目录: {out}")
    if out.exists():
        entries = list(out.iterdir())
        if entries and not force:
            raise ValidationError(f"导出目录非空: {out}（使用 --force）")
        if force:
            allowed = {"wavs", "metadata.csv", "manifest.jsonl", "export.json"}
            unknown = [entry.name for entry in entries if entry.name not in allowed]
            if unknown:
                raise ValidationError(f"导出目录含未知文件，拒绝覆盖: {unknown[:5]}")
            wavs_dir = resolve_within(out, "wavs") if (out / "wavs").exists() else out / "wavs"
            if wavs_dir.is_dir():
                known = _existing_known_files(out)
                wanted_keys = {
                    path_key(wavs_dir / f"{candidate['candidate_id']}.wav")
                    for candidate, _, _ in selected
                }
                known_keys = {path_key(out / item) for item in known}
                for path in wavs_dir.glob("*.wav"):
                    if path_key(path) not in wanted_keys and path_key(path) not in known_keys:
                        raise ValidationError(
                            f"导出目录含未知 WAV，拒绝覆盖: wavs/{path.name}"
                        )
    old_known = _existing_known_files(out) if out.exists() else set()

    counts = {
        "candidates": len(candidates),
        "accept": sum(1 for record in state.values() if record["decision"] == "accept"),
        "exported": len(selected),
        "skipped": len(candidates) - len(selected),
    }
    result = {
        "counts": counts,
        "files": [f"wavs/{candidate['candidate_id']}.wav" for candidate, _, _ in selected],
        "out_dir": str(out),
        "dry_run": bool(dry_run),
    }
    if dry_run:
        return result

    wavs = resolve_within(out, "wavs")
    wavs.mkdir(parents=True, exist_ok=True)
    manifest_lines = []
    metadata_lines = [METADATA_HEADER]
    for candidate, record, text in selected:
        source = workspace.root / candidate["audio_path"]
        data = source.read_bytes()
        if sha256_file(source) != candidate["clip_sha256"]:
            raise ValidationError(f"{candidate['candidate_id']}: 候选 WAV 哈希与清单不一致")
        target = resolve_within(wavs, f"{candidate['candidate_id']}.wav")
        atomic_write_bytes(target, data)
        output_sha = sha256_file(target)
        if output_sha != candidate["clip_sha256"]:
            raise ValidationError(f"{candidate['candidate_id']}: 复制后哈希不一致")
        output_path = f"wavs/{candidate['candidate_id']}.wav"
        metadata_lines.append(
            f"{output_path}|{text}|{candidate['language']}|{candidate['duration_ms']}|{candidate['source']}"
        )
        manifest_lines.append(
            json.dumps(
                {
                    "schema_version": 1,
                    "candidate_id": candidate["candidate_id"],
                    "output_path": output_path,
                    "clip_sha256": candidate["clip_sha256"],
                    "output_sha256": output_sha,
                    "source": candidate["source"],
                    "start_ms": candidate["start_ms"],
                    "end_ms": candidate["end_ms"],
                    "duration_ms": candidate["duration_ms"],
                    "transcript": text,
                    "language": candidate["language"],
                    "label": {
                        "decision": record["decision"],
                        "reviewed_at": record["reviewed_at"],
                        "reviewer": record["reviewer"],
                        "note": record["note"],
                    },
                    "tool_version": __version__,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
    atomic_write_text(out / "metadata.csv", "\n".join(metadata_lines) + "\n")
    atomic_write_text(out / "manifest.jsonl", "\n".join(manifest_lines) + "\n")
    wanted_keys = {
        path_key(wavs / f"{candidate['candidate_id']}.wav")
        for candidate, _, _ in selected
    }
    for old in old_known:
        if not old.startswith("wavs/"):
            continue
        name = old[len("wavs/") :]
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            continue
        try:
            stale_path = resolve_within(wavs, name)
            if path_key(stale_path) not in wanted_keys and stale_path.is_file():
                stale_path.unlink()
        except Exception:
            pass
    export = {
        "schema_version": EXPORT_SCHEMA,
        "created_at": utc_now(),
        "tool_version": __version__,
        "candidates_sha256": sha256_file(candidates_path),
        "labels_sha256": sha256_file(labels_path),
        "counts": counts,
        "options": {"allow_empty_text": bool(allow_empty_text)},
        "warnings": [],
    }
    atomic_write_text(
        out / "export.json",
        json.dumps(export, ensure_ascii=False, indent=2) + "\n",
    )
    return result
