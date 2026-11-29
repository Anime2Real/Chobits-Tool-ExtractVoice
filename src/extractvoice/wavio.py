"""Standard-library WAV inspection, slicing, fading and metrics.

Only PCM16 WAV is supported. Sample-rate conversion and media decoding belong
to the optional ``av`` backend, keeping the core dependency-free.
"""

from __future__ import annotations

import math
import os
import sys
import wave
from array import array
from pathlib import Path

from .errors import DataError
from .jsonio import sha256_file


def wav_info(path: str | Path) -> dict:
    try:
        with wave.open(str(path), "rb") as fh:
            frames = fh.getnframes()
            rate = fh.getframerate()
            channels = fh.getnchannels()
            width = fh.getsampwidth()
            if frames <= 0:
                raise DataError(f"{path}: WAV 没有音频帧")
            block = max(1, channels * width)
            actual = 0
            while actual < frames:
                chunk = fh.readframes(min(65536, frames - actual))
                if not chunk:
                    break
                actual += len(chunk) // block
            if actual < frames:
                raise DataError(
                    f"{path}: WAV 数据被截断（头声明 {frames} 帧，实际 {actual} 帧）"
                )
            return {
                "sample_rate": rate,
                "channels": channels,
                "sample_width_bits": width * 8,
                "frames": frames,
                "duration_s": round(frames / rate, 3) if rate else 0.0,
            }
    except DataError:
        raise
    except (OSError, wave.Error, EOFError) as exc:
        raise DataError(f"无法读取 WAV {path}: {exc}") from None


def _decode_pcm16(raw: bytes) -> array:
    samples = array("h")
    samples.frombytes(raw)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _encode_pcm16(samples: array) -> bytes:
    if sys.byteorder != "little":
        samples = array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def _open_pcm16(path: str | Path) -> tuple[wave._wave_params, array]:
    try:
        with wave.open(str(path), "rb") as fh:
            params = fh.getparams()
            if params.sampwidth != 2:
                raise DataError(
                    f"{path}: 只支持 16-bit PCM，实为 {params.sampwidth * 8}-bit；"
                    "请先用 audio 命令转成 16-bit"
                )
            raw = fh.readframes(params.nframes)
    except DataError:
        raise
    except (OSError, wave.Error, EOFError) as exc:
        raise DataError(f"无法读取 WAV {path}: {exc}") from None
    if params.nframes <= 0:
        raise DataError(f"{path}: WAV 没有音频帧")
    expected = params.nframes * params.nchannels * params.sampwidth
    if len(raw) != expected:
        raise DataError(
            f"{path}: WAV 数据被截断（头声明 {params.nframes} 帧，实际 {len(raw) // max(1, params.nchannels * params.sampwidth)} 帧）"
        )
    return params, _decode_pcm16(raw)


def read_mono16(path: str | Path, *, expected_rate: int | None = None) -> tuple[int, array]:
    params, samples = _open_pcm16(path)
    if params.nchannels != 1:
        raise DataError(f"{path}: 需要 mono，实为 {params.nchannels} 声道")
    if expected_rate is not None and params.framerate != expected_rate:
        raise DataError(f"{path}: 需要 {expected_rate} Hz，实为 {params.framerate} Hz")
    return params.framerate, samples


def write_mono16(path: str | Path, rate: int, samples) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = array("h", (int(x) for x in samples))
    with wave.open(str(target), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(int(rate))
        fh.writeframes(_encode_pcm16(data))


def cut_wav(
    src: str | Path,
    dst: str | Path,
    start_s: float,
    end_s: float,
    *,
    fade_ms: int = 10,
) -> dict:
    """Cut ``[start_s, end_s)`` from a PCM16 WAV, optionally fading edges."""
    start, end = float(start_s), float(end_s)
    if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
        raise DataError(f"非法切片区间: {start_s!r}..{end_s!r}")
    params, samples = _open_pcm16(src)
    frames = params.nframes
    start_frame = min(frames, int(round(start * params.framerate)))
    end_frame = min(frames, int(round(end * params.framerate)))
    if end_frame <= start_frame:
        raise DataError(f"{src}: 切片区间落在音频之外: {start_s}..{end_s}")

    channels = params.nchannels
    chunk = array("h", samples[start_frame * channels : end_frame * channels])
    count = end_frame - start_frame
    fade = max(0, int(fade_ms)) * params.framerate // 1000
    if fade and count > 2 * fade:
        for i in range(fade):
            gain = i / fade
            for channel in range(channels):
                index = i * channels + channel
                chunk[index] = int(round(chunk[index] * gain))
                back = (count - 1 - i) * channels + channel
                chunk[back] = int(round(chunk[back] * gain))
        for channel in range(channels):
            chunk[channel] = 0
            chunk[(count - 1) * channels + channel] = 0

    target = Path(dst)
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as fh:
        fh.setnchannels(channels)
        fh.setsampwidth(2)
        fh.setframerate(params.framerate)
        fh.writeframes(_encode_pcm16(chunk))
    return {
        "path": str(target),
        "start_s": round(start_frame / params.framerate, 3),
        "end_s": round(end_frame / params.framerate, 3),
        "duration_s": round(count / params.framerate, 3),
        "frames": count,
        "sample_rate": params.framerate,
        "channels": channels,
    }


def wav_metrics(path: str | Path) -> dict:
    params, samples = _open_pcm16(path)
    total = len(samples)
    peak = max((abs(x) for x in samples), default=0)
    mean_square = (sum(x * x for x in samples) / total) if total else 0.0
    rms = math.sqrt(mean_square) / 32768.0
    clipped = sum(1 for x in samples if abs(x) >= 32767)
    return {
        "bytes": os.path.getsize(path),
        **wav_info(path),
        "peak_dbfs": round(20 * math.log10(max(peak / 32768.0, 1e-9)), 2),
        "rms_dbfs": round(20 * math.log10(max(rms, 1e-9)), 2),
        "clip_ratio": round(clipped / total, 6) if total else 0.0,
        "sha256": sha256_file(path),
    }
