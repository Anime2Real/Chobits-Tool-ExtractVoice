"""Optional PyAV-backed media decoding, isolated behind a tiny backend protocol.

The core never imports ``av`` or ``numpy``. A backend yields interleaved PCM16
little-endian bytes for a requested rate/channel layout; tests use a fake.
"""

from __future__ import annotations

import os
import tempfile
import wave
from pathlib import Path
from typing import Iterator, Protocol

from .errors import DataError, MissingExtraError
from .wavio import wav_metrics


class DecodeBackend(Protocol):
    def decode(self, source: Path, rate: int, channels: int) -> Iterator[bytes]: ...


def _import_av():
    try:
        import av  # type: ignore
    except ImportError:
        raise MissingExtraError("media", "av>=12", "音轨提取") from None
    return av


class AvBackend:
    """Decode local media with PyAV; never fetches remote input."""

    def __init__(self):
        self.av = _import_av()

    def decode(self, source: Path, rate: int, channels: int) -> Iterator[bytes]:
        try:
            import numpy as np  # type: ignore
        except ImportError:
            raise MissingExtraError("media", "av>=12, numpy>=1.24", "音轨提取") from None
        layout = "mono" if channels == 1 else "stereo"
        try:
            container = self.av.open(str(source))
        except Exception as exc:  # noqa: BLE001 - normalize decoder errors
            raise DataError(f"无法打开媒体 {source}: {exc}") from None
        with container:
            audio = next((s for s in container.streams if s.type == "audio"), None)
            if audio is None:
                raise DataError(f"{source}: 没有音频流")
            resampler = self.av.AudioResampler(format="s16", layout=layout, rate=rate)
            try:
                for frame in container.decode(audio):
                    for out in resampler.resample(frame):
                        yield _frame_bytes(out, channels, np)
                for out in resampler.resample(None):
                    yield _frame_bytes(out, channels, np)
            except Exception as exc:  # noqa: BLE001 - decoder failure
                raise DataError(f"解码失败 {source}: {exc}") from None


def _frame_bytes(frame, channels: int, np) -> bytes:
    arr = frame.to_ndarray()
    if arr.ndim == 2:
        if arr.shape[0] == channels:
            arr = arr.T
        arr = arr.reshape(-1)
    data = np.ascontiguousarray(arr.astype("<i2", copy=False))
    return data.tobytes()


def _write_chunks(path: Path, rate: int, channels: int, chunks: Iterator[bytes]) -> int:
    if rate <= 0 or channels <= 0:
        raise DataError(f"非法音频参数: {rate} Hz / {channels} ch")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".wav.part")
    os.close(fd)
    frames = 0
    try:
        with wave.open(tmp, "wb") as fh:
            fh.setnchannels(channels)
            fh.setsampwidth(2)
            fh.setframerate(rate)
            for chunk in chunks:
                if not chunk or len(chunk) % (2 * channels) != 0:
                    raise DataError(
                        f"解码器返回的块不是 {channels} 声道 PCM16（{len(chunk)} 字节）"
                    )
                fh.writeframes(chunk)
                frames += len(chunk) // (2 * channels)
        if frames == 0:
            raise DataError(f"{path}: 解码结果为空")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return frames


def _validate_source(source: str | Path) -> Path:
    path = Path(source)
    if not path.is_file():
        raise DataError(f"媒体文件不存在或不是文件: {path}")
    return path


def transcode_to_wav(
    source: str | Path,
    dst: str | Path,
    *,
    backend: DecodeBackend,
    rate: int = 16000,
    channels: int = 1,
) -> dict:
    src = _validate_source(source)
    target = Path(dst)
    frames = _write_chunks(target, rate, channels, backend.decode(src, rate, channels))
    return {"path": str(target), "frames": frames, **wav_metrics(target)}
