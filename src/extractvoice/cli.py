"""Contract CLI: extractvoice <command> with documented exit codes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .candidate import read_candidates, segment_candidates
from .check import validate_workspace
from .dataset import export_accepts
from .errors import ExtractVoiceError, UsageError
from .labelstore import import_labels, labels_stats
from .media import AvBackend
from .paths import Workspace
from .review_ui import build_offline_review_html, run_review
from .stages import extract_stage, score_stage, separate_stage, transcribe_stage
from .workspace import collect_doctor, init_workspace


def _print(payload, *, as_json: bool, text: str | None = None) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    elif text is not None:
        print(text, flush=True)
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)


def _candidates_path(workspace: Workspace, value: str | None) -> Path:
    return Path(value) if value else workspace.contract_candidates_dir / "candidates.jsonl"


def _labels_path(workspace: Workspace, value: str | None) -> Path:
    return Path(value) if value else workspace.labels_file


def cmd_doctor(args) -> int:
    workspace = Workspace(args.workspace)
    report = collect_doctor(workspace)
    _print(report, as_json=args.json)
    if not report["python_supported"] or not report["writable"]:
        return 1
    return 0


def cmd_init(args) -> int:
    project = init_workspace(
        Workspace(args.path),
        name=args.name,
        language=args.language,
        force=args.force,
    )
    _print(
        {"path": str(Workspace(args.path).root), **project},
        as_json=args.json,
        text=f"initialized: {Workspace(args.path).root}",
    )
    return 0


def cmd_extract(args) -> int:
    workspace = Workspace(args.workspace)
    for value in args.input:
        if str(value).lower().startswith(("http://", "https://", "ftp://", "ftps://")):
            raise UsageError(f"拒绝 URL 输入，只接受本地文件: {value}")
    if args.channels not in (1, 2):
        raise UsageError("--channels 只支持 1 或 2")
    if args.sample_rate <= 0:
        raise UsageError("--sample-rate 必须为正")
    files = extract_stage(
        workspace,
        args.input,
        name=args.name,
        sample_rate=args.sample_rate,
        channels=args.channels,
        force=args.force,
        backend=AvBackend(),
    )
    _print(files, as_json=args.json, text="\n".join(item["wav"] for item in files["files"]))
    return 0


def cmd_separate(args) -> int:
    workspace = Workspace(args.workspace)
    device = args.device
    warning = None
    if device == "auto":
        device = "cpu"
        warning = "device auto resolved to cpu (optional backend; not verified)"
    report = separate_stage(
        workspace,
        args.input,
        name=args.name,
        model_dir=args.model_dir,
        device=device,
        force=args.force,
    )
    if warning:
        report["warning"] = warning
    _print(
        report,
        as_json=args.json,
        text=f"vocals: {workspace.root / report['outputs']['vocals']['path']}",
    )
    return 0


def cmd_transcribe(args) -> int:
    workspace = Workspace(args.workspace)
    result = transcribe_stage(
        workspace,
        args.input,
        name=args.name,
        model_dir=args.model_dir,
        language=args.language,
        device=args.device,
        beam_size=args.beam_size,
        vad_filter=args.vad_filter,
        force=args.force,
    )
    _print(result, as_json=args.json, text=result["path"])
    if result.get("warning"):
        print(result["warning"], file=sys.stderr)
    return 0


def cmd_segment(args) -> int:
    workspace = Workspace(args.workspace)
    out = Path(args.out) if args.out else workspace.contract_candidates_dir / "candidates.jsonl"
    clips = Path(args.clips_dir) if args.clips_dir else workspace.contract_clips_dir
    report = segment_candidates(
        workspace,
        audio_path=args.audio,
        transcript_path=args.transcript,
        out_path=out,
        clips_dir=clips,
        min_ms=args.min_ms,
        max_ms=args.max_ms,
        pad_ms=args.pad_ms,
        source_name=args.name,
        force=args.force,
    )
    _print(
        {key: report[key] for key in ("counts", "dropped", "warnings")},
        as_json=args.json,
        text=f"candidates: {report['counts']['candidates']} -> {out}",
    )
    for warning in report["warnings"]:
        print(warning, file=sys.stderr)
    return 0


def cmd_score(args) -> int:
    workspace = Workspace(args.workspace)
    out = Path(args.out) if args.out else workspace.contract_candidates_dir / "candidates.scored.jsonl"
    result = score_stage(
        workspace,
        candidates_path=args.candidates,
        reference_paths=args.reference,
        out_path=out,
        model_dir=args.model_dir,
        device=args.device,
        force=args.force,
    )
    _print(result, as_json=args.json, text=f"scored: {result['count']} -> {result['out']}")
    return 0


def cmd_review(args) -> int:
    workspace = Workspace(args.workspace)
    candidates = _candidates_path(workspace, args.candidates)
    labels = _labels_path(workspace, args.labels)

    def on_ready(url: str, labels_path: Path) -> None:
        payload = {"url": url, "labels": str(labels_path), "candidates": str(candidates)}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        else:
            print(f"review: {url}", flush=True)
            print(f"labels: {labels_path}", flush=True)
            print("similarity is ranking only, not speaker verification.", flush=True)
            print("press Ctrl+C to stop.", flush=True)

    run_review(
        candidates,
        labels,
        reviewer=args.reviewer,
        port=args.port,
        open_browser=not args.no_browser,
        on_ready=on_ready,
        workspace=workspace,
    )
    return 0


def cmd_review_html(args) -> int:
    workspace = Workspace(args.workspace)
    result = build_offline_review_html(
        _candidates_path(workspace, args.candidates),
        _labels_path(workspace, args.labels),
        args.out,
        workspace=workspace,
        reviewer=args.reviewer,
        force=args.force,
    )
    _print(result, as_json=args.json, text=result["path"])
    return 0


def cmd_labels_import(args) -> int:
    workspace = Workspace(args.workspace)
    candidates = None
    if args.candidates:
        candidates = read_candidates(args.candidates, workspace=workspace, check_audio=False)
    result = import_labels(
        args.input,
        _labels_path(workspace, args.labels),
        candidates=candidates,
        reviewer=args.reviewer,
        dry_run=args.dry_run,
    )
    _print(result, as_json=args.json)
    return 0


def cmd_labels_stats(args) -> int:
    workspace = Workspace(args.workspace)
    candidates = None
    if args.candidates:
        candidates = read_candidates(args.candidates, workspace=workspace, check_audio=False)
    stats = labels_stats(_labels_path(workspace, args.labels), candidates=candidates)
    _print(stats, as_json=args.json)
    return 0


def cmd_export(args) -> int:
    workspace = Workspace(args.workspace)
    result = export_accepts(
        workspace,
        candidates_path=args.candidates,
        labels_path=_labels_path(workspace, args.labels),
        out_dir=args.out,
        force=args.force,
        allow_empty_text=args.allow_empty_text,
        dry_run=args.dry_run,
    )
    _print(
        result,
        as_json=args.json,
        text=f"exported: {result['counts']['exported']} -> {result['out_dir']}",
    )
    return 0


def cmd_validate(args) -> int:
    workspace = Workspace(args.workspace)
    report = validate_workspace(
        workspace,
        candidates_path=args.candidates,
        labels_path=args.labels,
        export_dir=args.export,
        strict=args.strict,
    )
    _print(report, as_json=args.json)
    if report["errors"]:
        return 4
    if args.strict and report["warnings"]:
        return 4
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="extractvoice",
        description="Local, character-agnostic voice candidate extraction and human review",
    )
    parser.add_argument("--workspace", default=".", help="workspace root (default: current directory)")
    parser.add_argument("--json", action="store_true", help="print one JSON object to stdout")
    parser.add_argument("--version", action="version", version=f"extractvoice {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor")
    doctor.set_defaults(func=cmd_doctor)

    init = sub.add_parser("init")
    init.add_argument("path")
    init.add_argument("--name", default=None)
    init.add_argument("--language", default="ja")
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init)

    extract = sub.add_parser("extract")
    extract.add_argument("--input", action="append", required=True)
    extract.add_argument("--name", default=None)
    extract.add_argument("--sample-rate", type=int, default=16000)
    extract.add_argument("--channels", type=int, default=1)
    extract.add_argument("--force", action="store_true")
    extract.set_defaults(func=cmd_extract)

    separate = sub.add_parser("separate")
    separate.add_argument("--input", required=True)
    separate.add_argument("--name", default=None)
    separate.add_argument("--model-dir", required=True)
    separate.add_argument("--device", choices=("auto", "cpu", "cuda", "mps"), default="cpu")
    separate.add_argument("--force", action="store_true")
    separate.set_defaults(func=cmd_separate)

    transcribe = sub.add_parser("transcribe")
    transcribe.add_argument("--input", required=True)
    transcribe.add_argument("--model-dir", required=True)
    transcribe.add_argument("--name", default=None)
    transcribe.add_argument("--language", default="ja")
    transcribe.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    transcribe.add_argument("--beam-size", type=int, default=5)
    transcribe.add_argument("--vad-filter", action="store_true")
    transcribe.add_argument("--force", action="store_true")
    transcribe.set_defaults(func=cmd_transcribe)

    segment = sub.add_parser("segment")
    segment.add_argument("--audio", required=True)
    segment.add_argument("--transcript", required=True)
    segment.add_argument("--out", default=None)
    segment.add_argument("--clips-dir", default=None)
    segment.add_argument("--min-ms", type=int, default=800)
    segment.add_argument("--max-ms", type=int, default=10000)
    segment.add_argument("--pad-ms", type=int, default=150)
    segment.add_argument("--name", default=None)
    segment.add_argument("--force", action="store_true")
    segment.set_defaults(func=cmd_segment)

    score = sub.add_parser("score")
    score.add_argument("--candidates", required=True)
    score.add_argument("--reference", action="append", default=[])
    score.add_argument("--model-dir", required=True)
    score.add_argument("--out", default=None)
    score.add_argument("--device", choices=("auto", "cpu", "cuda"), default="cpu")
    score.add_argument("--force", action="store_true")
    score.set_defaults(func=cmd_score)

    review = sub.add_parser("review")
    review.add_argument("--candidates", required=True)
    review.add_argument("--labels", default=None)
    review.add_argument("--port", type=int, default=0)
    review.add_argument("--no-browser", action="store_true")
    review.add_argument("--reviewer", default="local")
    review.set_defaults(func=cmd_review)

    review_html = sub.add_parser("review-html")
    review_html.add_argument("--candidates", required=True)
    review_html.add_argument("--labels", default=None)
    review_html.add_argument("--out", required=True)
    review_html.add_argument("--reviewer", default="local")
    review_html.add_argument("--force", action="store_true")
    review_html.set_defaults(func=cmd_review_html)

    labels = sub.add_parser("labels")
    labels_sub = labels.add_subparsers(dest="labels_command", required=True)
    labels_import = labels_sub.add_parser("import")
    labels_import.add_argument("--input", required=True)
    labels_import.add_argument("--labels", default=None)
    labels_import.add_argument("--candidates", default=None)
    labels_import.add_argument("--reviewer", default="local")
    labels_import.add_argument("--dry-run", action="store_true")
    labels_import.set_defaults(func=cmd_labels_import)
    labels_stats_parser = labels_sub.add_parser("stats")
    labels_stats_parser.add_argument("--labels", default=None)
    labels_stats_parser.add_argument("--candidates", default=None)
    labels_stats_parser.set_defaults(func=cmd_labels_stats)

    export = sub.add_parser("export")
    export.add_argument("--candidates", required=True)
    export.add_argument("--labels", default=None)
    export.add_argument("--out", required=True)
    export.add_argument("--force", action="store_true")
    export.add_argument("--allow-empty-text", action="store_true")
    export.add_argument("--dry-run", action="store_true")
    export.set_defaults(func=cmd_export)

    validate = sub.add_parser("validate")
    validate.add_argument("--candidates", default=None)
    validate.add_argument("--labels", default=None)
    validate.add_argument("--export", default=None)
    validate.add_argument("--strict", action="store_true")
    validate.set_defaults(func=cmd_validate)

    return parser


def _configure_stdio() -> None:
    """Make JSON/CLI output UTF-8 regardless of the Windows console code page."""
    for stream in (sys.stdout, sys.stderr):
        try:
            encoding = (getattr(stream, "encoding", "") or "").lower()
            if encoding not in ("utf-8", "utf8"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    raw = list(sys.argv[1:] if argv is None else argv)
    if "--version" in raw:
        print(f"extractvoice {__version__}", flush=True)
        return 0
    json_flag = "--json" in raw
    raw = [item for item in raw if item != "--json"]
    workspace_value = None
    cleaned = []
    index = 0
    while index < len(raw):
        item = raw[index]
        if item == "--workspace":
            if index + 1 >= len(raw):
                print("usage error: --workspace 缺少值", file=sys.stderr)
                return 2
            workspace_value = raw[index + 1]
            index += 2
            continue
        if item.startswith("--workspace="):
            workspace_value = item.split("=", 1)[1]
            index += 1
            continue
        cleaned.append(item)
        index += 1
    parser = build_parser()
    args = parser.parse_args(cleaned)
    if workspace_value is not None:
        args.workspace = workspace_value
    args.json = json_flag or getattr(args, "json", False)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 5
    except ExtractVoiceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
