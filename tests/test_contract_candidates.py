from __future__ import annotations

import json
from array import array

import pytest

from extractvoice.candidate import (
    candidate_id,
    read_candidates,
    segment_candidates,
    write_candidates,
)
from extractvoice.errors import ValidationError
from extractvoice.jsonio import write_json
from extractvoice.paths import Workspace, name_key
from extractvoice.wavio import read_mono16, write_mono16


def make_audio(path, seconds=10.0):
    write_mono16(path, 16000, array("h", [1000] * int(seconds * 16000)))
    return path


def make_transcript(path, segments, *, duration_ms=10000, language="ja"):
    write_json(
        path,
        {
            "schema_version": 1,
            "source_sha256": "x",
            "duration_ms": duration_ms,
            "language": language,
            "segments": segments,
        },
    )
    return path


def test_candidate_id_is_stable_and_portable():
    assert candidate_id("第01话 前篇", 12340, 15820) == "第01话 前篇-00012340-00015820"
    assert candidate_id('a<b>c:d?', 0, 1) == "a_b_c_d_-00000000-00000001"
    assert candidate_id("src", 0, 1, {"src-00000000-00000001"}) == "src-00000000-00000001-2"


def test_candidates_jsonl_roundtrip_and_validation(tmp_path):
    ws = Workspace(tmp_path)
    clip = ws.contract_clips_dir / "a.wav"
    make_audio(clip, seconds=1.0)
    row = {
        "schema_version": 1,
        "candidate_id": "src-00000000-00001000",
        "audio_path": "work/candidates/clips/a.wav",
        "source": "src",
        "start_ms": 0,
        "end_ms": 1000,
        "duration_ms": 1000,
        "transcript": "テスト",
        "language": "ja",
        "clip_sha256": "0" * 64,
        "source_sha256": "0" * 64,
        "similarity": None,
        "reference_id": None,
        "score_kind": None,
        "created_at": "2026-11-29T00:00:00+00:00",
        "tool_version": "0.1.0",
    }
    path = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(path, [row])
    assert read_candidates(path, workspace=ws) == [row]

    bad = dict(row, duration_ms=999)
    path.write_text(json.dumps(bad, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="duration_ms"):
        read_candidates(path, workspace=ws)

    path.write_text(json.dumps(dict(row, audio_path="/abs/a.wav"), ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="相对"):
        read_candidates(path, workspace=ws)

    path.write_text(
        json.dumps(row, ensure_ascii=False) + "\n" + json.dumps(row, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="重复"):
        read_candidates(path, workspace=ws)


def test_segment_pads_shrinks_overlap_and_writes_clips(tmp_path):
    ws = Workspace(tmp_path / "切分 工作区")
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "第01话.wav", 10.0)
    transcript = make_transcript(
        tmp_path / "t.json",
        [
            {"start_ms": 0, "end_ms": 2000, "text": "あ"},
            {"start_ms": 2100, "end_ms": 3000, "text": "い"},
            {"start_ms": 3000, "end_ms": 4000, "text": "う"},
        ],
    )
    out = ws.contract_candidates_dir / "candidates.jsonl"

    report = segment_candidates(
        ws,
        audio_path=audio,
        transcript_path=transcript,
        out_path=out,
        clips_dir=ws.contract_clips_dir,
        pad_ms=150,
    )

    assert report["counts"]["candidates"] == 3
    rows = read_candidates(out, workspace=ws)
    assert len(rows) == 3
    assert [row["candidate_id"] for row in rows] == [
        "第01话-00000000-00002050",
        "第01话-00002050-00003000",
        "第01话-00003000-00004150",
    ]
    for previous, current in zip(rows, rows[1:]):
        assert previous["end_ms"] <= current["start_ms"]
    for row in rows:
        assert row["audio_path"].startswith("work/candidates/clips/")
        clip = ws.root / row["audio_path"]
        assert clip.is_file()
        rate, samples = read_mono16(clip)
        assert rate == 16000
        assert abs(len(samples) / 16 - row["duration_ms"]) <= 2
        assert row["similarity"] is None
        assert row["score_kind"] is None
        assert len(row["clip_sha256"]) == 64


def test_segment_drops_short_and_splits_long_by_words(tmp_path):
    ws = Workspace(tmp_path)
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "src.wav", 15.0)
    words = [
        {"start_ms": i * 1000, "end_ms": (i + 1) * 1000, "text": f"w{i}"}
        for i in range(12)
    ]
    transcript = make_transcript(
        tmp_path / "t.json",
        [
            {"start_ms": 0, "end_ms": 500, "text": "短"},
            {"start_ms": 1000, "end_ms": 13000, "text": "长句", "words": words},
        ],
        duration_ms=15000,
    )

    report = segment_candidates(
        ws,
        audio_path=audio,
        transcript_path=transcript,
        out_path=ws.contract_candidates_dir / "c.jsonl",
        clips_dir=ws.contract_clips_dir,
        min_ms=800,
        max_ms=10000,
        pad_ms=0,
    )

    rows = read_candidates(ws.contract_candidates_dir / "c.jsonl", workspace=ws)
    assert all(row["duration_ms"] <= 10000 for row in rows)
    assert len(rows) >= 2
    assert report["dropped"]["too_short"] == 1
    assert report["counts"]["candidates"] == len(rows)


def test_segment_drops_long_without_words_and_rejects_bad_timestamps(tmp_path):
    ws = Workspace(tmp_path)
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "src.wav", 15.0)
    transcript = make_transcript(
        tmp_path / "t.json",
        [{"start_ms": 0, "end_ms": 12000, "text": "长"}],
        duration_ms=15000,
    )
    report = segment_candidates(
        ws,
        audio_path=audio,
        transcript_path=transcript,
        out_path=ws.contract_candidates_dir / "c.jsonl",
        clips_dir=ws.contract_clips_dir,
        pad_ms=0,
    )
    assert report["dropped"]["too_long"] == 1
    assert read_candidates(ws.contract_candidates_dir / "c.jsonl", workspace=ws) == []

    bad = make_transcript(
        tmp_path / "bad.json", [{"start_ms": 14000, "end_ms": 16000, "text": "越界"}], duration_ms=15000
    )
    with pytest.raises(ValidationError, match="越界|超出"):
        segment_candidates(
            ws,
            audio_path=audio,
            transcript_path=bad,
            out_path=tmp_path / "bad.jsonl",
            clips_dir=ws.contract_clips_dir,
        )


def test_segment_refuses_overwrite_without_force(tmp_path):
    ws = Workspace(tmp_path)
    audio = make_audio(ws.audio_dir / "src.wav", 2.0)
    transcript = make_transcript(
        tmp_path / "t.json", [{"start_ms": 0, "end_ms": 1000, "text": "a"}], duration_ms=2000
    )
    out = ws.contract_candidates_dir / "c.jsonl"
    segment_candidates(
        ws,
        audio_path=audio,
        transcript_path=transcript,
        out_path=out,
        clips_dir=ws.contract_clips_dir,
    )
    with pytest.raises(ValidationError, match="已存在|--force"):
        segment_candidates(
            ws,
            audio_path=audio,
            transcript_path=transcript,
            out_path=out,
            clips_dir=ws.contract_clips_dir,
        )
    segment_candidates(
        ws,
        audio_path=audio,
        transcript_path=transcript,
        out_path=out,
        clips_dir=ws.contract_clips_dir,
        force=True,
    )


@pytest.mark.parametrize(
    "bad_id",
    [
        "../evil",
        "a/b",
        r"a\b",
        r"C:\evil",
        r"\server\share",
        "CON",
        ".",
        "..",
        "a\nb",
        "e\u0301",
        "x.",
    ],
)
def test_candidate_ids_reject_unsafe_paths_and_names(tmp_path, bad_id):
    row = {
        "schema_version": 1,
        "candidate_id": bad_id,
        "audio_path": "work/candidates/clips/a.wav",
        "source": "src",
        "start_ms": 0,
        "end_ms": 1000,
        "duration_ms": 1000,
        "transcript": "x",
        "language": "ja",
        "clip_sha256": "0" * 64,
        "source_sha256": "0" * 64,
        "similarity": None,
        "reference_id": None,
        "score_kind": None,
        "created_at": "2026-11-29T00:00:00+00:00",
        "tool_version": "0.1.0",
    }
    path = tmp_path / "candidates.jsonl"
    path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        read_candidates(path)


def test_segment_refuses_to_overwrite_inputs(tmp_path):
    ws = Workspace(tmp_path)
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "a.wav", 2.0)
    transcript = make_transcript(
        tmp_path / "t.json",
        [{"start_ms": 0, "end_ms": 1000, "text": "a"}],
        duration_ms=2000,
    )
    transcript_before = transcript.read_bytes()
    audio_before = audio.read_bytes()

    with pytest.raises(ValidationError):
        segment_candidates(
            ws,
            audio_path=audio,
            transcript_path=transcript,
            out_path=transcript,
            clips_dir=ws.contract_clips_dir,
            force=True,
        )
    assert transcript.read_bytes() == transcript_before

    with pytest.raises(ValidationError):
        segment_candidates(
            ws,
            audio_path=audio,
            transcript_path=transcript,
            out_path=ws.labels_file,
            clips_dir=ws.contract_clips_dir,
            force=True,
        )
    assert audio.read_bytes() == audio_before


def test_segment_force_rolls_back_existing_clip_on_failure(tmp_path, monkeypatch):
    import extractvoice.candidate as candidate_module

    ws = Workspace(tmp_path)
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "a.wav", 2.0)
    transcript = make_transcript(
        tmp_path / "t.json",
        [
            {"start_ms": 0, "end_ms": 1000, "text": "a"},
            {"start_ms": 1000, "end_ms": 2000, "text": "b"},
        ],
        duration_ms=2000,
    )
    first_target = ws.contract_clips_dir / "a-00000000-00001000.wav"
    first_target.write_bytes(b"OLD-CLIP")
    out = ws.contract_candidates_dir / "candidates.jsonl"
    out.write_bytes(b"OLD-CANDIDATES\n")
    real_cut = candidate_module.cut_wav
    calls = {"n": 0}

    def flaky_cut(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("cut failed")
        return real_cut(*args, **kwargs)

    monkeypatch.setattr(candidate_module, "cut_wav", flaky_cut)
    with pytest.raises(RuntimeError, match="cut failed"):
        segment_candidates(
            ws,
            audio_path=audio,
            transcript_path=transcript,
            out_path=out,
            clips_dir=ws.contract_clips_dir,
            pad_ms=0,
            force=True,
        )

    assert first_target.read_bytes() == b"OLD-CLIP"
    assert out.read_bytes() == b"OLD-CANDIDATES\n"
    assert not list(ws.contract_clips_dir.glob(".tmp-*"))


def test_candidate_id_suffixes_case_only_collisions():
    first = candidate_id("A", 0, 1000)
    second = candidate_id("a", 0, 1000, {name_key(first)})
    assert second.endswith("-2")


def test_write_and_read_reject_case_only_duplicate_ids(tmp_path):
    ws = Workspace(tmp_path)
    clip = ws.contract_clips_dir / "a.wav"
    make_audio(clip, 1.0)
    base = {
        "schema_version": 1,
        "audio_path": "work/candidates/clips/a.wav",
        "source": "src",
        "start_ms": 0,
        "end_ms": 1000,
        "duration_ms": 1000,
        "transcript": "x",
        "language": "ja",
        "clip_sha256": "0" * 64,
        "source_sha256": "0" * 64,
        "similarity": None,
        "reference_id": None,
        "score_kind": None,
        "created_at": "2026-11-29T00:00:00+00:00",
        "tool_version": "0.1.0",
    }
    rows = [dict(base, candidate_id="c1"), dict(base, candidate_id="C1")]
    with pytest.raises(ValidationError):
        write_candidates(tmp_path / "candidates.jsonl", rows)


def test_padding_never_exceeds_max_duration(tmp_path):
    ws = Workspace(tmp_path)
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "a.wav", 20.0)
    transcript = make_transcript(
        tmp_path / "t.json",
        [{"start_ms": 5000, "end_ms": 14500, "text": "long"}],
        duration_ms=20000,
    )
    report = segment_candidates(
        ws,
        audio_path=audio,
        transcript_path=transcript,
        out_path=ws.contract_candidates_dir / "c.jsonl",
        clips_dir=ws.contract_clips_dir,
        pad_ms=300,
        max_ms=10000,
    )
    rows = read_candidates(ws.contract_candidates_dir / "c.jsonl", workspace=ws)
    assert report["counts"]["candidates"] == 1
    assert rows[0]["duration_ms"] <= 10000
    assert rows[0]["transcript"] == "long"


def test_read_candidates_rejects_invalid_utf8(tmp_path):
    path = tmp_path / "candidates.jsonl"
    path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ValidationError):
        read_candidates(path)


def test_segment_output_must_be_jsonl_and_outside_protected_dirs(tmp_path):
    ws = Workspace(tmp_path)
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "a.wav", 2.0)
    transcript = make_transcript(
        tmp_path / "t.json",
        [{"start_ms": 0, "end_ms": 1000, "text": "a"}],
        duration_ms=2000,
    )
    bad_paths = [
        tmp_path / "out.txt",
        ws.media_dir / "x.jsonl",
        ws.models_dir / "x.jsonl",
        ws.audio_dir / "x.jsonl",
        ws.contract_clips_dir / "x.jsonl",
        ws.audio_dir / "a.wav",
    ]
    for out in bad_paths:
        with pytest.raises(ValidationError):
            segment_candidates(
                ws,
                audio_path=audio,
                transcript_path=transcript,
                out_path=out,
                clips_dir=ws.contract_clips_dir,
                force=True,
            )
    assert audio.is_file()


def test_segment_custom_jsonl_output_is_allowed(tmp_path):
    ws = Workspace(tmp_path)
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "a.wav", 2.0)
    transcript = make_transcript(
        tmp_path / "t.json",
        [{"start_ms": 0, "end_ms": 1000, "text": "a"}],
        duration_ms=2000,
    )
    out = tmp_path / "custom" / "candidates.jsonl"
    segment_candidates(
        ws,
        audio_path=audio,
        transcript_path=transcript,
        out_path=out,
        clips_dir=ws.contract_clips_dir,
    )
    assert out.is_file()


def test_long_source_candidate_id_is_bounded_and_stable():
    source = "长" * 200
    first = candidate_id(source, 0, 1000)
    other = candidate_id(source + "x", 0, 1000)
    collision = candidate_id(source, 0, 1000, {name_key(first)})
    assert len(first) <= 120
    assert first.endswith("-00000000-00001000")
    assert first != other
    assert len(collision) <= 120
    assert collision.endswith("-2")


def test_segment_preserves_long_source_and_bounds_candidate_id(tmp_path):
    ws = Workspace(tmp_path)
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "a.wav", 2.0)
    transcript = make_transcript(
        tmp_path / "t.json",
        [{"start_ms": 0, "end_ms": 1000, "text": "a"}],
        duration_ms=2000,
    )
    source = "源" * 200
    segment_candidates(
        ws,
        audio_path=audio,
        transcript_path=transcript,
        out_path=ws.contract_candidates_dir / "c.jsonl",
        clips_dir=ws.contract_clips_dir,
        source_name=source,
    )
    rows = read_candidates(ws.contract_candidates_dir / "c.jsonl", workspace=ws)
    assert rows[0]["source"] == source
    assert len(rows[0]["candidate_id"]) <= 120


def test_split_long_reports_short_head_and_tail(tmp_path):
    ws = Workspace(tmp_path)
    ws.contract_clips_dir.mkdir(parents=True)
    audio = make_audio(ws.audio_dir / "a.wav", 12.0)
    words = [
        {"start_ms": 0, "end_ms": 500, "text": "a"},
        {"start_ms": 500, "end_ms": 10500, "text": "b"},
        {"start_ms": 10500, "end_ms": 11000, "text": "c"},
    ]
    transcript = make_transcript(
        tmp_path / "t.json",
        [{"start_ms": 0, "end_ms": 11000, "text": "abc", "words": words}],
        duration_ms=12000,
    )
    report = segment_candidates(
        ws,
        audio_path=audio,
        transcript_path=transcript,
        out_path=ws.contract_candidates_dir / "c.jsonl",
        clips_dir=ws.contract_clips_dir,
        min_ms=800,
        max_ms=10000,
        pad_ms=0,
    )
    assert report["dropped"]["too_short"] == 2
    assert any("短" in warning for warning in report["warnings"])
    rows = read_candidates(ws.contract_candidates_dir / "c.jsonl", workspace=ws)
    assert len(rows) == 1
