from __future__ import annotations

import json
import struct
import sys
from array import array
from types import SimpleNamespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from extractvoice.candidate import read_candidates, write_candidates
from extractvoice.errors import DataError, MissingExtraError, UsageError, ValidationError
from extractvoice.jsonio import read_json, sha256_file, write_json
from extractvoice.paths import Workspace
from extractvoice.stages import (
    extract_stage,
    score_stage,
    separate_stage,
    transcribe_stage,
)
from extractvoice.wavio import write_mono16
from extractvoice.workspace import init_workspace


class FakeBackend:
    def __init__(self):
        self.calls = []

    def decode(self, source, rate, channels):
        self.calls.append((str(source), rate, channels))
        yield struct.pack("<h", 1000) * int(rate * 0.1) * channels


def make_candidate(ws, cid, constant=1000):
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
        "transcript": f"t-{cid}",
        "language": "ja",
        "clip_sha256": sha256_file(clip),
        "source_sha256": "a" * 64,
        "similarity": None,
        "reference_id": None,
        "score_kind": None,
        "created_at": "2026-11-29T00:00:00+00:00",
        "tool_version": "0.1.0",
    }


def test_extract_stage_writes_wav_and_sidecar(tmp_path):
    ws = Workspace(tmp_path / "提取 工作区")
    init_workspace(ws)
    source = tmp_path / "第01话.mkv"
    source.write_bytes(b"media")
    backend = FakeBackend()

    result = extract_stage(ws, [source], backend=backend, sample_rate=16000, channels=1)

    assert result["files"][0]["name"] == "第01话"
    wav = ws.audio_dir / "第01话.wav"
    sidecar = ws.audio_dir / "第01话.json"
    assert wav.is_file()
    data = read_json(sidecar)
    assert data["schema_version"] == 1
    assert data["source_name"] == "第01话.mkv"
    assert data["sample_rate"] == 16000
    assert data["channels"] == 1
    assert data["duration_ms"] == 100
    assert data["wav_sha256"] == sha256_file(wav)
    assert backend.calls == [(str(source), 16000, 1)]


def test_extract_stage_rejects_urls_and_name_conflicts(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    with pytest.raises(UsageError, match="URL|url"):
        extract_stage(ws, ["https://example.com/a.mkv"], backend=FakeBackend())

    first = tmp_path / "a" / "same.mkv"
    second = tmp_path / "b" / "same.mkv"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    with pytest.raises(UsageError, match="name|名称|冲突"):
        extract_stage(ws, [first, second], backend=FakeBackend())


def test_separate_stage_uses_local_model_and_writes_stems(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    audio = ws.audio_dir / "ep01.wav"
    write_mono16(audio, 16000, array("h", [1000] * 1600))
    model_dir = ws.models_dir / "demucs"
    model_dir.mkdir(parents=True)
    (model_dir / "weights.th").write_bytes(b"local")
    calls = []

    def runner(cmd, check):
        calls.append(cmd)
        out = Path(cmd[cmd.index("-o") + 1]) / "htdemucs" / "ep01"
        out.mkdir(parents=True)
        (out / "vocals.wav").write_bytes(audio.read_bytes())
        (out / "no_vocals.wav").write_bytes(audio.read_bytes())

    report = separate_stage(
        ws,
        audio,
        model_dir=model_dir,
        runner=runner,
        available=True,
        python="python",
    )

    target = ws.stems_dir / "ep01"
    assert (target / "vocals.wav").is_file()
    assert (target / "no_vocals.wav").is_file()
    data = read_json(target / "separate.json")
    assert data["model_dir"] == "models/demucs"
    assert data["input_sha256"] == sha256_file(audio)
    assert "--repo" in calls[0]
    assert str(model_dir) in calls[0]


def test_separate_requires_local_model(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    audio = ws.audio_dir / "ep01.wav"
    write_mono16(audio, 16000, array("h", [1] * 1600))
    with pytest.raises(MissingExtraError, match="模型|model"):
        separate_stage(ws, audio, model_dir=ws.models_dir / "missing", available=True)


def test_transcribe_stage_writes_contract_json(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    audio = ws.audio_dir / "ep01.wav"
    write_mono16(audio, 16000, array("h", [1000] * 16000))
    model_dir = ws.models_dir / "whisper"
    model_dir.mkdir(parents=True)
    (model_dir / "model.bin").write_bytes(b"local")
    segments = [
        SimpleNamespace(
            start=0.25,
            end=1.5,
            text=" テスト ",
            avg_logprob=-0.1,
            no_speech_prob=0.0,
            compression_ratio=1.0,
            words=[SimpleNamespace(word="テスト", start=0.25, end=1.5, probability=0.9)],
        )
    ]

    class Model:
        def transcribe(self, audio, **kwargs):
            return iter(segments), SimpleNamespace(
                language="ja", language_probability=0.99, duration=1.0, duration_after_vad=None
            )

    result = transcribe_stage(
        ws,
        audio,
        model_dir=model_dir,
        factory=lambda ref, device, compute_type: Model(),
        load_audio=lambda path: [0.0],
    )

    data = read_json(result["path"])
    assert data["schema_version"] == 1
    assert data["source_sha256"] == sha256_file(audio)
    assert data["duration_ms"] == 1000
    assert data["language"] == "ja"
    assert data["segments"][0]["start_ms"] == 250
    assert data["segments"][0]["end_ms"] == 1500
    assert data["segments"][0]["text"] == "テスト"
    assert data["segments"][0]["words"][0]["start_ms"] == 250
    assert data["words"] is None


def test_score_stage_keeps_order_and_ranking_only(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    candidates = [make_candidate(ws, "c1", 1000), make_candidate(ws, "c2", 2000)]
    candidates_path = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates_path, candidates)
    ref1 = tmp_path / "ref1.wav"
    ref2 = tmp_path / "ref2.wav"
    write_mono16(ref1, 16000, array("h", [1000] * 8000))
    write_mono16(ref2, 16000, array("h", [2000] * 8000))

    class Embedder:
        def embed(self, samples, sample_rate=16000):
            value = samples[0]
            return [1.0, 0.0] if value == 1000 else [0.0, 1.0]

    out = ws.contract_candidates_dir / "candidates.scored.jsonl"
    score_stage(
        ws,
        candidates_path=candidates_path,
        reference_paths=[ref1, ref2],
        out_path=out,
        embedder=Embedder(),
    )

    rows = read_candidates(out, workspace=ws)
    assert [row["candidate_id"] for row in rows] == ["c1", "c2"]
    assert rows[0]["score_kind"] == "ranking_only"
    assert rows[0]["similarity"] == pytest.approx(1.0)
    assert rows[0]["reference_id"] == "ref1"
    assert rows[1]["reference_id"] == "ref2"
    assert len(rows[0]["reference_scores"]) == 2


def test_score_and_transcribe_require_local_model(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    candidates_path = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates_path, [make_candidate(ws, "c1")])
    ref = tmp_path / "ref.wav"
    write_mono16(ref, 16000, array("h", [1000] * 8000))
    with pytest.raises(MissingExtraError, match="模型|model"):
        score_stage(
            ws,
            candidates_path=candidates_path,
            reference_paths=[ref],
            out_path=ws.contract_candidates_dir / "s.jsonl",
            model_dir=ws.models_dir / "missing",
        )


def test_transcribe_stage_resamples_non_16k_input(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    audio = ws.audio_dir / "vocals.wav"
    write_mono16(audio, 48000, array("h", [500] * 9600))  # 0.2s in a mono container
    model_dir = ws.models_dir / "whisper"
    model_dir.mkdir(parents=True)
    (model_dir / "model.bin").write_bytes(b"local")

    class Model:
        def transcribe(self, audio, **kwargs):
            return iter([]), SimpleNamespace(
                language="ja", language_probability=0.9, duration=0.1, duration_after_vad=None
            )

    result = transcribe_stage(
        ws,
        audio,
        model_dir=model_dir,
        backend=FakeBackend(),
        factory=lambda ref, device, compute_type: Model(),
        load_audio=lambda path: [0.0],
    )

    data = read_json(result["path"])
    assert data["source_sha256"] == sha256_file(audio)
    assert data["duration_ms"] == 200
    assert not list(ws.work_dir.glob(".tmp-16k-*"))


def test_extract_refuses_to_overwrite_input(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    source = ws.audio_dir / "same.wav"
    write_mono16(source, 16000, array("h", [1000] * 1600))
    before = source.read_bytes()

    with pytest.raises(ValidationError):
        extract_stage(
            ws,
            [source],
            name="same",
            force=True,
            backend=FakeBackend(),
        )
    assert source.read_bytes() == before


def test_score_refuses_to_overwrite_labels_or_references(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    candidates_path = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates_path, [make_candidate(ws, "c1")])
    ref = tmp_path / "ref.wav"
    write_mono16(ref, 16000, array("h", [1000] * 8000))
    labels_before = b"OLD-LABELS\n"
    ws.labels_file.parent.mkdir(parents=True, exist_ok=True)
    ws.labels_file.write_bytes(labels_before)

    class Embedder:
        def embed(self, samples, sample_rate=16000):
            return [1.0, 0.0]

    with pytest.raises(ValidationError):
        score_stage(
            ws,
            candidates_path=candidates_path,
            reference_paths=[ref],
            out_path=ws.labels_file,
            force=True,
            embedder=Embedder(),
        )
    assert ws.labels_file.read_bytes() == labels_before

    ref_before = ref.read_bytes()
    with pytest.raises(ValidationError):
        score_stage(
            ws,
            candidates_path=candidates_path,
            reference_paths=[ref],
            out_path=ref,
            force=True,
            embedder=Embedder(),
        )
    assert ref.read_bytes() == ref_before


def test_extract_rejects_case_only_input_name_collisions(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    first = tmp_path / "a" / "Clip.mkv"
    second = tmp_path / "b" / "clip.mkv"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    with pytest.raises(UsageError):
        extract_stage(ws, [first, second], backend=FakeBackend())


def test_run_demucs_default_redirects_stdout_to_stderr(tmp_path, monkeypatch):
    import extractvoice.separation as separation

    input_wav = tmp_path / "native.wav"
    write_mono16(input_wav, 16000, array("h", [1000] * 1600))
    out = tmp_path / "demucs"
    captured = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        target = out / "htdemucs" / "native" / "vocals.wav"
        target.parent.mkdir(parents=True)
        target.write_bytes(input_wav.read_bytes())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(separation.subprocess, "run", fake_run)
    separation.run_demucs(input_wav, out, available=True, python="python")
    assert captured["stdout"] is sys.stderr
    assert captured["stderr"] is sys.stderr


def test_separate_model_dir_must_look_like_weights(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    audio = ws.audio_dir / "a.wav"
    write_mono16(audio, 16000, array("h", [1000] * 1600))
    model_dir = ws.models_dir / "not-a-model"
    model_dir.mkdir(parents=True)
    (model_dir / "notes.txt").write_text("hi", encoding="utf-8")
    with pytest.raises(MissingExtraError):
        separate_stage(ws, audio, model_dir=model_dir, available=True)


def test_non_16k_transcribe_missing_media_mentions_resampling(tmp_path, monkeypatch):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    audio = ws.audio_dir / "a.wav"
    write_mono16(audio, 48000, array("h", [1000] * 4800))
    model_dir = ws.models_dir / "whisper"
    model_dir.mkdir(parents=True)
    (model_dir / "model.bin").write_bytes(b"x")

    class MissingMedia:
        def __init__(self):
            from extractvoice.errors import MissingExtraError

            raise MissingExtraError("media", "av>=12", "音轨提取")

    monkeypatch.setattr("extractvoice.stages.AvBackend", MissingMedia)
    with pytest.raises(MissingExtraError) as caught:
        transcribe_stage(
            ws,
            audio,
            model_dir=model_dir,
            factory=lambda *args: None,
            load_audio=lambda path: [],
        )
    assert "重采样" in str(caught.value)


def test_extract_rejects_channels_other_than_one_or_two(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    source = tmp_path / "x.mkv"
    source.write_bytes(b"x")
    with pytest.raises(UsageError):
        extract_stage(ws, [source], channels=3, backend=FakeBackend())


def test_resolve_device_auto_prefers_cuda_when_available(monkeypatch):
    import extractvoice.stages as stages

    fake = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True))
    monkeypatch.setitem(sys.modules, "torch", fake)
    assert stages.resolve_device("auto") == "cuda"
    fake.cuda.is_available = lambda: False
    assert stages.resolve_device("auto") == "cpu"
    assert stages.resolve_device("cpu") == "cpu"


def test_separate_refuses_to_overwrite_input(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    audio = ws.stems_dir / "a" / "vocals.wav"
    audio.parent.mkdir(parents=True)
    write_mono16(audio, 16000, array("h", [1000] * 1600))
    model_dir = ws.models_dir / "demucs"
    model_dir.mkdir(parents=True)
    (model_dir / "weights.th").write_bytes(b"x")
    with pytest.raises(ValidationError):
        separate_stage(
            ws,
            audio,
            name="a",
            model_dir=model_dir,
            force=True,
            available=True,
            runner=lambda cmd, check: None,
        )


def test_separate_stage_default_runner_redirects_demucs_output(tmp_path, monkeypatch):
    import extractvoice.separation as separation

    ws = Workspace(tmp_path)
    init_workspace(ws)
    audio = ws.audio_dir / "a.wav"
    write_mono16(audio, 16000, array("h", [1000] * 1600))
    model_dir = ws.models_dir / "demucs"
    model_dir.mkdir(parents=True)
    (model_dir / "weights.th").write_bytes(b"x")
    captured = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        target = Path(cmd[cmd.index("-o") + 1]) / "htdemucs" / "a"
        target.mkdir(parents=True)
        (target / "vocals.wav").write_bytes(audio.read_bytes())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(separation.subprocess, "run", fake_run)
    separate_stage(ws, audio, model_dir=model_dir, available=True)
    assert captured["stdout"] is sys.stderr
    assert captured["stderr"] is sys.stderr
    assert (ws.stems_dir / "a" / "vocals.wav").is_file()


def test_score_output_must_be_jsonl_and_outside_protected_dirs(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    candidates_path = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates_path, [make_candidate(ws, "c1")])
    ref = tmp_path / "ref.wav"
    write_mono16(ref, 16000, array("h", [1000] * 8000))

    class Embedder:
        def embed(self, samples, sample_rate=16000):
            return [1.0, 0.0]

    for out in (
        tmp_path / "s.json",
        ws.media_dir / "s.jsonl",
        ws.models_dir / "s.jsonl",
        ws.audio_dir / "s.jsonl",
        ws.contract_clips_dir / "s.jsonl",
    ):
        with pytest.raises(ValidationError):
            score_stage(
                ws,
                candidates_path=candidates_path,
                reference_paths=[ref],
                out_path=out,
                embedder=Embedder(),
                force=True,
            )
    ok = tmp_path / "custom" / "s.jsonl"
    score_stage(
        ws,
        candidates_path=candidates_path,
        reference_paths=[ref],
        out_path=ok,
        embedder=Embedder(),
    )
    assert ok.is_file()


def test_separate_rejects_bin_only_model_directory(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    audio = ws.audio_dir / "a.wav"
    write_mono16(audio, 16000, array("h", [1000] * 1600))
    model_dir = ws.models_dir / "demucs"
    model_dir.mkdir(parents=True)
    (model_dir / "weights.bin").write_bytes(b"x")
    with pytest.raises(MissingExtraError):
        separate_stage(ws, audio, model_dir=model_dir, available=True)


def test_separate_rejects_external_input_before_running_demucs(tmp_path):
    ws = Workspace(tmp_path / "workspace")
    init_workspace(ws)
    external = tmp_path / "outside.wav"
    write_mono16(external, 16000, array("h", [1000] * 1600))
    model_dir = ws.models_dir / "demucs"
    model_dir.mkdir(parents=True)
    (model_dir / "weights.th").write_bytes(b"x")
    calls = []

    def runner(cmd, check):
        calls.append(cmd)

    with pytest.raises(ValidationError):
        separate_stage(
            ws,
            external,
            model_dir=model_dir,
            force=True,
            runner=runner,
            available=True,
        )
    assert calls == []
    assert not (ws.stems_dir / "outside").exists()


def test_score_inference_error_is_wrapped(tmp_path):
    ws = Workspace(tmp_path)
    init_workspace(ws)
    candidates_path = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates_path, [make_candidate(ws, "c1")])
    ref = tmp_path / "ref.wav"
    write_mono16(ref, 16000, array("h", [1000] * 8000))

    class Broken:
        def embed(self, samples, sample_rate=16000):
            raise RuntimeError("ECAPA failed")

    with pytest.raises(DataError, match="评分推理失败|ECAPA"):
        score_stage(
            ws,
            candidates_path=candidates_path,
            reference_paths=[ref],
            out_path=tmp_path / "out.jsonl",
            embedder=Broken(),
        )
