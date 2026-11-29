"""Optional stage wrappers: extract, separate, transcribe, score."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import __version__
from .asr import load_wav_float32, make_whisper_model, run_asr_stage
from .candidate import read_candidates, write_candidates
from .errors import DataError, MissingExtraError, UsageError, ValidationError
from .jsonio import sha256_file, utc_now, write_json
from .media import AvBackend, transcode_to_wav
from .paths import Workspace, ensure_not_protected, name_key, portable_name, validate_output_path
from .separation import run_demucs
from .speaker import SpeechBrainEmbedder, cosine
from .wavio import read_mono16, wav_info, wav_metrics

URL_PREFIXES = ("http://", "https://", "ftp://", "ftps://")


def resolve_device(requested: str) -> str:
    if requested != "auto":
        return requested
    try:
        import torch  # type: ignore

        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:  # noqa: BLE001 - optional dependency or driver failure
        return "cpu"


def _ensure_16k_mono(
    workspace: Workspace,
    audio: Path,
    *,
    backend=None,
    stage: str = "音轨提取",
) -> tuple[Path, Path | None]:
    info = wav_info(audio)
    if info["sample_rate"] == 16000 and info["channels"] == 1:
        return audio, None
    if backend is None:
        try:
            backend = AvBackend()
        except MissingExtraError:
            raise MissingExtraError(
                "media", "av>=12", f"{stage}前重采样到 16k mono"
            ) from None
    workspace.work_dir.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        dir=workspace.work_dir, prefix=".tmp-16k-", suffix=".wav"
    )
    os.close(fd)
    temp = Path(temp_name)
    try:
        transcode_to_wav(audio, temp, backend=backend, rate=16000, channels=1)
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    return temp, temp


def _local_model_dir(value: str | Path | None, extra: str, suffixes=None) -> Path:
    if value is None:
        raise MissingExtraError(extra, f"{extra} local model", "this command")
    path = Path(value).expanduser().resolve()
    if not path.is_dir() or not any(path.iterdir()):
        raise MissingExtraError(
            extra,
            f"{extra} local model",
            f"本地模型目录不存在或不完整 ({path}); 本工具不下载模型",
        )
    if suffixes and not any(
        item.is_file() and item.suffix.lower() in suffixes for item in path.rglob("*")
    ):
        raise MissingExtraError(
            extra,
            f"{extra} local model",
            f"本地模型目录中没有可识别的权重文件 ({path}); 本工具不下载模型",
        )
    return path


def extract_stage(
    workspace: Workspace,
    inputs,
    *,
    name: str | None = None,
    sample_rate: int = 16000,
    channels: int = 1,
    force: bool = False,
    backend,
) -> dict:
    raw_sources = [str(value) for value in inputs]
    for text in raw_sources:
        if text.lower().startswith(URL_PREFIXES):
            raise UsageError(f"拒绝 URL 输入，只接受本地文件: {text}")
    sources = [Path(text) for text in raw_sources]
    if not sources:
        raise UsageError("至少需要一个 --input")
    for source in sources:
        if not source.is_file():
            raise ValidationError(f"输入文件不存在或不是文件: {source}")
    if name and len(sources) != 1:
        raise UsageError("--name 只能与单个 --input 一起使用")
    stem_names = [name or portable_name(source.stem, "audio") for source in sources]
    stem_keys = [name_key(portable_name(item, "audio")) for item in stem_names]
    if len(set(stem_keys)) != len(stem_keys):
        raise UsageError("输入文件名称冲突（含大小写/NFC），请用 --name 显式指定")
    if sample_rate <= 0 or channels not in (1, 2):
        raise UsageError("sample_rate 必须为正，channels 只支持 1 或 2")
    workspace.audio_dir.mkdir(parents=True, exist_ok=True)
    protected = [*sources, workspace.project_file, workspace.labels_file]
    for output_name in stem_names:
        output_name = portable_name(output_name, "audio")
        ensure_not_protected(
            workspace.audio_dir / f"{output_name}.wav", protected, "提取输出"
        )
        ensure_not_protected(
            workspace.audio_dir / f"{output_name}.json", protected, "提取输出"
        )
    files = []
    for source, output_name in zip(sources, stem_names):
        output_name = portable_name(output_name, "audio")
        wav = workspace.audio_dir / f"{output_name}.wav"
        sidecar = workspace.audio_dir / f"{output_name}.json"
        if (wav.exists() or sidecar.exists()) and not force:
            raise ValidationError(f"输出已存在: {wav}（使用 --force）")
        metrics = transcode_to_wav(
            source, wav, backend=backend, rate=sample_rate, channels=channels
        )
        info = wav_info(wav)
        payload = {
            "schema_version": 1,
            "name": output_name,
            "source_name": source.name,
            "duration_ms": int(round(info["duration_s"] * 1000)),
            "sample_rate": info["sample_rate"],
            "channels": info["channels"],
            "sample_width_bytes": info["sample_width_bits"] // 8,
            "wav_sha256": sha256_file(wav),
            "created_at": utc_now(),
            "tool_version": __version__,
        }
        write_json(sidecar, payload)
        files.append({"name": output_name, "wav": str(wav), "sidecar": str(sidecar), **payload})
    return {"files": files}


def separate_stage(
    workspace: Workspace,
    audio_path: str | Path,
    *,
    name: str | None = None,
    model_dir: str | Path | None = None,
    model: str = "htdemucs",
    device: str = "cpu",
    force: bool = False,
    runner=None,
    available: bool | None = None,
    python: str | None = None,
) -> dict:
    model_path = _local_model_dir(
        model_dir,
        "separate",
        suffixes={".th", ".yaml"},
    )
    audio = Path(audio_path)
    if not audio.is_file():
        raise ValidationError(f"输入 WAV 不存在: {audio}")
    try:
        input_rel = workspace.relative(audio)
    except UsageError:
        raise ValidationError(
            f"separate 输入必须位于工作区内，以免产生无法溯源的半成品: {audio}"
        ) from None
    output_name = portable_name(name or audio.stem, "stem")
    target = workspace.stems_dir / output_name
    vocals = target / "vocals.wav"
    no_vocals = target / "no_vocals.wav"
    protected = [audio, workspace.project_file, workspace.labels_file]
    for output in (vocals, no_vocals, target / "separate.json"):
        ensure_not_protected(output, protected, "分离输出")
    if vocals.exists() and not force:
        raise ValidationError(f"分离结果已存在: {target}（使用 --force）")
    temp = target / ".demucs"
    report = run_demucs(
        audio,
        temp,
        model=model,
        device=device,
        python=python,
        runner=runner,
        available=available,
        repo=model_path,
    )
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(report["vocals_path"], vocals)
    copied_no_vocals = None
    if report["no_vocals"]["exists"]:
        shutil.copy2(report["no_vocals_path"], no_vocals)
        copied_no_vocals = no_vocals
    try:
        shutil.rmtree(temp)
    except OSError:
        pass
    try:
        model_rel = workspace.relative(model_path)
    except UsageError:
        model_rel = model_path.name
    payload = {
        "schema_version": 1,
        "created_at": utc_now(),
        "tool_version": __version__,
        "model": model,
        "model_dir": model_rel,
        "device": device,
        "input": input_rel,
        "input_sha256": sha256_file(audio),
        "outputs": {
            "vocals": {"path": workspace.relative(vocals), **wav_metrics(vocals)},
            "no_vocals": (
                {"path": workspace.relative(no_vocals), **wav_metrics(no_vocals)}
                if copied_no_vocals
                else None
            ),
        },
    }
    write_json(target / "separate.json", payload)
    return payload


def transcribe_stage(
    workspace: Workspace,
    audio_path: str | Path,
    *,
    name: str | None = None,
    model_dir: str | Path | None = None,
    language: str = "ja",
    device: str = "auto",
    beam_size: int = 5,
    vad_filter: bool = False,
    force: bool = False,
    factory=None,
    load_audio=None,
    backend=None,
) -> dict:
    model_path = _local_model_dir(model_dir, "asr")
    original_audio = Path(audio_path)
    if not original_audio.is_file():
        raise ValidationError(f"输入 WAV 不存在: {original_audio}")
    original_sha = sha256_file(original_audio)
    original_info = wav_info(original_audio)
    output_name = portable_name(name or original_audio.stem, "transcript")
    out = workspace.transcripts_dir / f"{output_name}.json"
    ensure_not_protected(
        out, [original_audio, workspace.project_file, workspace.labels_file], "转写输出"
    )
    if out.exists() and not force:
        raise ValidationError(f"转写结果已存在: {out}（使用 --force）")
    audio, temp_audio = _ensure_16k_mono(
        workspace, original_audio, backend=backend, stage="转写"
    )
    if factory is None:
        def factory(model_ref, device_name, compute_type):
            return make_whisper_model(
                str(model_path),
                device=device_name,
                compute_type=compute_type,
                local_files_only=True,
            )
    try:
        payload = run_asr_stage(
            audio,
            model_ref=str(model_path),
            factory=factory,
            load_audio=load_audio or load_wav_float32,
            language="auto" if language == "auto" else language,
            beam_size=beam_size,
            vad=vad_filter,
            device=device,
        )
    finally:
        if temp_audio is not None:
            try:
                temp_audio.unlink()
            except OSError:
                pass
    success = next(
        (attempt for attempt in reversed(payload["device_attempts"]) if attempt["status"] == "ok"),
        {"device": "unknown"},
    )
    segments = []
    for segment in payload["segments"]:
        segments.append(
            {
                "start_ms": int(round(segment["start"] * 1000)),
                "end_ms": int(round(segment["end"] * 1000)),
                "text": segment["text"],
                "words": [
                    {
                        "start_ms": int(round(word["start"] * 1000)),
                        "end_ms": int(round(word["end"] * 1000)),
                        "text": word["word"],
                    }
                    for word in segment.get("words", [])
                ]
                or None,
            }
        )
    result = {
        "schema_version": 1,
        "source_sha256": original_sha,
        "duration_ms": int(round(original_info["duration_s"] * 1000)),
        "language": payload["meta"]["language"] or language,
        "language_probability": payload["meta"]["language_probability"],
        "model": model_path.name,
        "device": success["device"],
        "segments": segments,
        "words": None,
        "created_at": utc_now(),
        "tool_version": __version__,
    }
    write_json(out, result)
    if not segments:
        result["warning"] = "no speech segments"
    return {"path": str(out), **result}


def score_stage(
    workspace: Workspace,
    *,
    candidates_path: str | Path,
    reference_paths,
    out_path: str | Path,
    model_dir: str | Path | None = None,
    device: str = "cpu",
    force: bool = False,
    embedder=None,
    backend=None,
) -> dict:
    if not reference_paths:
        raise ValidationError("至少需要一个 --reference")
    if embedder is None:
        model_path = _local_model_dir(model_dir, "speaker")
        try:
            embedder = SpeechBrainEmbedder(model_path, device=resolve_device(device))
        except MissingExtraError:
            raise
        except Exception as exc:  # noqa: BLE001 - readable local model failure
            raise DataError(f"评分模型加载失败: {exc}") from None
    input_path = Path(candidates_path)
    output_path = validate_output_path(workspace, out_path, {".jsonl"}, "评分输出")
    if output_path.resolve() == input_path.resolve():
        raise ValidationError("--out 不能与输入候选清单相同")
    protected = [
        input_path,
        workspace.project_file,
        workspace.labels_file,
        *[Path(item) for item in reference_paths],
    ]
    ensure_not_protected(output_path, protected, "评分输出")
    if output_path.exists() and not force:
        raise ValidationError(f"输出已存在: {output_path}（使用 --force）")
    candidates = read_candidates(input_path, workspace=workspace, check_audio=True)
    ensure_not_protected(
        output_path,
        [workspace.root / row["audio_path"] for row in candidates],
        "评分输出",
    )
    references = []
    ids = set()
    temporary = []
    try:
        for reference_path in reference_paths:
            path = Path(reference_path)
            if not path.is_file():
                raise ValidationError(f"参考音频不存在: {path}")
            info = wav_info(path)
            if info["duration_s"] < 0.5:
                raise ValidationError(f"参考音频不足 0.5s: {path}")
            audio16, temp = _ensure_16k_mono(
                workspace, path, backend=backend, stage="评分"
            )
            if temp is not None:
                temporary.append(temp)
            _, samples = read_mono16(audio16, expected_rate=16000)
            reference_id = portable_name(path.stem, "reference")
            if reference_id in ids:
                index = 2
                while f"{reference_id}-{index}" in ids:
                    index += 1
                reference_id = f"{reference_id}-{index}"
            ids.add(reference_id)
            try:
                embedding = embedder.embed(samples, 16000)
            except MissingExtraError:
                raise
            except Exception as exc:  # noqa: BLE001 - readable backend failure
                raise DataError(f"评分推理失败: {exc}") from None
            references.append((reference_id, embedding))
        if not references:
            raise ValidationError("至少需要一个 --reference")
        scored = []
        for candidate in candidates:
            audio = workspace.root / candidate["audio_path"]
            audio16, temp = _ensure_16k_mono(
                workspace, audio, backend=backend, stage="评分"
            )
            if temp is not None:
                temporary.append(temp)
            _, samples = read_mono16(audio16, expected_rate=16000)
            try:
                vector = embedder.embed(samples, 16000)
            except MissingExtraError:
                raise
            except Exception as exc:  # noqa: BLE001 - readable backend failure
                raise DataError(f"评分推理失败: {exc}") from None
            scores = [
                {
                    "reference_id": reference_id,
                    "similarity": round(cosine(vector, embedding), 4),
                }
                for reference_id, embedding in references
            ]
            best = max(scores, key=lambda item: item["similarity"])
            row = dict(candidate)
            row.update(
                {
                    "similarity": best["similarity"],
                    "reference_id": best["reference_id"],
                    "score_kind": "ranking_only",
                    "reference_scores": scores,
                }
            )
            scored.append(row)
    finally:
        for temp in temporary:
            try:
                temp.unlink()
            except OSError:
                pass
    write_candidates(output_path, scored)
    return {
        "count": len(scored),
        "references": len(references),
        "out": str(output_path),
        "max_similarity": max((row["similarity"] for row in scored), default=None),
    }
