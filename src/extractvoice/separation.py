"""Optional Demucs orchestration, invoked as a subprocess.

The core only builds and supervises the command. Demucs weights are managed by
the upstream package and are never fetched by this project.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

from .errors import DataError, MissingExtraError, UsageError
from .paths import portable_name

DEVICE_RE = re.compile(r"^(cpu|cuda(:\d+)?|mps)$")


def demucs_available() -> bool:
    return importlib.util.find_spec("demucs") is not None


def build_demucs_command(
    *,
    python: str,
    input_wav: str | Path,
    out_dir: str | Path,
    model: str = "htdemucs",
    device: str = "cpu",
    repo: str | Path | None = None,
) -> list[str]:
    if not DEVICE_RE.match(device):
        raise UsageError(f"Demucs device 只支持 cpu / cuda[:N]: {device!r}")
    model_name = portable_name(model, "demucs")
    return [
        python,
        "-m",
        "demucs.separate",
        "--two-stems=vocals",
        "-n",
        model_name,
        "-d",
        device,
        *(["--repo", str(repo)] if repo else []),
        "-o",
        str(out_dir),
        "--filename",
        "{track}/{stem}.{ext}",
        str(input_wav),
    ]


def run_demucs(
    input_wav: str | Path,
    out_dir: str | Path,
    *,
    model: str = "htdemucs",
    device: str = "cpu",
    python: str | None = None,
    runner=None,
    available: bool | None = None,
    repo: str | Path | None = None,
) -> dict:
    if available is None:
        available = demucs_available()
    if not available:
        raise MissingExtraError("separate", "demucs>=4.0", "人声分离")
    source = Path(input_wav)
    if not source.is_file():
        raise DataError(f"待分离音轨不存在: {source}")
    target_dir = Path(out_dir)
    command = build_demucs_command(
        python=python or sys.executable,
        input_wav=source,
        out_dir=target_dir,
        model=model,
        device=device,
        repo=repo,
    )
    try:
        if runner is None:
            subprocess.run(
                command,
                check=True,
                stdout=sys.stderr,
                stderr=sys.stderr,
            )
        else:
            runner(command, check=True)
    except subprocess.CalledProcessError as exc:
        raise DataError(f"Demucs 退出码 {exc.returncode}: {exc}") from None
    vocals = target_dir / model / source.stem / "vocals.wav"
    no_vocals = target_dir / model / source.stem / "no_vocals.wav"
    if not vocals.is_file():
        raise DataError(f"Demucs 未生成预期的 vocals.wav: {vocals}")
    return {
        "command": command,
        "model": model,
        "device": device,
        "input": str(source),
        "out_dir": str(target_dir),
        "vocals_path": str(vocals),
        "vocals": {"path": str(vocals), "exists": True, "bytes": vocals.stat().st_size},
        "no_vocals_path": str(no_vocals),
        "no_vocals": {
            "path": str(no_vocals),
            "exists": no_vocals.is_file(),
            "bytes": no_vocals.stat().st_size if no_vocals.is_file() else 0,
        },
    }
