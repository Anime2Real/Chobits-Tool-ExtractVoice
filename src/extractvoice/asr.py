"""Optional faster-whisper stage.

Core logic (parameter normalization, segment flags, stats) is stdlib-only.
The Whisper model is constructed lazily and can be injected.
"""

from __future__ import annotations

import time
from pathlib import Path

from .errors import DataError, MissingExtraError, UsageError
from .jsonio import utc_now
from .wavio import read_mono16, wav_info


def _import_faster_whisper():
    try:
        import faster_whisper  # type: ignore
    except ImportError:
        raise MissingExtraError("asr", "faster-whisper>=1.1", "语音转写") from None
    return faster_whisper


def _import_numpy():
    try:
        import numpy as np  # type: ignore
    except ImportError:
        raise MissingExtraError("asr", "faster-whisper>=1.1", "语音转写") from None
    return np


def flags_for(avg_logprob: float, no_speech_prob: float, compression_ratio: float) -> str:
    flags = []
    if float(avg_logprob) < -1.0:
        flags.append("low_avg_logprob")
    if float(no_speech_prob) > 0.6:
        flags.append("high_no_speech_prob")
    if float(compression_ratio) > 2.4:
        flags.append("high_compression")
    return ";".join(flags)


def build_params(
    *,
    language: str | None = "ja",
    beam_size: int = 5,
    best_of: int = 5,
    temperature: float = 0.0,
    vad: bool = False,
    word_timestamps: bool = True,
) -> dict:
    params = {
        "language": language,
        "task": "transcribe",
        "beam_size": int(beam_size),
        "best_of": int(best_of),
        "temperature": float(temperature),
        "condition_on_previous_text": False,
        "word_timestamps": bool(word_timestamps),
        "initial_prompt": None,
        "vad_filter": bool(vad),
    }
    if vad:
        params["vad_parameters"] = {"min_silence_duration_ms": 500}
    return params


def transcribe(audio, model, params: dict) -> tuple[list[dict], dict, float]:
    started = time.perf_counter()
    iterator, info = model.transcribe(audio, **params)
    rows = []
    for index, segment in enumerate(iterator):
        start = round(float(segment.start), 3)
        end = round(float(segment.end), 3)
        avg = round(float(segment.avg_logprob), 4)
        no_speech = round(float(segment.no_speech_prob), 4)
        compression = round(float(segment.compression_ratio), 3)
        words = [
            {
                "word": str(word.word),
                "start": round(float(word.start), 3),
                "end": round(float(word.end), 3),
                "probability": round(float(word.probability), 4),
            }
            for word in (getattr(segment, "words", None) or [])
        ]
        rows.append(
            {
                "id": index,
                "start": start,
                "end": end,
                "duration": round(end - start, 3),
                "text": str(segment.text).strip(),
                "avg_logprob": avg,
                "no_speech_prob": no_speech,
                "compression_ratio": compression,
                "flags": flags_for(avg, no_speech, compression),
                "words": words,
            }
        )
    wall = round(time.perf_counter() - started, 1)
    duration_after_vad = getattr(info, "duration_after_vad", None)
    meta = {
        "language": getattr(info, "language", None),
        "language_probability": round(float(getattr(info, "language_probability", 0.0)), 4),
        "duration": round(float(getattr(info, "duration", 0.0)), 3),
        "duration_after_vad": round(float(duration_after_vad), 3)
        if duration_after_vad is not None
        else None,
    }
    return rows, meta, wall


def summarize(rows: list[dict], wall_s: float, duration: float) -> dict:
    return {
        "segments": len(rows),
        "chars": sum(len(str(row.get("text", ""))) for row in rows),
        "span_duration_s": round(sum(float(row.get("duration", 0.0)) for row in rows), 1),
        "transcribe_wall_s": wall_s,
        "rtf": round(wall_s / duration, 3) if duration > 0 else 0.0,
        "flagged_segments": sum(1 for row in rows if row.get("flags")),
    }


def run_asr_stage(
    audio_path: str | Path,
    *,
    model_ref: str,
    factory,
    load_audio,
    language: str = "ja",
    beam_size: int = 5,
    best_of: int = 5,
    temperature: float = 0.0,
    vad: bool = False,
    device: str = "auto",
    word_timestamps: bool = True,
) -> dict:
    info = wav_info(audio_path)
    if info["sample_rate"] != 16000 or info["channels"] != 1:
        raise DataError(
            f"ASR 需要 16000 Hz mono 模型输入，实为 {info['sample_rate']} Hz / "
            f"{info['channels']} ch；请先运行 audio 命令"
        )
    if device not in ("auto", "cpu", "cuda"):
        raise UsageError(f"device 只支持 auto/cpu/cuda: {device!r}")
    attempts_order = (
        [("cuda", "float16"), ("cpu", "int8")]
        if device == "auto"
        else [(device, "float16" if device == "cuda" else "int8")]
    )
    audio = load_audio(audio_path)
    attempts = []
    last_error = None
    success = None
    params = build_params(
        language=None if language == "auto" else language,
        beam_size=beam_size,
        best_of=best_of,
        temperature=temperature,
        vad=vad,
        word_timestamps=word_timestamps,
    )
    for attempt_device, compute_type in attempts_order:
        started = time.perf_counter()
        try:
            model = factory(model_ref, attempt_device, compute_type)
        except MissingExtraError:
            raise
        except Exception as exc:  # noqa: BLE001 - failures are recorded and may fall back
            attempts.append(
                {
                    "device": attempt_device,
                    "compute_type": compute_type,
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                    "load_s": round(time.perf_counter() - started, 1),
                }
            )
            continue
        attempt = {
            "device": attempt_device,
            "compute_type": compute_type,
            "status": "loaded",
            "load_s": round(time.perf_counter() - started, 1),
        }
        attempts.append(attempt)
        try:
            segments, meta, wall = transcribe(audio, model, params)
        except MissingExtraError:
            raise
        except Exception as exc:  # noqa: BLE001 - CUDA OOM and backend errors may retry CPU
            attempt["status"] = "inference_failed"
            attempt["error"] = f"{type(exc).__name__}: {exc}"
            last_error = exc
            continue
        attempt["status"] = "ok"
        success = (segments, meta, wall)
        break
    if success is None:
        raise DataError(f"ASR 推理失败: {last_error}; attempts={attempts}")
    segments, meta, wall = success
    return {
        "schema_version": "asr-v1",
        "created_at": utc_now(),
        "audio": {"path": str(audio_path), **info},
        "model": model_ref,
        "params": params,
        "meta": meta,
        "stats": summarize(segments, wall, info["duration_s"]),
        "device_attempts": attempts,
        "segments": segments,
        "note": "Automatic ASR output, not human-verified. flags marks low-confidence segments.",
    }


def make_whisper_model(
    model_ref: str,
    *,
    device: str,
    compute_type: str,
    download_root: str | None = None,
    local_files_only: bool = False,
):
    faster_whisper = _import_faster_whisper()
    kwargs = {"device": device, "compute_type": compute_type}
    if download_root:
        kwargs["download_root"] = download_root
    if local_files_only:
        kwargs["local_files_only"] = True
    return faster_whisper.WhisperModel(model_ref, **kwargs)


def load_wav_float32(path: str | Path):
    np = _import_numpy()
    _, samples = read_mono16(path, expected_rate=16000)
    return np.asarray(samples, dtype=np.float32) / 32768.0
