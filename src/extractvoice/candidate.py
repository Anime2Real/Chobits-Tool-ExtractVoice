"""Candidate JSONL schema and the pure-stdlib segment stage."""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from pathlib import Path

from . import __version__
from .errors import ValidationError
from .jsonio import atomic_write_text, read_json, sha256_file, utc_now
from .paths import Workspace, ensure_not_protected, name_key, portable_name, resolve_within, validate_output_path
from .wavio import cut_wav, wav_info

SCHEMA_VERSION = 1
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_FIELDS = (
    "schema_version",
    "candidate_id",
    "audio_path",
    "source",
    "start_ms",
    "end_ms",
    "duration_ms",
    "transcript",
    "language",
    "clip_sha256",
    "source_sha256",
    "similarity",
    "reference_id",
    "score_kind",
    "created_at",
    "tool_version",
)


def candidate_fingerprint(candidate: dict) -> str:
    fields = {
        "candidate_id": candidate.get("candidate_id", ""),
        "clip_sha256": candidate.get("clip_sha256", ""),
        "duration_ms": candidate.get("duration_ms", 0),
        "transcript": candidate.get("transcript", ""),
        "source": candidate.get("source", ""),
        "language": candidate.get("language", ""),
        "start_ms": candidate.get("start_ms", 0),
        "end_ms": candidate.get("end_ms", 0),
    }
    payload = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def candidate_is_stale(candidate: dict, record: dict) -> bool:
    fingerprint = record.get("candidate_fingerprint")
    return (
        not isinstance(fingerprint, str)
        or fingerprint != candidate_fingerprint(candidate)
        or record.get("clip_sha256") != candidate.get("clip_sha256")
        or record.get("candidate_duration_ms") != candidate.get("duration_ms")
    )


def validate_candidate_id(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValidationError("candidate_id 缺失")
    if len(value) > 120:
        raise ValidationError(f"candidate_id 过长: {value!r}")
    if unicodedata.normalize("NFC", value) != value:
        raise ValidationError(f"candidate_id 必须是 NFC 规范化形式: {value!r}")
    if portable_name(value, "", 120) != value:
        raise ValidationError(f"candidate_id 含 Windows 非法字符或保留名: {value!r}")
    if Path(value).is_absolute() or re.match(r"^[A-Za-z]:", value) or value.startswith(("/", "\\")):
        raise ValidationError(f"candidate_id 不能是绝对路径或盘符: {value!r}")
    if value in (".", "..") or ".." in Path(value).parts:
        raise ValidationError(f"candidate_id 不能包含 ..: {value!r}")
    return value


def candidate_id(source: str, start_ms: int, end_ms: int, taken: set[str] | None = None) -> str:
    start, end = int(start_ms), int(end_ms)
    if start < 0 or end <= start:
        raise ValidationError(f"非法候选时间: {start}..{end}")
    time_suffix = f"-{start:08d}-{end:08d}"
    max_source = max(1, 120 - len(time_suffix) - 8)
    component = portable_name(str(source), "source", max_source)
    base = component + time_suffix
    validate_candidate_id(base)
    if not taken or name_key(base) not in taken:
        return base
    index = 2
    while name_key(f"{base}-{index}") in taken:
        index += 1
    return f"{base}-{index}"


def _validate_candidate(row: dict, *, workspace: Workspace | None, location: str, check_audio: bool) -> dict:
    if not isinstance(row, dict):
        raise ValidationError(f"{location}: 候选必须是 JSON 对象")
    missing = [field for field in REQUIRED_FIELDS if field not in row]
    if missing:
        raise ValidationError(f"{location}: 缺少字段 {missing}")
    if row["schema_version"] != SCHEMA_VERSION:
        raise ValidationError(f"{location}: 不支持的 schema_version {row['schema_version']!r}")
    for field in ("candidate_id", "source", "transcript", "language", "created_at", "tool_version"):
        if not isinstance(row[field], str):
            raise ValidationError(f"{location}: {field} 必须是字符串")
    if not row["candidate_id"] or not row["source"]:
        raise ValidationError(f"{location}: candidate_id/source 不能为空")
    try:
        validate_candidate_id(row["candidate_id"])
    except ValidationError as exc:
        raise ValidationError(f"{location}: {exc}") from None
    for field in ("start_ms", "end_ms", "duration_ms"):
        if not isinstance(row[field], int):
            raise ValidationError(f"{location}: {field} 必须是整数毫秒")
    if row["start_ms"] < 0 or row["end_ms"] <= row["start_ms"]:
        raise ValidationError(f"{location}: 非法时间戳 {row['start_ms']}..{row['end_ms']}")
    if row["duration_ms"] != row["end_ms"] - row["start_ms"]:
        raise ValidationError(f"{location}: duration_ms 与 end_ms-start_ms 不一致")
    audio_path = row["audio_path"]
    if not isinstance(audio_path, str) or not audio_path:
        raise ValidationError(f"{location}: audio_path 缺失")
    if (
        Path(audio_path).is_absolute()
        or re.match(r"^[A-Za-z]:", audio_path)
        or audio_path.startswith(("/", "\\"))
    ):
        raise ValidationError(f"{location}: audio_path 必须是相对工作区路径")
    if ".." in Path(audio_path).parts:
        raise ValidationError(f"{location}: audio_path 不能包含 ..")
    if workspace is not None:
        try:
            resolved = resolve_within(workspace.root, audio_path)
        except Exception as exc:  # noqa: BLE001 - normalize path failure
            raise ValidationError(f"{location}: audio_path 越界: {exc}") from None
        if check_audio and not resolved.is_file():
            raise ValidationError(f"{location}: 候选 WAV 不存在 {resolved}")
    for field in ("clip_sha256", "source_sha256"):
        value = row[field]
        if not isinstance(value, str) or not HASH_RE.match(value):
            raise ValidationError(f"{location}: {field} 必须是 64 位小写十六进制")
    if row["similarity"] is not None and not isinstance(row["similarity"], (int, float)):
        raise ValidationError(f"{location}: similarity 必须是数字或 null")
    if row["reference_id"] is not None and not isinstance(row["reference_id"], str):
        raise ValidationError(f"{location}: reference_id 必须是字符串或 null")
    if row["score_kind"] not in (None, "ranking_only"):
        raise ValidationError(f"{location}: score_kind 只能是 null 或 'ranking_only'")
    return row


def read_candidates(
    path: str | Path,
    *,
    workspace: Workspace | None = None,
    check_audio: bool = False,
) -> list[dict]:
    target = Path(path)
    if not target.is_file():
        raise ValidationError(f"候选清单不存在: {target}")
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"无法读取候选清单 {target}: {exc}") from None
    rows = []
    seen = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except ValueError:
            raise ValidationError(f"{target}:{lineno}: 不是合法 JSON") from None
        row = _validate_candidate(
            raw, workspace=workspace, location=f"{target}:{lineno}", check_audio=check_audio
        )
        key = name_key(row["candidate_id"])
        if key in seen:
            raise ValidationError(f"{target}:{lineno}: 重复 candidate_id {row['candidate_id']}")
        seen.add(key)
        rows.append(row)
    return rows


def write_candidates(path: str | Path, rows: list[dict]) -> None:
    seen = set()
    lines = []
    for row in rows:
        validate_candidate_id(row.get("candidate_id", ""))
        key = name_key(row["candidate_id"])
        if key in seen:
            raise ValidationError(f"重复 candidate_id {row['candidate_id']}")
        seen.add(key)
        lines.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    atomic_write_text(path, "".join(lines))


def _words(segment: dict) -> list[dict]:
    words = segment.get("words")
    if not isinstance(words, list) or not words:
        return []
    clean = []
    for word in words:
        if not isinstance(word, dict):
            raise ValidationError("transcript words 必须是对象")
        try:
            start = int(word["start_ms"])
            end = int(word["end_ms"])
            text = str(word["text"])
        except (KeyError, TypeError, ValueError):
            raise ValidationError("transcript word 缺少 start_ms/end_ms/text") from None
        if start < 0 or end <= start:
            raise ValidationError(f"transcript word 时间非法: {start}..{end}")
        clean.append({"start_ms": start, "end_ms": end, "text": text})
    return clean


def _split_long(segment: dict, max_ms: int, min_ms: int) -> tuple[list[dict], bool, int]:
    words = _words(segment)
    if not words:
        return [], False, 0
    chunks = []
    current = []
    start = words[0]["start_ms"]
    for word in words:
        if word["end_ms"] - start > max_ms and current:
            chunks.append(current)
            current = []
            start = word["start_ms"]
        if word["end_ms"] - word["start_ms"] > max_ms:
            return [], False, 0
        current.append(word)
    if current:
        chunks.append(current)
    out = []
    dropped_short = 0
    for chunk in chunks:
        start_ms = chunk[0]["start_ms"]
        end_ms = chunk[-1]["end_ms"]
        if end_ms - start_ms < min_ms:
            if out and end_ms - out[-1]["start_ms"] <= max_ms:
                out[-1]["end_ms"] = end_ms
                out[-1]["text"] += "".join(word["text"] for word in chunk)
                continue
            dropped_short += 1
            continue
        out.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "text": "".join(word["text"] for word in chunk).strip(),
            }
        )
    return out, True, dropped_short


def segment_candidates(
    workspace: Workspace,
    *,
    audio_path: str | Path,
    transcript_path: str | Path,
    out_path: str | Path,
    clips_dir: str | Path,
    min_ms: int = 800,
    max_ms: int = 10000,
    pad_ms: int = 150,
    source_name: str | None = None,
    force: bool = False,
) -> dict:
    if min_ms < 0 or max_ms <= 0 or min_ms >= max_ms:
        raise ValidationError("min_ms/max_ms 非法")
    if pad_ms < 0:
        raise ValidationError("pad_ms 不能为负")
    audio = Path(audio_path)
    if not audio.is_file():
        raise ValidationError(f"音频不存在: {audio}")
    info = wav_info(audio)
    if info["sample_width_bits"] != 16:
        raise ValidationError(f"{audio}: 需要 PCM16 WAV")
    duration_ms = int(round(info["duration_s"] * 1000))
    transcript = read_json(transcript_path)
    if not isinstance(transcript, dict) or not isinstance(transcript.get("segments"), list):
        raise ValidationError(f"{transcript_path}: 转写结构非法")
    declared = transcript.get("duration_ms")
    if isinstance(declared, int) and abs(declared - duration_ms) > 50:
        raise ValidationError(
            f"{transcript_path}: duration_ms {declared} 与音频 {duration_ms} 不一致"
        )
    language = str(transcript.get("language") or "ja")
    out = validate_output_path(workspace, out_path, {".jsonl"}, "候选清单")
    clips = Path(clips_dir)
    protected = [audio, Path(transcript_path), workspace.project_file, workspace.labels_file]
    ensure_not_protected(out, protected, "候选清单")
    if out.exists() and not force:
        raise ValidationError(f"候选清单已存在: {out}（使用 --force 覆盖）")
    clips.mkdir(parents=True, exist_ok=True)
    source = str(source_name or audio.stem)
    if not source.strip():
        source = audio.stem
    source_sha = sha256_file(audio)

    chunks = []
    dropped = {"too_short": 0, "too_long": 0, "invalid": 0}
    warnings = []
    for index, segment in enumerate(transcript["segments"]):
        if not isinstance(segment, dict):
            raise ValidationError(f"transcript segment {index} 必须是对象")
        try:
            start = int(segment["start_ms"])
            end = int(segment["end_ms"])
            text = str(segment.get("text", ""))
        except (KeyError, TypeError, ValueError):
            raise ValidationError(f"transcript segment {index} 缺少 start_ms/end_ms/text") from None
        if start < 0 or end <= start:
            raise ValidationError(f"transcript segment {index} 时间非法: {start}..{end}")
        if end > duration_ms:
            raise ValidationError(f"transcript segment {index} 超出音频时长: {end} > {duration_ms}")
        if end - start > max_ms:
            parts, ok, short_dropped = _split_long(segment, max_ms, min_ms)
            if short_dropped:
                dropped["too_short"] += short_dropped
                warnings.append(
                    f"segment {index}: 词边界切分丢弃 {short_dropped} 个过短片段"
                )
            if not ok:
                dropped["too_long"] += 1
                warnings.append(f"segment {index}: 超过 {max_ms}ms 且无法按词边界切分，已丢弃")
                continue
            chunks.extend(parts)
        else:
            chunks.append({"start_ms": start, "end_ms": end, "text": text})

    chunks.sort(key=lambda item: (item["start_ms"], item["end_ms"]))
    padded = []
    for chunk in chunks:
        start = max(0, chunk["start_ms"] - pad_ms)
        end = min(duration_ms, chunk["end_ms"] + pad_ms)
        padded.append(
            {
                **chunk,
                "orig_start_ms": chunk["start_ms"],
                "orig_end_ms": chunk["end_ms"],
                "start_ms": start,
                "end_ms": end,
            }
        )
    for index in range(1, len(padded)):
        previous, current = padded[index - 1], padded[index]
        if current["start_ms"] < previous["end_ms"]:
            midpoint = (previous["end_ms"] + current["start_ms"]) // 2
            warnings.append(
                f"padding 重叠: {previous['end_ms']} / {current['start_ms']} 收缩到 {midpoint}ms"
            )
            previous["end_ms"] = midpoint
            current["start_ms"] = midpoint
    accepted = []
    for chunk in padded:
        if chunk["end_ms"] - chunk["start_ms"] > max_ms:
            if chunk["orig_end_ms"] - chunk["orig_start_ms"] > max_ms:
                dropped["too_long"] += 1
                warnings.append("padding 后仍超过 max_ms，且原片段过长，已丢弃")
                continue
            excess = chunk["end_ms"] - chunk["start_ms"] - max_ms
            start_pad = max(0, chunk["orig_start_ms"] - chunk["start_ms"])
            end_pad = max(0, chunk["end_ms"] - chunk["orig_end_ms"])
            start_trim = min(start_pad, excess)
            chunk["start_ms"] += start_trim
            excess -= start_trim
            end_trim = min(end_pad, excess)
            chunk["end_ms"] -= end_trim
            warnings.append("padding 被收缩以满足 max_ms")
        if chunk["end_ms"] <= chunk["start_ms"]:
            dropped["invalid"] += 1
            continue
        if chunk["end_ms"] - chunk["start_ms"] < min_ms:
            dropped["too_short"] += 1
            continue
        accepted.append(chunk)

    rows = []
    taken = set()
    prepared = []
    committed = []
    backups = []
    try:
        for index, chunk in enumerate(accepted):
            cid = candidate_id(source, chunk["start_ms"], chunk["end_ms"], taken)
            taken.add(name_key(cid))
            target = clips / f"{cid}.wav"
            ensure_not_protected(target, protected, "候选片段")
            if target.exists() and not force:
                raise ValidationError(f"候选片段已存在: {target}（使用 --force 覆盖）")
            temp = target.with_name(f".tmp-{os.getpid()}-{index}-{target.name}")
            prepared.append((chunk, cid, target, temp))
            try:
                cut_wav(
                    audio,
                    temp,
                    chunk["start_ms"] / 1000.0,
                    chunk["end_ms"] / 1000.0,
                    fade_ms=0,
                )
            except BaseException:
                try:
                    temp.unlink()
                except OSError:
                    pass
                raise
        for index, (chunk, cid, target, temp) in enumerate(prepared):
            backup = None
            if target.exists():
                backup = target.with_name(f".tmp-backup-{os.getpid()}-{index}-{target.name}")
                os.replace(target, backup)
                backups.append(backup)
            try:
                os.replace(temp, target)
            except BaseException:
                if backup is not None:
                    os.replace(backup, target)
                raise
            committed.append((target, backup))
            rows.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "candidate_id": cid,
                    "audio_path": workspace.relative(target),
                    "source": source,
                    "start_ms": chunk["start_ms"],
                    "end_ms": chunk["end_ms"],
                    "duration_ms": chunk["end_ms"] - chunk["start_ms"],
                    "transcript": chunk["text"],
                    "language": language,
                    "clip_sha256": sha256_file(target),
                    "source_sha256": source_sha,
                    "similarity": None,
                    "reference_id": None,
                    "score_kind": None,
                    "created_at": utc_now(),
                    "tool_version": __version__,
                }
            )
        write_candidates(out, rows)
    except BaseException:
        for target, backup in reversed(committed):
            try:
                if target.exists():
                    target.unlink()
                if backup is not None and backup.exists():
                    os.replace(backup, target)
            except OSError:
                pass
        for _, _, _, temp in prepared:
            try:
                temp.unlink()
            except OSError:
                pass
        for backup in backups:
            try:
                backup.unlink()
            except OSError:
                pass
        raise
    else:
        for backup in backups:
            try:
                backup.unlink()
            except OSError:
                pass
    return {
        "counts": {"segments": len(transcript["segments"]), "candidates": len(rows)},
        "dropped": dropped,
        "warnings": warnings,
        "candidates": rows,
    }
