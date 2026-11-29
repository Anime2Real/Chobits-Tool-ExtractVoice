from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

import pytest


def write_pcm16(
    path: Path,
    *,
    seconds: float = 1.0,
    rate: int = 16000,
    channels: int = 1,
    amplitude: int = 12000,
    constant: int | None = None,
) -> Path:
    """Write a deterministic PCM16 WAV for tests. Chinese/space paths are allowed."""
    total = max(1, int(round(seconds * rate)))
    frames = bytearray()
    for i in range(total):
        value = constant if constant is not None else int(amplitude * math.sin(2 * math.pi * 440 * i / rate))
        for _ in range(channels):
            frames += struct.pack("<h", max(-32768, min(32767, value)))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(channels)
        fh.setsampwidth(2)
        fh.setframerate(rate)
        fh.writeframes(bytes(frames))
    return path


@pytest.fixture
def wav_factory(tmp_path):
    counter = 0

    def make(name: str = "clip.wav", **kwargs) -> Path:
        nonlocal counter
        counter += 1
        return write_pcm16(tmp_path / f"{counter}_{name}", **kwargs)

    return make
