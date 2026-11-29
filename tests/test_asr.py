from __future__ import annotations

from types import SimpleNamespace

import pytest

from extractvoice.asr import (
    build_params,
    flags_for,
    load_wav_float32,
    make_whisper_model,
    run_asr_stage,
    summarize,
    transcribe,
)
from extractvoice.errors import DataError, MissingExtraError


class FakeModel:
    def __init__(self, segments):
        self.segments = segments
        self.kwargs = None

    def transcribe(self, audio, **kwargs):
        self.kwargs = kwargs
        info = SimpleNamespace(language="ja", language_probability=0.99, duration=2.0, duration_after_vad=None)
        return iter(self.segments), info


def fake_segment(start, end, text, *, words=None):
    return SimpleNamespace(
        start=start,
        end=end,
        text=text,
        avg_logprob=-0.2,
        no_speech_prob=0.1,
        compression_ratio=1.2,
        words=words or [],
    )


def test_flags_for_thresholds():
    assert flags_for(-1.01, 0.0, 0.0) == "low_avg_logprob"
    assert flags_for(0.0, 0.61, 0.0) == "high_no_speech_prob"
    assert flags_for(0.0, 0.0, 2.41) == "high_compression"
    assert flags_for(-1.0, 0.6, 2.4) == ""
    assert flags_for(-2.0, 0.9, 3.0) == "low_avg_logprob;high_no_speech_prob;high_compression"


def test_build_params_disables_vad_and_conditioning_by_default():
    params = build_params(language="ja", beam_size=5, best_of=5, temperature=0.0)
    assert params["vad_filter"] is False
    assert params["condition_on_previous_text"] is False
    assert params["word_timestamps"] is True
    assert params["language"] == "ja"
    assert params["beam_size"] == 5

    vad = build_params(language="ja", beam_size=5, best_of=5, temperature=0.0, vad=True)
    assert vad["vad_filter"] is True
    assert vad["vad_parameters"] == {"min_silence_duration_ms": 500}


def test_transcribe_normalizes_segments_and_words():
    model = FakeModel(
        [
            fake_segment(
                0.1234,
                1.2345,
                "  すももです  ",
                words=[SimpleNamespace(word=" すもも", start=0.1, end=0.5, probability=0.91)],
            ),
            fake_segment(2.0, 3.0, ""),
        ]
    )

    rows, meta, wall = transcribe("AUDIO", model, {"language": "ja"})

    assert model.kwargs == {"language": "ja"}
    assert rows[0] == {
        "id": 0,
        "start": 0.123,
        "end": 1.234,
        "duration": 1.111,
        "text": "すももです",
        "avg_logprob": -0.2,
        "no_speech_prob": 0.1,
        "compression_ratio": 1.2,
        "flags": "",
        "words": [{"word": " すもも", "start": 0.1, "end": 0.5, "probability": 0.91}],
    }
    assert rows[1]["text"] == ""
    assert meta["language"] == "ja"
    assert meta["language_probability"] == 0.99
    assert wall >= 0


def test_summarize_counts_chars_span_and_rtf():
    rows = [
        {"text": "abc", "duration": 1.0, "flags": ""},
        {"text": "de", "duration": 2.0, "flags": "low_avg_logprob"},
    ]
    stats = summarize(rows, wall_s=1.5, duration=10.0)
    assert stats == {
        "segments": 2,
        "chars": 5,
        "span_duration_s": 3.0,
        "transcribe_wall_s": 1.5,
        "rtf": 0.15,
        "flagged_segments": 1,
    }


def test_run_asr_stage_falls_back_to_cpu_and_records_attempts(tmp_path, wav_factory):
    audio = wav_factory("model16k.wav", seconds=0.2)
    model = FakeModel([fake_segment(0.0, 0.1, "テスト")])
    attempts = []

    def factory(model_ref, device, compute_type):
        attempts.append((model_ref, device, compute_type))
        if device == "cuda":
            raise RuntimeError("no cuda")
        return model

    payload = run_asr_stage(
        audio,
        model_ref="large-v3",
        factory=factory,
        load_audio=lambda path: [0.0],
        language="ja",
        device="auto",
    )

    assert attempts == [("large-v3", "cuda", "float16"), ("large-v3", "cpu", "int8")]
    assert [a["status"] for a in payload["device_attempts"]] == ["failed", "ok"]
    assert payload["params"]["vad_filter"] is False
    assert payload["segments"][0]["text"] == "テスト"
    assert payload["stats"]["segments"] == 1
    assert payload["audio"]["sample_rate"] == 16000
    assert model.kwargs["language"] == "ja"


def test_run_asr_stage_rejects_non_16k_mono(tmp_path, wav_factory):
    audio = wav_factory("model.wav", seconds=0.1, rate=48000)
    with pytest.raises(DataError, match="16000"):
        run_asr_stage(
            audio,
            model_ref="large-v3",
            factory=lambda *a: FakeModel([]),
            load_audio=lambda path: [],
        )


def test_optional_backends_report_install_hint(monkeypatch, tmp_path):
    def missing_speechbrain():
        raise MissingExtraError("speaker", "speechbrain>=1.0", "说话人嵌入")

    monkeypatch.setattr("extractvoice.speaker._import_speechbrain", missing_speechbrain)
    import extractvoice.speaker as speaker

    with pytest.raises(MissingExtraError, match="extractvoice\\[speaker\\]"):
        speaker.SpeechBrainEmbedder("model")

    def missing_whisper():
        raise MissingExtraError("asr", "faster-whisper>=1.1", "语音转写")

    monkeypatch.setattr("extractvoice.asr._import_faster_whisper", missing_whisper)
    with pytest.raises(MissingExtraError, match="extractvoice\\[asr\\]"):
        make_whisper_model("large-v3", device="cpu", compute_type="int8")

    def missing_numpy():
        raise MissingExtraError("asr", "faster-whisper>=1.1", "语音转写")

    monkeypatch.setattr("extractvoice.asr._import_numpy", missing_numpy)
    with pytest.raises(MissingExtraError):
        load_wav_float32(tmp_path / "x.wav")


def test_inference_oom_falls_back_to_cpu(tmp_path, wav_factory):
    audio = wav_factory("model16k.wav", seconds=0.2)
    attempts = []

    class Model:
        def __init__(self, device):
            self.device = device

        def transcribe(self, audio, **kwargs):
            if self.device == "cuda":
                raise RuntimeError("CUDA out of memory")
            info = SimpleNamespace(language="ja", language_probability=0.9, duration=0.2, duration_after_vad=None)
            return iter([fake_segment(0.0, 0.1, "ok")]), info

    def factory(ref, device, compute_type):
        attempts.append(device)
        return Model(device)

    payload = run_asr_stage(
        audio,
        model_ref="m",
        factory=factory,
        load_audio=lambda path: [0.0],
        device="auto",
    )
    assert attempts == ["cuda", "cpu"]
    assert [item["status"] for item in payload["device_attempts"]] == ["inference_failed", "ok"]
    assert payload["segments"][0]["text"] == "ok"


def test_inference_failure_returns_data_error_not_traceback(tmp_path, wav_factory):
    audio = wav_factory("model16k.wav", seconds=0.2)

    class Model:
        def transcribe(self, audio, **kwargs):
            raise RuntimeError("boom")

    with pytest.raises(DataError, match="推理失败|boom"):
        run_asr_stage(
            audio,
            model_ref="m",
            factory=lambda *args: Model(),
            load_audio=lambda path: [0.0],
            device="cpu",
        )
