"""Human decisions with atomic snapshot persistence and single-writer locking."""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .candidate import candidate_fingerprint, candidate_is_stale
from .errors import ServiceConflictError, ValidationError
from .jsonio import atomic_write_text, utc_now

SCHEMA_VERSION = 1
DECISIONS = ("accept", "reject", "unsure")
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_NOTE = 2000
FIELDS = (
    "schema_version",
    "candidate_id",
    "decision",
    "reviewed_at",
    "reviewer",
    "note",
    "clip_sha256",
    "candidate_duration_ms",
    "similarity_at_review",
    "tool_version",
)


def _parse_time(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValidationError(f"reviewed_at 必须是带时区的 ISO 8601 字符串: {value!r}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValidationError(f"reviewed_at 不是 ISO 8601: {value!r}") from None
    if parsed.tzinfo is None:
        raise ValidationError(f"reviewed_at 必须带时区（UTC 或偏移）: {value!r}")
    parsed = parsed.astimezone(timezone.utc)
    if parsed > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise ValidationError(f"reviewed_at 过于超前（超过当前时间 5 分钟）: {value!r}")
    return parsed


def make_label(
    candidate: dict,
    decision: str,
    *,
    reviewer: str = "local",
    note: str = "",
    reviewed_at: str | None = None,
    tool_version: str = __version__,
) -> dict:
    if decision not in DECISIONS:
        raise ValidationError(f"decision 必须是 {DECISIONS}: {decision!r}")
    candidate_id = candidate.get("candidate_id")
    if not isinstance(candidate_id, str) or not candidate_id:
        raise ValidationError("candidate_id 缺失")
    digest = candidate.get("clip_sha256")
    if not isinstance(digest, str) or not HASH_RE.match(digest):
        raise ValidationError("clip_sha256 必须是 64 位小写十六进制")
    duration = candidate.get("duration_ms")
    if not isinstance(duration, int) or duration <= 0:
        raise ValidationError("candidate_duration_ms 必须是正整数")
    if not isinstance(note, str) or len(note) > MAX_NOTE:
        raise ValidationError(f"note 必须是 <= {MAX_NOTE} 字符的字符串")
    if "\x00" in note:
        raise ValidationError("note 不能包含 NUL")
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise ValidationError("reviewer 不能为空")
    similarity = candidate.get("similarity")
    if similarity is not None and not isinstance(similarity, (int, float)):
        raise ValidationError("similarity 必须是数字或 null")
    timestamp = reviewed_at or utc_now()
    _parse_time(timestamp)
    return {
        "schema_version": SCHEMA_VERSION,
        "candidate_id": candidate_id,
        "decision": decision,
        "reviewed_at": timestamp,
        "reviewer": reviewer.strip(),
        "note": note,
        "clip_sha256": digest,
        "candidate_duration_ms": duration,
        "similarity_at_review": similarity,
        "candidate_fingerprint": candidate_fingerprint(candidate),
        "tool_version": tool_version,
    }


def _validate_event(raw: dict, location: str, *, allow_empty_reviewer: bool = False) -> dict:
    if not isinstance(raw, dict):
        raise ValidationError(f"{location}: 标签必须是 JSON 对象")
    missing = [field for field in FIELDS if field not in raw]
    if missing:
        raise ValidationError(f"{location}: 缺少字段 {missing}")
    if raw["schema_version"] != SCHEMA_VERSION:
        raise ValidationError(f"{location}: 不支持的 schema_version {raw['schema_version']!r}")
    if not isinstance(raw["candidate_id"], str) or not raw["candidate_id"]:
        raise ValidationError(f"{location}: candidate_id 缺失")
    if raw["decision"] not in DECISIONS:
        raise ValidationError(f"{location}: 非法 decision {raw['decision']!r}")
    _parse_time(raw["reviewed_at"])
    if not isinstance(raw["reviewer"], str) or (not raw["reviewer"].strip() and not allow_empty_reviewer):
        raise ValidationError(f"{location}: reviewer 缺失")
    if not isinstance(raw["note"], str) or len(raw["note"]) > MAX_NOTE or "\x00" in raw["note"]:
        raise ValidationError(f"{location}: note 非法")
    if not isinstance(raw["clip_sha256"], str) or not HASH_RE.match(raw["clip_sha256"]):
        raise ValidationError(f"{location}: clip_sha256 非法")
    if not isinstance(raw["candidate_duration_ms"], int) or raw["candidate_duration_ms"] <= 0:
        raise ValidationError(f"{location}: candidate_duration_ms 非法")
    if raw["similarity_at_review"] is not None and not isinstance(
        raw["similarity_at_review"], (int, float)
    ):
        raise ValidationError(f"{location}: similarity_at_review 非法")
    if not isinstance(raw["tool_version"], str) or not raw["tool_version"]:
        raise ValidationError(f"{location}: tool_version 缺失")
    fingerprint = raw.get("candidate_fingerprint")
    if fingerprint is not None and (
        not isinstance(fingerprint, str) or not HASH_RE.match(fingerprint)
    ):
        raise ValidationError(f"{location}: candidate_fingerprint 非法")
    return raw


def read_labels(path: str | Path, *, allow_empty_reviewer: bool = False) -> list[dict]:
    target = Path(path)
    if not target.exists():
        return []
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"无法读取标签文件 {target}: {exc}") from None
    events = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        import json

        try:
            raw = json.loads(line)
        except ValueError:
            raise ValidationError(f"{target}:{lineno}: 不是合法 JSON") from None
        events.append(
            _validate_event(raw, f"{target}:{lineno}", allow_empty_reviewer=allow_empty_reviewer)
        )
    return events


def _snapshot_bytes(events: list[dict]) -> str:
    import json

    return "".join(
        json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        for event in events
    )


def write_labels(path: str | Path, events: list[dict]) -> None:
    target = Path(path)
    validated = [_validate_event(event, f"{target}:{index}") for index, event in enumerate(events, 1)]
    atomic_write_text(target, _snapshot_bytes(validated))


def append_label(path: str | Path, record: dict) -> None:
    target = Path(path)
    events = read_labels(target)
    _validate_event(record, str(target))
    latest = None
    for event in events:
        if event["candidate_id"] == record["candidate_id"]:
            stamp = _parse_time(event["reviewed_at"])
            if latest is None or stamp > latest:
                latest = stamp
    if latest is not None:
        current = _parse_time(record["reviewed_at"])
        if current <= latest:
            bumped = latest + timedelta(microseconds=1)
            max_allowed = datetime.now(timezone.utc) + timedelta(minutes=5)
            if bumped > max_allowed:
                bumped = latest
            record = dict(record)
            record["reviewed_at"] = bumped.isoformat()
    events.append(record)
    write_labels(target, events)


def effective_labels(events: list[dict]) -> dict[str, dict]:
    effective: dict[str, dict] = {}
    for event in events:
        current = effective.get(event["candidate_id"])
        if current is None or _parse_time(event["reviewed_at"]) >= _parse_time(current["reviewed_at"]):
            effective[event["candidate_id"]] = event
    return effective


def import_labels(
    input_path: str | Path,
    labels_path: str | Path,
    *,
    candidates: list[dict] | None = None,
    reviewer: str = "local",
    dry_run: bool = False,
) -> dict:
    if not dry_run:
        try:
            same = Path(input_path).expanduser().resolve() == Path(labels_path).expanduser().resolve()
        except OSError:
            same = False
        if same:
            raise ValidationError("--input 不能与 --labels 是同一个文件")
    imported = read_labels(input_path, allow_empty_reviewer=True)
    if candidates is not None:
        known = {row["candidate_id"] for row in candidates}
        unknown = [event["candidate_id"] for event in imported if event["candidate_id"] not in known]
        if unknown:
            raise ValidationError(f"导入标签引用未知候选: {sorted(set(unknown))[:5]}")
    normalized = []
    for event in imported:
        copy = dict(event)
        if not str(copy.get("reviewer") or "").strip():
            copy["reviewer"] = reviewer
        normalized.append(_validate_event(copy, f"{input_path}:import"))
    if dry_run:
        existing = read_labels(labels_path)
        merged = existing + normalized
        return {
            "imported": len(normalized),
            "existing": len(existing),
            "written": 0,
            "dry_run": True,
        }
    with LabelsLock(labels_path):
        existing = read_labels(labels_path)
        merged = existing + normalized
        write_labels(labels_path, merged)
    return {
        "imported": len(normalized),
        "existing": len(existing),
        "written": len(merged),
        "dry_run": False,
    }


def labels_stats(
    labels_path: str | Path,
    *,
    candidates: list[dict] | None = None,
) -> dict:
    events = read_labels(labels_path)
    state = effective_labels(events)
    stats = {
        "candidates": len(candidates) if candidates is not None else len(state),
        "reviewed": 0,
        "accept": 0,
        "reject": 0,
        "unsure": 0,
        "unreviewed": 0,
        "stale": 0,
        "unknown": 0,
    }
    if candidates is None:
        for event in state.values():
            stats["reviewed"] += 1
            stats[event["decision"]] += 1
        return stats
    by_id = {row["candidate_id"]: row for row in candidates}
    for candidate_id, event in state.items():
        candidate = by_id.get(candidate_id)
        if candidate is None:
            stats["unknown"] += 1
            continue
        if candidate_is_stale(candidate, event):
            stats["stale"] += 1
            continue
        stats["reviewed"] += 1
        stats[event["decision"]] += 1
    stats["unreviewed"] = max(0, len(candidates) - stats["reviewed"])
    return stats


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        try:
            ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - conservative: treat as alive
        return True


class LabelsLock:
    """Single-writer lock using atomic create of <labels>.lock with PID."""

    def __init__(self, labels_path: str | Path):
        self.labels_path = Path(labels_path)
        self.path = self.labels_path.with_name(self.labels_path.name + ".lock")
        self.owned = False

    def __enter__(self):
        self.labels_path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                try:
                    pid = int(self.path.read_text(encoding="utf-8").strip() or 0)
                except (OSError, ValueError):
                    pid = 0
                if _pid_alive(pid):
                    raise ServiceConflictError(
                        f"标签文件已被另一个复核服务占用: {self.path}"
                    ) from None
                try:
                    self.path.unlink()
                except OSError:
                    pass
                continue
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
            self.owned = True
            return self
        raise ServiceConflictError(f"无法获取标签锁: {self.path}")

    def __exit__(self, exc_type, exc, tb):
        if self.owned:
            try:
                self.path.unlink()
            except OSError:
                pass
        return False
