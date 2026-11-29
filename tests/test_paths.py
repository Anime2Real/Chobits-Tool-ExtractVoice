from __future__ import annotations

import pytest

from extractvoice.errors import UsageError
from extractvoice.paths import Workspace, name_key, path_key, portable_name, resolve_within


def test_portable_name_keeps_chinese_and_filters_windows_chars():
    assert portable_name("第01话 前篇") == "第01话 前篇"
    assert portable_name('a<b>c:d"e/f\\g|h?i*j') == "a_b_c_d_e_f_g_h_i_j"
    assert portable_name("name.") == "name"
    assert portable_name("  ") == "item"
    assert portable_name("CON") == "_CON"
    long_name = portable_name("a" * 200)
    assert len(long_name) <= 120
    assert long_name != "a" * 200


def test_workspace_uses_documented_layout_and_supports_chinese_root(tmp_path):
    root = tmp_path / "项目 根目录"
    ws = Workspace(root)

    assert ws.root == root.resolve()
    assert ws.audio_dir == ws.root / "work" / "audio"
    assert ws.contract_clips_dir == ws.root / "work" / "candidates" / "clips"
    assert ws.labels_file == ws.root / "labels" / "labels.jsonl"
    assert ws.exports_dir == ws.root / "exports"
    assert ws.relative(ws.exports_dir / "a.wav") == "exports/a.wav"


def test_resolve_within_rejects_escape_and_absolute_paths(tmp_path):
    base = tmp_path / "review"
    base.mkdir()
    inside = base / "clips" / "a.wav"
    inside.parent.mkdir()
    inside.write_bytes(b"x")

    assert resolve_within(base, "clips/a.wav") == inside.resolve()
    with pytest.raises(UsageError):
        resolve_within(base, "../secret.txt")
    with pytest.raises(UsageError):
        resolve_within(base, str(inside.resolve()))


def test_path_and_name_keys_fold_case_and_nfc(tmp_path):
    assert path_key(tmp_path / "A.wav") == path_key(tmp_path / "a.wav")
    assert path_key(tmp_path / "e\u0301.wav") == path_key(tmp_path / "\u00e9.wav")
    assert name_key("Caf\u00e9") == name_key("cafe\u0301")
