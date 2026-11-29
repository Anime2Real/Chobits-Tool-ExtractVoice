from __future__ import annotations

import json
from datetime import datetime

import pytest

from extractvoice.errors import DataError
from extractvoice.jsonio import atomic_write_text, read_json, sha256_file, utc_now, write_json


def test_atomic_json_roundtrip_keeps_unicode_and_parent_dirs(tmp_path):
    target = tmp_path / "中文 目录" / "manifest.json"
    payload = {"note": "丝茉茉", "items": [1, 2], "ok": True}

    write_json(target, payload)

    assert json.loads(target.read_text(encoding="utf-8")) == payload
    assert "丝茉茉" in target.read_text(encoding="utf-8")
    assert not list(target.parent.glob(".tmp-*"))


def test_atomic_write_failure_leaves_no_temp_file(tmp_path):
    directory = tmp_path / "out"
    directory.mkdir()
    blocker = directory / "file.txt"
    blocker.write_text("x", encoding="utf-8")

    with pytest.raises(OSError):
        atomic_write_text(blocker / "child.txt", "data")

    assert not list(directory.glob(".tmp-*"))


def test_read_json_reports_path_for_invalid_json(tmp_path):
    target = tmp_path / "bad.json"
    target.write_text("{nope", encoding="utf-8")

    with pytest.raises(DataError, match="bad.json"):
        read_json(target)


def test_sha256_file_matches_known_digest(tmp_path):
    target = tmp_path / "payload.bin"
    target.write_bytes(b"abc")

    assert sha256_file(target) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_utc_now_is_iso8601_utc():
    value = utc_now()
    parsed = datetime.fromisoformat(value)
    assert parsed.tzinfo is not None
    assert parsed.utcoffset().total_seconds() == 0


def test_atomic_write_retries_windows_permission_errors(tmp_path, monkeypatch):
    import os as os_module

    import extractvoice.jsonio as jsonio

    real_replace = os_module.replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(13, "locked", str(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(jsonio.os, "replace", flaky_replace)
    target = tmp_path / "retry.json"
    jsonio.atomic_write_text(target, "ok")

    assert calls["n"] == 3
    assert target.read_text(encoding="utf-8") == "ok"
    assert not list(tmp_path.glob(".tmp-*"))
