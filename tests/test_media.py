from __future__ import annotations

import struct

import pytest

from extractvoice.errors import DataError, MissingExtraError
from extractvoice.media import AvBackend, transcode_to_wav
from extractvoice.wavio import read_mono16


class FakeBackend:
    def __init__(self, fail_after=None, bad_chunk=False):
        self.calls = []
        self.fail_after = fail_after
        self.bad_chunk = bad_chunk

    def decode(self, source, rate, channels):
        self.calls.append((str(source), rate, channels))
        frames = max(1, int(rate * 0.1))
        if self.bad_chunk:
            yield b"\x00"
            return
        chunk = struct.pack("<h", 1000) * frames * channels
        yield chunk
        if self.fail_after is not None:
            raise RuntimeError("decoder exploded")


def test_transcode_to_wav_for_demucs_vocals(tmp_path):
    source = tmp_path / "vocals.wav"
    source.write_bytes(b"fake")
    dst = tmp_path / "vocals16k.wav"
    backend = FakeBackend()

    report = transcode_to_wav(source, dst, backend=backend, rate=16000, channels=1)

    assert backend.calls == [(str(source), 16000, 1)]
    assert report["sample_rate"] == 16000
    rate, samples = read_mono16(dst)
    assert rate == 16000
    assert len(samples) == 1600


def test_av_backend_reports_missing_extra(monkeypatch):
    def missing():
        raise MissingExtraError("media", "av>=12", "音轨提取")

    monkeypatch.setattr("extractvoice.media._import_av", missing)
    with pytest.raises(MissingExtraError, match="extractvoice\\[media\\]"):
        AvBackend()
