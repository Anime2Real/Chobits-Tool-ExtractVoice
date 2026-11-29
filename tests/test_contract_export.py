from __future__ import annotations

import json
from array import array

import pytest

from extractvoice.candidate import write_candidates
from extractvoice.check import validate_workspace
from extractvoice.dataset import export_accepts
from extractvoice.errors import ValidationError
from extractvoice.jsonio import read_json, sha256_file, write_json
from extractvoice.labelstore import make_label, write_labels
from extractvoice.paths import Workspace
from extractvoice.wavio import write_mono16
from extractvoice.workspace import init_workspace


def setup(tmp_path):
    ws = Workspace(tmp_path / "导出 工作区")
    init_workspace(ws, name="demo")
    rows = []
    for index, name in enumerate(("c1", "c2", "c3")):
        clip = ws.contract_clips_dir / f"{name}.wav"
        write_mono16(clip, 16000, array("h", [1000 + index] * 16000))
        rows.append(
            {
                "schema_version": 1,
                "candidate_id": name,
                "audio_path": ws.relative(clip),
                "source": "ep01",
                "start_ms": index * 1000,
                "end_ms": (index + 1) * 1000,
                "duration_ms": 1000,
                "transcript": f"台词{index}",
                "language": "ja",
                "clip_sha256": sha256_file(clip),
                "source_sha256": "a" * 64,
                "similarity": 0.7,
                "reference_id": "ref1",
                "score_kind": "ranking_only",
                "created_at": "2026-11-29T00:00:00+00:00",
                "tool_version": "0.1.0",
            }
        )
    write_candidates(ws.contract_candidates_dir / "candidates.jsonl", rows)
    return ws, rows


def label(ws, candidates, decisions):
    events = []
    for row, decision in zip(candidates, decisions):
        if decision is None:
            continue
        events.append(make_label(row, decision))
    write_labels(ws.labels_file, events)


def test_export_only_accept_and_writes_documented_files(tmp_path):
    ws, rows = setup(tmp_path)
    label(ws, rows, ["accept", "reject", None])
    out = ws.exports_dir / "run-01"

    summary = export_accepts(
        ws,
        candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
        labels_path=ws.labels_file,
        out_dir=out,
    )

    assert summary["counts"] == {"candidates": 3, "accept": 1, "exported": 1, "skipped": 2}
    assert (out / "wavs" / "c1.wav").is_file()
    assert not (out / "wavs" / "c2.wav").exists()
    metadata = (out / "metadata.csv").read_text(encoding="utf-8").splitlines()
    assert metadata[0] == "file|text|language|duration_ms|source"
    assert metadata[1] == "wavs/c1.wav|台词0|ja|1000|ep01"
    manifest = [json.loads(line) for line in (out / "manifest.jsonl").read_text(encoding="utf-8").splitlines()]
    assert manifest[0]["candidate_id"] == "c1"
    assert manifest[0]["label"]["decision"] == "accept"
    assert manifest[0]["output_sha256"] == sha256_file(out / "wavs" / "c1.wav")
    export = read_json(out / "export.json")
    assert export["counts"]["exported"] == 1
    assert export["options"]["allow_empty_text"] is False
    assert len(export["candidates_sha256"]) == 64


def test_export_refuses_stale_labels_and_no_accept(tmp_path):
    ws, rows = setup(tmp_path)
    stale = dict(rows[0], clip_sha256="b" * 64)
    write_labels(ws.labels_file, [make_label(stale, "accept")])
    with pytest.raises(ValidationError, match="stale|过期"):
        export_accepts(
            ws,
            candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
            labels_path=ws.labels_file,
            out_dir=ws.exports_dir / "x",
        )
    assert not (ws.exports_dir / "x").exists()

    label(ws, rows, ["reject", "unsure", None])
    with pytest.raises(ValidationError, match="accept"):
        export_accepts(
            ws,
            candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
            labels_path=ws.labels_file,
            out_dir=ws.exports_dir / "y",
        )


def test_export_empty_text_pipe_and_dry_run(tmp_path):
    ws, rows = setup(tmp_path)
    rows[0]["transcript"] = ""
    write_candidates(ws.contract_candidates_dir / "candidates.jsonl", rows)
    label(ws, rows, ["accept", None, None])
    with pytest.raises(ValidationError, match="空文本"):
        export_accepts(
            ws,
            candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
            labels_path=ws.labels_file,
            out_dir=ws.exports_dir / "empty",
        )
    summary = export_accepts(
        ws,
        candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
        labels_path=ws.labels_file,
        out_dir=ws.exports_dir / "empty",
        allow_empty_text=True,
        dry_run=True,
    )
    assert summary["counts"]["exported"] == 1
    assert not (ws.exports_dir / "empty").exists()

    rows[0]["transcript"] = "a|b"
    write_candidates(ws.contract_candidates_dir / "candidates.jsonl", rows)
    label(ws, rows, ["accept", None, None])
    with pytest.raises(ValidationError, match="\\|"):
        export_accepts(
            ws,
            candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
            labels_path=ws.labels_file,
            out_dir=ws.exports_dir / "pipe",
        )


def test_export_refuses_unknown_output_files_even_with_force(tmp_path):
    ws, rows = setup(tmp_path)
    label(ws, rows, ["accept", None, None])
    out = ws.exports_dir / "run"
    out.mkdir(parents=True)
    (out / "mine.txt").write_text("user", encoding="utf-8")
    with pytest.raises(ValidationError, match="未知|非空"):
        export_accepts(
            ws,
            candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
            labels_path=ws.labels_file,
            out_dir=out,
            force=True,
        )
    assert (out / "mine.txt").read_text(encoding="utf-8") == "user"


def test_validate_clean_and_corrupt_workspace(tmp_path):
    ws, rows = setup(tmp_path)
    label(ws, rows, ["accept", None, None])
    export_accepts(
        ws,
        candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
        labels_path=ws.labels_file,
        out_dir=ws.exports_dir / "run",
    )

    report = validate_workspace(ws, export_dir=ws.exports_dir / "run")
    assert report["errors"] == []
    assert report["ok"] is True
    assert report["counts"]["candidates"] == 3

    (ws.root / rows[0]["audio_path"]).unlink()
    broken = validate_workspace(ws, export_dir=ws.exports_dir / "run")
    assert broken["ok"] is False
    assert any("c1" in error or "WAV" in error for error in broken["errors"])

    write_json(ws.project_file, {"schema_version": 99})
    bad_project = validate_workspace(ws)
    assert bad_project["ok"] is False
    assert any("project" in error for error in bad_project["errors"])


def test_force_reexport_removes_old_generated_wavs(tmp_path):
    ws, rows = setup(tmp_path)
    label(ws, rows, ["accept", "accept", None])
    out = ws.exports_dir / "run"
    export_accepts(
        ws,
        candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
        labels_path=ws.labels_file,
        out_dir=out,
    )
    assert (out / "wavs" / "c1.wav").is_file()
    assert (out / "wavs" / "c2.wav").is_file()

    label(ws, rows, ["accept", "reject", None])
    export_accepts(
        ws,
        candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
        labels_path=ws.labels_file,
        out_dir=out,
        force=True,
    )
    assert (out / "wavs" / "c1.wav").is_file()
    assert not (out / "wavs" / "c2.wav").exists()


def test_force_does_not_delete_outside_wavs_from_forged_manifest(tmp_path):
    ws, rows = setup(tmp_path)
    label(ws, rows, ["accept", None, None])
    out = ws.exports_dir / "run"
    export_accepts(
        ws,
        candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
        labels_path=ws.labels_file,
        out_dir=out,
    )
    victim = ws.exports_dir / "victim.txt"
    victim.write_text("outside", encoding="utf-8")
    manifest = out / "manifest.jsonl"
    forged = json.loads(manifest.read_text(encoding="utf-8").splitlines()[0])
    forged["output_path"] = "../victim.txt"
    manifest.write_text(json.dumps(forged, ensure_ascii=False) + "\n", encoding="utf-8")

    export_accepts(
        ws,
        candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
        labels_path=ws.labels_file,
        out_dir=out,
        force=True,
    )
    assert victim.read_text(encoding="utf-8") == "outside"


def test_export_rejects_stale_label_after_transcript_change(tmp_path):
    ws, rows = setup(tmp_path)
    label(ws, rows, ["accept", None, None])
    changed = dict(rows[0], transcript="changed transcript")
    write_candidates(ws.contract_candidates_dir / "candidates.jsonl", [changed, rows[1], rows[2]])
    with pytest.raises(ValidationError, match="stale|过期"):
        export_accepts(
            ws,
            candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
            labels_path=ws.labels_file,
            out_dir=ws.exports_dir / "stale",
        )


def test_force_reexport_handles_case_only_manifest_paths(tmp_path):
    ws, rows = setup(tmp_path)
    label(ws, rows, ["accept", None, None])
    out = ws.exports_dir / "run"
    export_accepts(
        ws,
        candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
        labels_path=ws.labels_file,
        out_dir=out,
    )
    manifest = out / "manifest.jsonl"
    row = json.loads(manifest.read_text(encoding="utf-8").splitlines()[0])
    row["output_path"] = "wavs/C1.WAV"
    manifest.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")

    export_accepts(
        ws,
        candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
        labels_path=ws.labels_file,
        out_dir=out,
        force=True,
    )
    assert (out / "wavs" / "c1.wav").is_file()


def test_export_rejects_pipe_or_newline_in_metadata_fields(tmp_path):
    for field, value in (("source", "a|b"), ("language", "ja\nx")):
        ws, rows = setup(tmp_path / field)
        changed = dict(rows[0], **{field: value})
        write_candidates(ws.contract_candidates_dir / "candidates.jsonl", [changed, rows[1], rows[2]])
        write_labels(ws.labels_file, [make_label(changed, "accept")])
        with pytest.raises(ValidationError):
            export_accepts(
                ws,
                candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
                labels_path=ws.labels_file,
                out_dir=ws.exports_dir / "bad",
            )


def test_export_rejects_modified_candidate_wav(tmp_path):
    ws, rows = setup(tmp_path)
    label(ws, rows, ["accept", None, None])
    write_mono16(ws.root / rows[0]["audio_path"], 16000, array("h", [999] * 16000))
    with pytest.raises(ValidationError):
        export_accepts(
            ws,
            candidates_path=ws.contract_candidates_dir / "candidates.jsonl",
            labels_path=ws.labels_file,
            out_dir=ws.exports_dir / "modified",
        )
