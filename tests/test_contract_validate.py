from __future__ import annotations

import json
from array import array

import pytest

from extractvoice.candidate import write_candidates
from extractvoice.check import validate_workspace
from extractvoice.dataset import export_accepts
from extractvoice.jsonio import read_json, sha256_file, write_json
from extractvoice.labelstore import make_label, write_labels
from extractvoice.paths import Workspace
from extractvoice.wavio import write_mono16
from extractvoice.workspace import init_workspace


def setup_export(tmp_path):
    ws = Workspace(tmp_path / "validate 工作区")
    init_workspace(ws)
    clip = ws.contract_clips_dir / "c1.wav"
    write_mono16(clip, 16000, array("h", [1000] * 16000))
    row = {
        "schema_version": 1,
        "candidate_id": "c1",
        "audio_path": ws.relative(clip),
        "source": "ep01",
        "start_ms": 0,
        "end_ms": 1000,
        "duration_ms": 1000,
        "transcript": "台词",
        "language": "ja",
        "clip_sha256": sha256_file(clip),
        "source_sha256": "a" * 64,
        "similarity": None,
        "reference_id": None,
        "score_kind": None,
        "created_at": "2026-11-29T00:00:00+00:00",
        "tool_version": "0.1.0",
    }
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, [row])
    write_labels(ws.labels_file, [make_label(row, "accept")])
    out = ws.exports_dir / "run"
    export_accepts(ws, candidates_path=candidates, labels_path=ws.labels_file, out_dir=out)
    return ws, candidates, out


def test_validate_rejects_forged_manifest_fields(tmp_path):
    ws, candidates, out = setup_export(tmp_path)
    manifest = out / "manifest.jsonl"
    baseline = json.loads(manifest.read_text(encoding="utf-8").splitlines()[0])

    for field, value in (
        ("decision", "reject"),
        ("clip_sha256", "b" * 64),
        ("output_sha256", "c" * 64),
        ("output_path", "../outside.wav"),
        ("output_path", "wavs/../outside.wav"),
    ):
        forged = dict(baseline)
        if field == "decision":
            forged["label"] = dict(forged["label"], decision=value)
        else:
            forged[field] = value
        manifest.write_text(json.dumps(forged, ensure_ascii=False) + "\n", encoding="utf-8")
        report = validate_workspace(ws, export_dir=out)
        assert report["ok"] is False, field

    manifest.write_text(
        json.dumps(baseline, ensure_ascii=False) + "\n" + json.dumps(baseline, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    assert validate_workspace(ws, export_dir=out)["ok"] is False


def test_validate_rejects_metadata_mismatches(tmp_path):
    ws, candidates, out = setup_export(tmp_path)
    metadata = out / "metadata.csv"
    baseline = metadata.read_text(encoding="utf-8")
    for replacement in (
        "wavs/c1.wav|changed|ja|1000|ep01",
        "wavs/c1.wav|台词|en|1000|ep01",
        "wavs/c1.wav|台词|ja|999|ep01",
        "wavs/c1.wav|台词|ja|1000|other",
    ):
        metadata.write_text(
            "file|text|language|duration_ms|source\n" + replacement + "\n",
            encoding="utf-8",
        )
        assert validate_workspace(ws, export_dir=out)["ok"] is False, replacement
    metadata.write_text(baseline, encoding="utf-8")
    assert validate_workspace(ws, export_dir=out)["ok"] is True


def test_validate_reports_bad_encoding_and_non_dict_manifest(tmp_path):
    ws, candidates, out = setup_export(tmp_path)
    candidates.write_bytes(b"\xff\xfe\x00")
    report = validate_workspace(ws, export_dir=out)
    assert report["ok"] is False
    assert report["errors"]

    ws2, candidates2, out2 = setup_export(tmp_path / "second")
    (out2 / "manifest.jsonl").write_text("[]\n", encoding="utf-8")
    report2 = validate_workspace(ws2, export_dir=out2)
    assert report2["ok"] is False
    assert report2["errors"]


def test_validate_flags_ghost_labels_when_candidates_empty(tmp_path):
    ws = Workspace(tmp_path / "empty")
    init_workspace(ws)
    ws.contract_candidates_dir.mkdir(parents=True, exist_ok=True)
    (ws.contract_candidates_dir / "candidates.jsonl").write_text("", encoding="utf-8")
    row = {
        "schema_version": 1,
        "candidate_id": "ghost",
        "audio_path": "work/candidates/clips/ghost.wav",
        "source": "ep",
        "start_ms": 0,
        "end_ms": 1000,
        "duration_ms": 1000,
        "transcript": "x",
        "language": "ja",
        "clip_sha256": "a" * 64,
        "source_sha256": "a" * 64,
        "similarity": None,
        "reference_id": None,
        "score_kind": None,
        "created_at": "2026-11-29T00:00:00+00:00",
        "tool_version": "0.1.0",
    }
    write_labels(ws.labels_file, [make_label(row, "accept")])
    report = validate_workspace(ws)
    assert any("未知" in warning for warning in report["warnings"])


def test_validate_checks_export_wav_duration(tmp_path):
    ws, candidates, out = setup_export(tmp_path)
    wav = out / "wavs" / "c1.wav"
    write_mono16(wav, 16000, array("h", [1000] * 4000))
    report = validate_workspace(ws, export_dir=out)
    assert report["ok"] is False
    assert any("时长" in error or "哈希" in error for error in report["errors"])


def test_validate_cross_checks_manifest_and_metadata_against_candidate(tmp_path):
    ws, candidates, out = setup_export(tmp_path)
    manifest_path = out / "manifest.jsonl"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8").splitlines()[0])
    manifest["transcript"] = "coordinated change"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False) + "\n", encoding="utf-8")
    metadata = out / "metadata.csv"
    metadata.write_text(
        "file|text|language|duration_ms|source\nwavs/c1.wav|coordinated change|ja|1000|ep01\n",
        encoding="utf-8",
    )
    report = validate_workspace(ws, export_dir=out)
    assert report["ok"] is False
    assert any("transcript" in error or "text" in error for error in report["errors"])


def test_validate_cross_checks_effective_accept_label_and_candidate_id(tmp_path):
    ws, candidates, out = setup_export(tmp_path)
    candidate_rows = [
        json.loads(line) for line in candidates.read_text(encoding="utf-8").splitlines()
    ]
    write_labels(ws.labels_file, [make_label(candidate_rows[0], "reject")])
    export = read_json(out / "export.json")
    export["labels_sha256"] = sha256_file(ws.labels_file)
    write_json(out / "export.json", export)
    report = validate_workspace(ws, export_dir=out)
    assert report["ok"] is False
    assert any("label" in error or "accept" in error for error in report["errors"])

    ws2, candidates2, out2 = setup_export(tmp_path / "second")
    manifest_path = out2 / "manifest.jsonl"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8").splitlines()[0])
    manifest["candidate_id"] = "ghost"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False) + "\n", encoding="utf-8")
    report2 = validate_workspace(ws2, export_dir=out2)
    assert report2["ok"] is False
    assert any("candidate" in error for error in report2["errors"])
