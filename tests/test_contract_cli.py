from __future__ import annotations

import json
from array import array

import pytest

from extractvoice import cli
from extractvoice.candidate import write_candidates
from extractvoice.jsonio import read_json, sha256_file, write_json
from extractvoice.labelstore import LabelsLock, make_label, write_labels
from extractvoice.paths import Workspace
from extractvoice.wavio import write_mono16
from extractvoice.workspace import init_workspace


def setup_workspace(tmp_path):
    ws = Workspace(tmp_path / "命令行 工作区")
    init_workspace(ws, name="demo")
    return ws


def make_candidate_row(ws, cid, constant=1000, transcript="台词"):
    clip = ws.contract_clips_dir / f"{cid}.wav"
    write_mono16(clip, 16000, array("h", [constant] * 16000))
    return {
        "schema_version": 1,
        "candidate_id": cid,
        "audio_path": ws.relative(clip),
        "source": "ep01",
        "start_ms": 0,
        "end_ms": 1000,
        "duration_ms": 1000,
        "transcript": transcript,
        "language": "ja",
        "clip_sha256": sha256_file(clip),
        "source_sha256": "a" * 64,
        "similarity": None,
        "reference_id": None,
        "score_kind": None,
        "created_at": "2026-11-29T00:00:00+00:00",
        "tool_version": "0.1.0",
    }


def test_version_and_help_contract(capsys):
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "extractvoice 0.1.0"

    with pytest.raises(SystemExit) as caught:
        cli.main(["--help"])
    assert caught.value.code == 0
    out = capsys.readouterr().out
    for command in (
        "doctor",
        "init",
        "extract",
        "separate",
        "transcribe",
        "segment",
        "score",
        "review",
        "review-html",
        "labels",
        "export",
        "validate",
    ):
        assert command in out


def test_doctor_json_works_after_command_and_does_not_create(tmp_path, capsys):
    root = tmp_path / "未创建 根"
    assert cli.main(["doctor", "--workspace", str(root), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["workspace"] == str(root.resolve())
    assert not root.exists()
    assert set(report["extras"]) == {"media", "asr", "separate", "speaker"}


def test_init_and_segment_cli(tmp_path, capsys):
    root = tmp_path / "工作区"
    assert cli.main(["init", str(root), "--name", "demo", "--json"]) == 0
    project = json.loads(capsys.readouterr().out)
    assert project["name"] == "demo"

    ws = Workspace(root)
    audio = ws.audio_dir / "第01话.wav"
    write_mono16(audio, 16000, array("h", [1000] * 32000))
    transcript = ws.transcripts_dir / "第01话.json"
    write_json(
        transcript,
        {
            "schema_version": 1,
            "duration_ms": 2000,
            "language": "ja",
            "segments": [{"start_ms": 0, "end_ms": 1000, "text": "テスト"}],
        },
    )
    rc = cli.main(
        [
            "segment",
            "--workspace",
            str(root),
            "--audio",
            str(audio),
            "--transcript",
            str(transcript),
            "--json",
        ]
    )
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["candidates"] == 1
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    assert candidates.is_file()


def test_labels_import_stats_and_export_validate_cli(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    row = make_candidate_row(ws, "c1")
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, [row])
    download = tmp_path / "download.jsonl"
    write_labels(download, [make_label(row, "accept", note="ok")])

    assert cli.main(
        [
            "labels",
            "import",
            "--workspace",
            str(ws.root),
            "--input",
            str(download),
            "--candidates",
            str(candidates),
            "--json",
        ]
    ) == 0
    imported = json.loads(capsys.readouterr().out)
    assert imported["written"] == 1

    assert cli.main(
        ["labels", "stats", "--workspace", str(ws.root), "--candidates", str(candidates), "--json"]
    ) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["accept"] == 1

    out = ws.exports_dir / "run-01"
    assert cli.main(
        [
            "export",
            "--workspace",
            str(ws.root),
            "--candidates",
            str(candidates),
            "--out",
            str(out),
            "--json",
        ]
    ) == 0
    exported = json.loads(capsys.readouterr().out)
    assert exported["counts"]["exported"] == 1
    assert (out / "metadata.csv").is_file()

    assert cli.main(
        ["validate", "--workspace", str(ws.root), "--export", str(out), "--json"]
    ) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    (out / "wavs" / "c1.wav").unlink()
    assert cli.main(
        ["validate", "--workspace", str(ws.root), "--export", str(out), "--json"]
    ) == 4


def test_export_without_accept_returns_four(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    row = make_candidate_row(ws, "c1")
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, [row])
    write_labels(ws.labels_file, [make_label(row, "reject")])
    rc = cli.main(
        [
            "export",
            "--workspace",
            str(ws.root),
            "--candidates",
            str(candidates),
            "--out",
            str(ws.exports_dir / "x"),
        ]
    )
    assert rc == 4
    assert "accept" in capsys.readouterr().err


def test_review_html_cli_and_url_rejection(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    row = make_candidate_row(ws, "c1")
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, [row])
    out = ws.labels_dir / "review.html"
    assert cli.main(
        [
            "review-html",
            "--workspace",
            str(ws.root),
            "--candidates",
            str(candidates),
            "--out",
            str(out),
            "--json",
        ]
    ) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["candidates"] == 1
    html = out.read_text(encoding="utf-8")
    assert "../work/candidates/clips/c1.wav" in html
    assert "http://" not in html

    rc = cli.main(
        [
            "extract",
            "--workspace",
            str(ws.root),
            "--input",
            "https://example.com/a.mkv",
        ]
    )
    assert rc == 2
    assert "URL" in capsys.readouterr().err


def test_extract_missing_extra_returns_three(tmp_path, capsys, monkeypatch):
    ws = setup_workspace(tmp_path)
    source = tmp_path / "local.mkv"
    source.write_bytes(b"x")

    class Missing:
        def __init__(self):
            from extractvoice.errors import MissingExtraError

            raise MissingExtraError("media", "av>=12", "音轨提取")

    monkeypatch.setattr(cli, "AvBackend", Missing)
    rc = cli.main(["extract", "--workspace", str(ws.root), "--input", str(source)])
    assert rc == 3
    assert "media" in capsys.readouterr().err


def test_review_cli_passes_contract_and_json_line(tmp_path, capsys, monkeypatch):
    ws = setup_workspace(tmp_path)
    row = make_candidate_row(ws, "c1")
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, [row])
    seen = {}

    def fake_run(candidates_path, labels_path, **kwargs):
        seen.update(kwargs)
        kwargs["on_ready"]("http://127.0.0.1:1234/", labels_path)

    monkeypatch.setattr(cli, "run_review", fake_run)
    rc = cli.main(
        [
            "review",
            "--workspace",
            str(ws.root),
            "--candidates",
            str(candidates),
            "--json",
            "--no-browser",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["url"] == "http://127.0.0.1:1234/"
    assert seen["open_browser"] is False
    assert seen["port"] == 0


def test_service_conflict_returns_five(tmp_path, capsys, monkeypatch):
    ws = setup_workspace(tmp_path)
    row = make_candidate_row(ws, "c1")
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, [row])

    from extractvoice.errors import ServiceConflictError

    def conflict(*args, **kwargs):
        raise ServiceConflictError("locked")

    monkeypatch.setattr(cli, "run_review", conflict)
    rc = cli.main(
        ["review", "--workspace", str(ws.root), "--candidates", str(candidates)]
    )
    assert rc == 5
    assert "locked" in capsys.readouterr().err


def test_validate_strict_promotes_warnings(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    row = make_candidate_row(ws, "c1")
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, [row])
    unknown = dict(row, candidate_id="unknown")
    write_labels(ws.labels_file, [make_label(unknown, "accept")])
    assert cli.main(
        ["validate", "--workspace", str(ws.root), "--strict", "--json"]
    ) == 4
    report = json.loads(capsys.readouterr().out)
    assert report["warnings"]


def test_labels_import_lock_conflict_returns_five(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    row = make_candidate_row(ws, "c1")
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, [row])
    write_labels(ws.labels_file, [])
    source = tmp_path / "in.jsonl"
    write_labels(source, [make_label(row, "accept")])

    with LabelsLock(ws.labels_file):
        rc = cli.main(
            [
                "labels",
                "import",
                "--workspace",
                str(ws.root),
                "--input",
                str(source),
                "--labels",
                str(ws.labels_file),
            ]
        )
    assert rc == 5
    assert "占用" in capsys.readouterr().err


def test_score_without_reference_exits_four(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    row = make_candidate_row(ws, "c1")
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, [row])
    rc = cli.main(
        [
            "score",
            "--workspace",
            str(ws.root),
            "--candidates",
            str(candidates),
            "--model-dir",
            str(ws.models_dir / "missing"),
        ]
    )
    assert rc == 4
    assert "reference" in capsys.readouterr().err


def test_extract_rejects_bad_channels_before_extra(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    source = tmp_path / "x.mkv"
    source.write_bytes(b"x")
    rc = cli.main(
        ["extract", "--workspace", str(ws.root), "--input", str(source), "--channels", "3"]
    )
    assert rc == 2
    assert "channels" in capsys.readouterr().err


def test_labels_stats_with_bad_reviewed_at_returns_four(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    row = make_candidate_row(ws, "c1")
    record = make_label(row, "accept")
    record["reviewed_at"] = 123
    ws.labels_file.parent.mkdir(parents=True, exist_ok=True)
    import json as _json

    ws.labels_file.write_text(_json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    rc = cli.main(["labels", "stats", "--workspace", str(ws.root)])
    assert rc == 4
    assert "reviewed_at" in capsys.readouterr().err


def test_validate_bad_project_returns_four(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    ws.project_file.write_text("{bad", encoding="utf-8")
    rc = cli.main(["validate", "--workspace", str(ws.root), "--json"])
    assert rc == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["errors"]


def test_labels_stats_invalid_utf8_returns_four(tmp_path, capsys):
    ws = setup_workspace(tmp_path)
    ws.labels_file.parent.mkdir(parents=True, exist_ok=True)
    ws.labels_file.write_bytes(b"\xff\xfe")
    assert cli.main(["labels", "stats", "--workspace", str(ws.root)]) == 4
    assert capsys.readouterr().err
