"""Portable names, path containment, and the documented workspace layout."""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from pathlib import Path

from .errors import UsageError, ValidationError

WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
WINDOWS_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def portable_name(value: str, fallback: str = "item", max_length: int = 120) -> str:
    """Sanitize a file/candidate name while keeping Chinese and spaces."""
    text = unicodedata.normalize("NFC", str(value)).strip()
    text = WINDOWS_ILLEGAL.sub("_", text).strip(" .")
    if not text or text in (".", ".."):
        text = fallback
    if text.split(".", 1)[0].upper() in WINDOWS_RESERVED:
        text = "_" + text
    if len(text) > max_length:
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
        text = text[: max_length - 9] + "-" + digest
    return text


def name_key(value: str) -> str:
    """Case/NFC-insensitive key for generated names and IDs."""
    return os.path.normcase(unicodedata.normalize("NFC", str(value)))


def path_key(value: str | Path) -> str:
    """Case/NFC-insensitive key for Windows path collision checks."""
    return name_key(str(Path(value).expanduser().resolve()))


def ensure_not_protected(target: str | Path, protected, action: str = "写入") -> None:
    key = path_key(target)
    for item in protected:
        if item is not None and key == path_key(item):
            raise ValidationError(f"{action}不能覆盖受保护文件: {target}")


def validate_output_path(
    workspace: "Workspace",
    target: str | Path,
    suffixes: set[str],
    label: str = "输出",
) -> Path:
    path = Path(target)
    if path.suffix.lower() not in suffixes:
        allowed = ", ".join(sorted(suffixes))
        raise ValidationError(f"{label} 必须使用 {allowed} 扩展名: {path}")
    resolved = path.expanduser().resolve()
    protected_dirs = (
        workspace.media_dir,
        workspace.models_dir,
        workspace.audio_dir,
        workspace.contract_clips_dir,
    )
    for directory in protected_dirs:
        if resolved.is_relative_to(directory.resolve()):
            raise ValidationError(f"{label} 不能写入受保护的媒体目录: {resolved}")
    return resolved


def resolve_within(base: str | Path, relative: str | Path) -> Path:
    """Resolve a relative path and guarantee it stays inside base."""
    text = str(relative)
    if Path(text).is_absolute() or text.startswith(("/", "\\")):
        raise UsageError(f"只接受相对路径: {text!r}")
    base_path = Path(base).resolve()
    candidate = (base_path / text).resolve()
    if not candidate.is_relative_to(base_path):
        raise UsageError(f"路径越界: {text!r}")
    return candidate


class Workspace:
    """Documented workspace layout rooted at a user-selected directory."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()

    @property
    def project_file(self) -> Path:
        return self.root / "project.json"

    @property
    def workspace_gitignore(self) -> Path:
        return self.root / ".gitignore"

    @property
    def work_dir(self) -> Path:
        return self.root / "work"

    @property
    def media_dir(self) -> Path:
        return self.root / "media"

    @property
    def models_dir(self) -> Path:
        return self.root / "models"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def audio_dir(self) -> Path:
        return self.work_dir / "audio"

    @property
    def stems_dir(self) -> Path:
        return self.work_dir / "stems"

    @property
    def transcripts_dir(self) -> Path:
        return self.work_dir / "transcripts"

    @property
    def contract_candidates_dir(self) -> Path:
        return self.work_dir / "candidates"

    @property
    def contract_clips_dir(self) -> Path:
        return self.contract_candidates_dir / "clips"

    @property
    def labels_dir(self) -> Path:
        return self.root / "labels"

    @property
    def labels_file(self) -> Path:
        return self.labels_dir / "labels.jsonl"

    @property
    def exports_dir(self) -> Path:
        return self.root / "exports"

    def relative(self, path: str | Path) -> str:
        resolved = Path(path).resolve()
        try:
            return resolved.relative_to(self.root).as_posix()
        except ValueError:
            raise UsageError(f"路径不在工作区内: {path}") from None
