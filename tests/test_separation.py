from __future__ import annotations

from pathlib import Path

import pytest

from extractvoice.errors import DataError, MissingExtraError, UsageError
from extractvoice.separation import build_demucs_command, run_demucs


def test_build_demucs_command_is_deterministic(tmp_path):
    cmd = build_demucs_command(
        python="C:/Python/python.exe",
        input_wav=tmp_path / "native.wav",
        out_dir=tmp_path / "demucs",
        model="htdemucs",
        device="cpu",
    )
    assert cmd[:4] == ["C:/Python/python.exe", "-m", "demucs.separate", "--two-stems=vocals"]
    assert "-n" in cmd and cmd[cmd.index("-n") + 1] == "htdemucs"
    assert "-d" in cmd and cmd[cmd.index("-d") + 1] == "cpu"
    assert cmd[-1] == str(tmp_path / "native.wav")
    assert "{track}/{stem}.{ext}" in cmd


def test_build_demucs_command_rejects_bad_device(tmp_path):
    with pytest.raises(UsageError):
        build_demucs_command(
            python="python",
            input_wav=tmp_path / "a.wav",
            out_dir=tmp_path / "d",
            model="htdemucs",
            device="quantum",
        )


def test_run_demucs_records_command_and_finds_vocals(tmp_path, wav_factory):
    input_wav = wav_factory("native.wav", seconds=0.1)
    out_dir = tmp_path / "demucs"
    calls = []

    def runner(cmd, check):
        calls.append((cmd, check))
        target = out_dir / "htdemucs" / "1_native" / "vocals.wav"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(input_wav.read_bytes())
        (target.parent / "no_vocals.wav").write_bytes(b"other")

    report = run_demucs(
        input_wav,
        out_dir,
        model="htdemucs",
        device="cpu",
        runner=runner,
        python="python",
        available=True,
    )

    assert calls and calls[0][1] is True
    assert report["vocals"]["exists"] is True
    assert report["no_vocals"]["exists"] is True
    assert report["model"] == "htdemucs"
    assert report["vocals_path"].endswith("vocals.wav")


def test_run_demucs_requires_extra(tmp_path):
    with pytest.raises(MissingExtraError, match="extractvoice\\[separate\\]"):
        run_demucs(
            tmp_path / "native.wav",
            tmp_path / "d",
            available=False,
            runner=lambda *a, **k: None,
        )


def test_run_demucs_reports_missing_output(tmp_path, wav_factory):
    input_wav = wav_factory("native.wav", seconds=0.1)

    with pytest.raises(DataError, match="vocals.wav"):
        run_demucs(
            input_wav,
            tmp_path / "demucs",
            available=True,
            runner=lambda cmd, check: None,
            python="python",
        )
