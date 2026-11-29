from __future__ import annotations

import struct
import wave
from array import array

import pytest

from extractvoice.errors import DataError
from extractvoice.wavio import (
    cut_wav,
    read_mono16,
    wav_info,
    wav_metrics,
    write_mono16,
)


def test_wav_info_and_metrics_for_mono_pcm16(wav_factory):
    path = wav_factory(seconds=0.5, constant=32767)
    info = wav_info(path)
    assert info == {
        "sample_rate": 16000,
        "channels": 1,
        "sample_width_bits": 16,
        "frames": 8000,
        "duration_s": 0.5,
    }
    metrics = wav_metrics(path)
    assert metrics["peak_dbfs"] == pytest.approx(0.0, abs=0.01)
    assert metrics["duration_s"] == 0.5
    assert metrics["clip_ratio"] == 1.0
    assert len(metrics["sha256"]) == 64


def test_read_mono16_returns_samples(wav_factory):
    path = wav_factory(seconds=0.01, constant=1000)
    rate, samples = read_mono16(path)

    assert rate == 16000
    assert isinstance(samples, array)
    assert len(samples) == 160
    assert set(samples) == {1000}


def test_read_mono16_rejects_stereo_and_other_sample_widths(tmp_path):
    stereo = tmp_path / "stereo.wav"
    with wave.open(str(stereo), "wb") as fh:
        fh.setnchannels(2)
        fh.setsampwidth(2)
        fh.setframerate(16000)
        fh.writeframes(b"\x00\x00" * 20)
    with pytest.raises(DataError, match="mono"):
        read_mono16(stereo)

    wide = tmp_path / "wide.wav"
    with wave.open(str(wide), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(3)
        fh.setframerate(16000)
        fh.writeframes(b"\x00\x00\x00" * 10)
    with pytest.raises(DataError, match="16-bit"):
        read_mono16(wide)


def test_write_mono16_roundtrip(tmp_path):
    path = tmp_path / "中文 输出.wav"
    samples = array("h", [0, 100, -100, 32767, -32768])

    write_mono16(path, 16000, samples)

    rate, got = read_mono16(path)
    assert rate == 16000
    assert list(got) == list(samples)


def test_cut_wav_clamps_bounds_and_applies_fade(wav_factory, tmp_path):
    src = wav_factory(seconds=1.0, constant=10000)
    dst = tmp_path / "cut.wav"

    result = cut_wav(src, dst, 0.25, 2.0, fade_ms=10)

    assert result["start_s"] == 0.25
    assert result["end_s"] == 1.0
    assert result["duration_s"] == 0.75
    rate, samples = read_mono16(dst)
    assert rate == 16000
    assert len(samples) == 12000
    assert samples[0] == 0
    assert samples[-1] == 0
    assert max(samples) == 10000


def test_cut_wav_without_fade_preserves_samples(wav_factory, tmp_path):
    src = wav_factory(seconds=0.5, constant=1234)
    dst = tmp_path / "nofade.wav"

    cut_wav(src, dst, 0.1, 0.2, fade_ms=0)

    _, samples = read_mono16(dst)
    assert set(samples) == {1234}


def test_cut_wav_rejects_invalid_range_and_non_pcm16(wav_factory, tmp_path):
    src = wav_factory(seconds=0.5)
    with pytest.raises(DataError):
        cut_wav(src, tmp_path / "x.wav", 0.4, 0.4)
    with pytest.raises(DataError):
        cut_wav(src, tmp_path / "x.wav", -0.1, 0.2)

    wide = tmp_path / "wide.wav"
    with wave.open(str(wide), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(3)
        fh.setframerate(16000)
        fh.writeframes(b"\x00\x00\x00" * 100)
    with pytest.raises(DataError, match="16-bit"):
        cut_wav(wide, tmp_path / "y.wav", 0.0, 0.1)


def test_cut_wav_preserves_stereo_channels(wav_factory, tmp_path):
    src = wav_factory(seconds=0.2, channels=2, constant=500)
    dst = tmp_path / "stereo_cut.wav"

    cut_wav(src, dst, 0.0, 0.1, fade_ms=0)

    info = wav_info(dst)
    assert info["channels"] == 2
    assert info["frames"] == 1600




def test_wav_info_and_read_reject_truncated_data(wav_factory):
    path = wav_factory(seconds=0.5, constant=1000)
    raw = path.read_bytes()
    path.write_bytes(raw[: len(raw) // 2])

    with pytest.raises(DataError, match="截断|truncat|帧"):
        wav_info(path)
    with pytest.raises(DataError):
        read_mono16(path)


def test_zero_frame_wav_is_rejected(tmp_path):
    empty = tmp_path / "empty.wav"
    with wave.open(str(empty), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(16000)
        fh.writeframes(b"")

    with pytest.raises(DataError):
        wav_info(empty)
    with pytest.raises(DataError):
        wav_metrics(empty)


def test_cut_wav_rejects_truncated_source_without_output(wav_factory, tmp_path):
    path = wav_factory(seconds=0.5, constant=1000)
    raw = path.read_bytes()
    path.write_bytes(raw[: len(raw) // 2])
    dst = tmp_path / "out.wav"
    with pytest.raises(DataError):
        cut_wav(path, dst, 0.0, 0.2)
    assert not dst.exists()
