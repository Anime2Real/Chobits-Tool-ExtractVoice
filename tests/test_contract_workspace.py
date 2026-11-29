from __future__ import annotations

import json
from pathlib import Path

import pytest

from extractvoice.errors import (
    ExtractionError,
    MissingExtraError,
    ServiceConflictError,
    UsageError,
    ValidationError,
)
from extractvoice.paths import Workspace
from extractvoice.workspace import collect_doctor, init_workspace, portable_name, read_project


def test_error_exit_codes():
    assert UsageError.exit_code == 2
    assert ExtractionError.exit_code == 1
    assert MissingExtraError.exit_code == 3
    assert ValidationError.exit_code == 4
    assert ServiceConflictError.exit_code == 5


def test_portable_name_keeps_chinese_and_filters_windows_chars():
    assert portable_name("第01话 前篇") == "第01话 前篇"
    assert portable_name('a<b>c:d"e/f\\g|h?i*j') == "a_b_c_d_e_f_g_h_i_j"
    assert portable_name("name.") == "name"
    assert portable_name("  ") == "item"
    assert portable_name("CON") == "_CON"
    long_name = portable_name("a" * 200)
    assert len(long_name) <= 120
    assert long_name != "a" * 200


def test_init_creates_documented_layout_without_overwriting(tmp_path):
    root = tmp_path / "中文 工作区"
    project = init_workspace(root, name="demo", language="ja")

    assert project["schema_version"] == 1
    assert project["name"] == "demo"
    assert project["language"] == "ja"
    assert project["layout_version"] == 1
    assert read_project(Workspace(root)) == project
    for relative in (
        "media",
        "models",
        "logs",
        "work/audio",
        "work/stems",
        "work/transcripts",
        "work/candidates/clips",
        "labels",
        "exports",
    ):
        assert (root / relative).is_dir(), relative
    gitignore = (root / ".gitignore").read_text(encoding="utf-8")
    for pattern in ("media/", "models/", "work/", "labels/", "exports/", "*.wav", "*.jsonl"):
        assert pattern in gitignore

    (root / "media" / "mine.bin").write_bytes(b"user")
    with pytest.raises(ValidationError):
        init_workspace(root)
    init_workspace(root, force=True)
    assert (root / "media" / "mine.bin").read_bytes() == b"user"


def test_doctor_is_read_only_and_reports_extras(tmp_path, capsys):
    root = tmp_path / "未创建 工作区"
    report = collect_doctor(Workspace(root))

    assert not root.exists()
    assert report["python"].count(".") >= 1
    assert set(report["extras"]) == {"media", "asr", "separate", "speaker"}
    assert "ffmpeg" in report
    assert "ffprobe" in report
    assert isinstance(report["warnings"], list)
    assert report["workspace"] == str(root.resolve())
    assert "writable" in report


def test_init_force_repairs_corrupt_project_json(tmp_path):
    root = tmp_path / "broken"
    init_workspace(root)
    (root / "project.json").write_text("{not-json", encoding="utf-8")
    project = init_workspace(root, force=True)
    assert project["schema_version"] == 1
    assert json.loads((root / "project.json").read_text(encoding="utf-8"))["name"] == "broken"
