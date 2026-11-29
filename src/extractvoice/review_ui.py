"""Candidate-based review session, HTTP API, and offline review HTML."""

from __future__ import annotations

import html
import json
import mimetypes
import os
import re
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import __version__
from .candidate import candidate_fingerprint, candidate_is_stale, read_candidates
from .errors import ServiceConflictError, UsageError, ValidationError
from .jsonio import atomic_write_text, sha256_file
from .labelstore import (
    DECISIONS,
    LabelsLock,
    append_label,
    effective_labels,
    labels_stats,
    make_label,
    read_labels,
)
from .paths import Workspace, ensure_not_protected, validate_output_path

MAX_BODY = 16 * 1024
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _escape_json(payload) -> str:
    return (
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _page(candidates: list[dict], labels: dict, *, server_mode: bool, audio_map: dict, reviewer: str, stale_ids=None) -> str:
    embedded_candidates = [
        {
            "candidate_id": row["candidate_id"],
            "source": row["source"],
            "start_ms": row["start_ms"],
            "end_ms": row["end_ms"],
            "duration_ms": row["duration_ms"],
            "transcript": row["transcript"],
            "similarity": row["similarity"],
            "reference_id": row["reference_id"],
            "clip_sha256": row["clip_sha256"],
            "candidate_fingerprint": candidate_fingerprint(row),
            "audio": audio_map[row["candidate_id"]],
        }
        for row in candidates
    ]
    embedded_labels = {}
    for candidate in candidates:
        record = labels.get(candidate["candidate_id"])
        if record:
            embedded_labels[candidate["candidate_id"]] = {
                "decision": record["decision"],
                "note": record["note"],
                "reviewed_at": record["reviewed_at"],
                "reviewer": record["reviewer"],
                "clip_sha256": record["clip_sha256"],
                "candidate_duration_ms": record["candidate_duration_ms"],
                "candidate_fingerprint": record.get("candidate_fingerprint"),
                "stale": candidate_is_stale(candidate, record)
                or candidate["candidate_id"] in (stale_ids or set()),
            }
    template = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>语音候选复核</title>
<style>
  :root { color-scheme: light dark; }
  body { font-family: system-ui, "Segoe UI", "Microsoft YaHei", sans-serif; margin: 0; padding: 20px; background: #f6f6f4; color: #1c1c1c; }
  h1 { font-size: 20px; margin: 0 0 6px; }
  .lead { color: #555; max-width: 1000px; line-height: 1.5; }
  .warn { background: #fff4d6; border: 1px solid #e2c26b; padding: 10px 12px; border-radius: 8px; margin: 10px 0; max-width: 1000px; }
  .bar { position: sticky; top: 0; z-index: 5; background: #f6f6f4ee; padding: 10px 0; border-bottom: 1px solid #ddd; display: flex; gap: 14px; align-items: center; flex-wrap: wrap; }
  button { font: inherit; padding: 6px 12px; border-radius: 6px; border: 1px solid #999; background: #fff; cursor: pointer; }
  button.primary { background: #1f6feb; color: #fff; border-color: #1f6feb; }
  #status { font-size: 13px; color: #555; }
  .card { background: #fff; border: 1px solid #ddd; border-left: 6px solid #999; border-radius: 10px; padding: 12px 14px; margin: 12px 0; max-width: 1000px; }
  .card.stale { border-left-color: #c62828; }
  .card.accept { border-left-color: #2e7d32; }
  .card.reject { border-left-color: #c62828; }
  .card.unsure { border-left-color: #ef6c00; }
  .card header { display: flex; gap: 12px; flex-wrap: wrap; font-size: 13px; color: #444; }
  .text { font-size: 17px; margin: 8px 0 6px; white-space: pre-wrap; }
  .meta { font-size: 12px; color: #666; }
  .stalebox { font-size: 12px; color: #a40000; margin: 4px 0; }
  audio { width: 420px; max-width: 85vw; margin: 8px 0; }
  .choices { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; font-size: 14px; margin-top: 6px; }
  .choices label { display: inline-flex; gap: 4px; align-items: center; }
  .note { width: min(100%, 520px); padding: 5px 8px; border: 1px solid #bbb; border-radius: 6px; font: inherit; margin-top: 8px; }
  .hidden { display: none; }
</style>
</head>
<body>
<h1>语音候选复核</h1>
<p class="lead">工具不判断说话人；相似度仅用于排序，不是说话人确认。只有人工选择 <b>accept</b> 的候选才可能被导出。</p>
<p class="lead">__MODE__ · 复核人：<b>__REVIEWER__</b> · 工具版本 __VERSION__</p>
<div class="warn">相似度字段 <code>score_kind=ranking_only</code>，不是验证结果。音频缺失或哈希不一致时条目标记为 stale，旧 accept 不得导出。</div>
<div class="bar">
  <span id="progress"></span>
  <label><input type="checkbox" id="onlyUnreviewed"> 只看未复核</label>
  <button id="download" class="primary">下载 labels.jsonl</button>
  <span id="status"></span>
</div>
<main id="cards"></main>
<script>
const SERVER_MODE = __SERVER_MODE__;
const REVIEWER = __REVIEWER_JSON__;
const TOOL_VERSION = "__VERSION__";
const CANDIDATES = __CANDIDATES__;
const INITIAL_LABELS = __LABELS__;
const DECISIONS = __DECISIONS__;
const state = {};
for (const candidate of CANDIDATES) {
  const existing = INITIAL_LABELS[candidate.candidate_id];
  state[candidate.candidate_id] = existing ? {
    decision: existing.decision, note: existing.note || "", reviewed_at: existing.reviewed_at,
    reviewer: existing.reviewer, stale: Boolean(existing.stale),
    clip_sha256: existing.clip_sha256, candidate_duration_ms: existing.candidate_duration_ms,
    candidate_fingerprint: existing.candidate_fingerprint
  } : {decision: "unreviewed", note: "", reviewed_at: null, reviewer: REVIEWER, stale: false,
       clip_sha256: null, candidate_duration_ms: null, candidate_fingerprint: null};
}
function esc(value) {
  return String(value).replace(/[&<>"']/g, function (ch) {
    return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch];
  });
}
function cardHtml(candidate) {
  const current = state[candidate.candidate_id];
  const choices = DECISIONS.map(function (decision) {
    return '<label><input type="radio" name="d_' + esc(candidate.candidate_id) + '" value="' +
      esc(decision) + '"' + (current.decision === decision ? " checked" : "") + "> " + esc(decision) + "</label>";
  }).join("");
  const similarity = candidate.similarity === null ? "null" : Number(candidate.similarity).toFixed(4);
  return '<article class="card ' + esc(current.decision) + (current.stale ? " stale" : "") +
    '" data-id="' + esc(candidate.candidate_id) + '">' +
    "<header><b>" + esc(candidate.candidate_id) + "</b><span>source " + esc(candidate.source) +
    "</span><span>" + Number(candidate.start_ms / 1000).toFixed(2) + "–" +
    Number(candidate.end_ms / 1000).toFixed(2) + "s · " + Number(candidate.duration_ms / 1000).toFixed(2) +
    "s</span><span>similarity " + similarity + " (" + esc(candidate.reference_id || "—") +
    "; ranking only, not speaker verification)</span></header>" +
    '<p class="text">' + esc(candidate.transcript || "(无转写文本)") + "</p>" +
    (current.stale ? '<div class="stalebox">stale：候选 WAV 缺失/哈希变化，或标签内容过期；旧 accept 不可导出。</div>' : "") +
    '<audio controls preload="none" src="' + esc(candidate.audio) + '"></audio>' +
    '<div class="choices">' + choices + "</div>" +
    '<input class="note" data-note placeholder="备注（可选）" maxlength="2000" value="' + esc(current.note) + '">' +
    "</article>";
}
const cards = document.getElementById("cards");
cards.innerHTML = CANDIDATES.map(cardHtml).join("");
document.querySelectorAll("audio").forEach(function (audio) {
  audio.addEventListener("error", function () {
    const box = document.createElement("div");
    box.className = "stalebox";
    box.textContent = "音频加载失败或已缺失";
    audio.after(box);
  });
});
const onlyUnreviewed = document.getElementById("onlyUnreviewed");
const progress = document.getElementById("progress");
const statusEl = document.getElementById("status");
function refresh() {
  const done = CANDIDATES.filter(function (c) { return state[c.candidate_id].decision !== "unreviewed"; }).length;
  progress.textContent = "已复核 " + done + " / " + CANDIDATES.length;
  for (const candidate of CANDIDATES) {
    const card = document.querySelector('[data-id="' + candidate.candidate_id + '"]');
    if (card) card.classList.toggle("hidden", onlyUnreviewed.checked && state[candidate.candidate_id].decision === "unreviewed");
  }
}
function applyRecord(candidate, record) {
  state[candidate.candidate_id] = {
    decision: record.decision, note: record.note || "", reviewed_at: record.reviewed_at,
    reviewer: record.reviewer, stale: false,
    clip_sha256: record.clip_sha256, candidate_duration_ms: record.candidate_duration_ms,
    candidate_fingerprint: record.candidate_fingerprint
  };
  const card = document.querySelector('[data-id="' + candidate.candidate_id + '"]');
  if (card) {
    card.className = "card " + record.decision;
    const box = card.querySelector(".stalebox");
    if (box) box.remove();
  }
  refresh();
}
function recordFor(candidate) {
  const current = state[candidate.candidate_id];
  return {
    schema_version: 1,
    candidate_id: candidate.candidate_id,
    decision: current.decision,
    reviewed_at: current.reviewed_at || new Date().toISOString(),
    reviewer: current.reviewer || REVIEWER,
    note: current.note || "",
    clip_sha256: current.clip_sha256 || candidate.clip_sha256,
    candidate_duration_ms: current.candidate_duration_ms || candidate.duration_ms,
    candidate_fingerprint: current.clip_sha256
      ? (current.candidate_fingerprint || null)
      : candidate.candidate_fingerprint,
    similarity_at_review: candidate.similarity,
    tool_version: TOOL_VERSION
  };
}
function save(candidate, refreshHash) {
  const card = document.querySelector('[data-id="' + candidate.candidate_id + '"]');
  const checked = card.querySelector('input[type="radio"]:checked');
  if (!checked) return;
  const previous = Object.assign({}, state[candidate.candidate_id]);
  state[candidate.candidate_id].decision = checked.value;
  state[candidate.candidate_id].note = card.querySelector("[data-note]").value;
  if (refreshHash) {
    state[candidate.candidate_id].clip_sha256 = candidate.clip_sha256;
    state[candidate.candidate_id].candidate_duration_ms = candidate.duration_ms;
    state[candidate.candidate_id].candidate_fingerprint = candidate.candidate_fingerprint;
    state[candidate.candidate_id].stale = false;
  }
  if (!SERVER_MODE) {
    state[candidate.candidate_id].reviewed_at = new Date().toISOString();
    state[candidate.candidate_id].reviewer = REVIEWER;
    refresh();
    statusEl.textContent = "已保存在浏览器内存；请下载 labels.jsonl 后显式导入";
    return;
  }
  statusEl.textContent = "保存中…";
  fetch("/api/labels", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({candidate_id: candidate.candidate_id, decision: checked.value,
      note: state[candidate.candidate_id].note})
  }).then(function (response) {
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json();
  }).then(function (payload) {
    applyRecord(candidate, payload.label);
    statusEl.textContent = "已保存 " + candidate.candidate_id;
  }).catch(function (error) {
    state[candidate.candidate_id] = previous;
    statusEl.textContent = "保存失败，已撤销: " + error;
    refresh();
  });
}
cards.addEventListener("change", function (event) {
  const card = event.target.closest(".card");
  if (!card) return;
  const candidate = CANDIDATES.find(function (c) { return c.candidate_id === card.dataset.id; });
  if (event.target.matches('input[type="radio"]')) {
    save(candidate, true);
  } else if (event.target.matches("[data-note]") && state[candidate.candidate_id].decision !== "unreviewed") {
    if (state[candidate.candidate_id].stale) {
      statusEl.textContent = "stale 标签需要重新选择决策后才能更新；仅改备注不会刷新哈希";
      return;
    }
    save(candidate, false);
  }
});
cards.addEventListener("input", function (event) {
  const card = event.target.closest(".card");
  if (card && event.target.matches("[data-note]")) {
    state[card.dataset.id].note = event.target.value;
  }
});
onlyUnreviewed.addEventListener("change", refresh);
document.getElementById("download").addEventListener("click", function () {
  const lines = CANDIDATES.filter(function (c) { return state[c.candidate_id].decision !== "unreviewed"; })
    .map(function (c) { return JSON.stringify(recordFor(c)); }).join("\\n");
  const blob = new Blob([lines + (lines ? "\\n" : "")], {type: "application/x-ndjson"});
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "labels.jsonl";
  document.body.appendChild(link);
  link.click();
  link.remove();
});
refresh();
</script>
</body>
</html>
"""
    replacements = {
        "__MODE__": "服务端复核（原子保存）" if server_mode else "离线复核（下载后需 labels import）",
        "__REVIEWER__": html.escape(str(reviewer), quote=True),
        "__REVIEWER_JSON__": _escape_json(str(reviewer)),
        "__VERSION__": __version__,
        "__SERVER_MODE__": "true" if server_mode else "false",
        "__CANDIDATES__": _escape_json(embedded_candidates),
        "__LABELS__": _escape_json(embedded_labels),
        "__DECISIONS__": _escape_json(list(DECISIONS)),
    }
    pattern = re.compile("|".join(re.escape(token) for token in replacements))
    return pattern.sub(lambda match: replacements[match.group(0)], template)


def build_offline_review_html(
    candidates_path: str | Path,
    labels_path: str | Path,
    out_path: str | Path,
    *,
    workspace: Workspace,
    reviewer: str = "local",
    force: bool = False,
) -> dict:
    candidates = read_candidates(candidates_path, workspace=workspace, check_audio=False)
    events = read_labels(labels_path)
    labels = effective_labels(events)
    by_id = {row["candidate_id"]: row for row in candidates}
    stale_ids = set()
    for candidate_id, record in labels.items():
        candidate = by_id.get(candidate_id)
        if candidate is None:
            continue
        try:
            audio_path = workspace.root / candidate["audio_path"]
            audio_ok = audio_path.is_file() and sha256_file(audio_path) == candidate["clip_sha256"]
        except OSError:
            audio_ok = False
        if candidate_is_stale(candidate, record) or not audio_ok:
            stale_ids.add(candidate_id)
    out = validate_output_path(workspace, out_path, {".html", ".htm"}, "离线复核页")
    try:
        out.resolve().relative_to(workspace.root.resolve())
    except ValueError:
        raise ValidationError(f"离线 HTML 必须位于工作区内: {out}") from None
    ensure_not_protected(
        out,
        [Path(candidates_path), Path(labels_path), workspace.project_file, workspace.labels_file],
        "离线复核页",
    )
    if out.exists() and not force:
        raise ValidationError(f"HTML 已存在: {out}（使用 --force 覆盖）")
    audio_map = {}
    for row in candidates:
        audio = workspace.root / row["audio_path"]
        try:
            relative = Path(os.path.relpath(audio, out.parent)).as_posix()
        except ValueError:
            raise ValidationError(f"无法从 {out} 到 {audio} 计算相对路径（跨盘符）") from None
        audio_map[row["candidate_id"]] = quote(relative, safe="/")
    html = _page(
        candidates,
        labels,
        server_mode=False,
        audio_map=audio_map,
        reviewer=reviewer,
        stale_ids=stale_ids,
    )
    atomic_write_text(out, html)
    return {"path": str(out), "candidates": len(candidates), "labels": len(labels)}


class ReviewSession:
    def __init__(
        self,
        candidates_path: str | Path,
        labels_path: str | Path,
        *,
        reviewer: str = "local",
        acquire_lock: bool = True,
        workspace: Workspace | None = None,
    ):
        self.candidates_path = Path(candidates_path)
        self.labels_path = Path(labels_path)
        self.reviewer = reviewer
        self.workspace = workspace
        self.audio_root = (
            workspace.root
            if workspace is not None
            else self.candidates_path.parents[2]
        )
        self.candidates = read_candidates(self.candidates_path, workspace=workspace, check_audio=False)
        self._state_lock = threading.RLock()
        self._audio_cache = {}
        self._closed = False
        self.lock = LabelsLock(self.labels_path) if acquire_lock else None
        if self.lock:
            self.lock.__enter__()
        try:
            self.events = read_labels(self.labels_path)
            self.labels = effective_labels(self.events)
        except BaseException:
            if self.lock:
                self.lock.__exit__(None, None, None)
            raise

    def audio_file(self, candidate: dict) -> Path:
        return self.audio_root / candidate["audio_path"]

    def candidate(self, candidate_id: str) -> dict:
        for row in self.candidates:
            if row["candidate_id"] == candidate_id:
                return row
        raise KeyError(candidate_id)

    def audio_ok(self, candidate: dict) -> bool:
        candidate_id = candidate["candidate_id"]
        if candidate_id not in self._audio_cache:
            try:
                path = self.audio_file(candidate)
                self._audio_cache[candidate_id] = (
                    path.is_file() and sha256_file(path) == candidate["clip_sha256"]
                )
            except OSError:
                self._audio_cache[candidate_id] = False
        return self._audio_cache[candidate_id]

    def is_stale(self, candidate: dict, record: dict) -> bool:
        return candidate_is_stale(candidate, record) or not self.audio_ok(candidate)

    def labels_payload(self) -> dict:
        with self._state_lock:
            records = {}
            for candidate_id, record in self.labels.items():
                candidate = next((row for row in self.candidates if row["candidate_id"] == candidate_id), None)
                if candidate is None:
                    continue
                item = dict(record)
                item["stale"] = self.is_stale(candidate, record)
                records[candidate_id] = item
            stats = labels_stats(self.labels_path, candidates=self.candidates)
            return {"labels": records, "stats": stats}

    def session_payload(self) -> dict:
        with self._state_lock:
            stats = labels_stats(self.labels_path, candidates=self.candidates)
            return {
                "candidates": len(self.candidates),
                "reviewed": stats["reviewed"],
                "unreviewed": stats["unreviewed"],
                "stale": stats["stale"],
                "labels": str(self.labels_path),
                "reviewer": self.reviewer,
                "tool_version": __version__,
            }

    def add_decision(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValidationError("请求体必须是 JSON 对象")
        candidate_id = payload.get("candidate_id")
        if not isinstance(candidate_id, str) or not candidate_id:
            raise ValidationError("candidate_id 缺失")
        try:
            candidate = self.candidate(candidate_id)
        except KeyError:
            raise KeyError(candidate_id) from None
        decision = payload.get("decision")
        if decision not in DECISIONS:
            raise ValidationError(f"decision 必须是 {DECISIONS}")
        note = payload.get("note", "")
        with self._state_lock:
            if self._closed:
                raise ValidationError("复核会话正在关闭")
            record = make_label(
                candidate,
                decision,
                reviewer=self.reviewer,
                note=note,
            )
            append_label(self.labels_path, record)
            self.events.append(record)
            self.labels[candidate_id] = record
            return record

    def html(self) -> str:
        with self._state_lock:
            audio_map = {
                row["candidate_id"]: f"/media/{quote(row['candidate_id'], safe='')}"
                for row in self.candidates
            }
            stale_ids = {
                candidate_id
                for candidate_id, record in self.labels.items()
                if any(row["candidate_id"] == candidate_id for row in self.candidates)
                and self.is_stale(
                    next(row for row in self.candidates if row["candidate_id"] == candidate_id),
                    record,
                )
            }
            return _page(
                self.candidates,
                self.labels,
                server_mode=True,
                audio_map=audio_map,
                reviewer=self.reviewer,
                stale_ids=stale_ids,
            )

    def close(self) -> None:
        with self._state_lock:
            self._closed = True
            if self.lock:
                self.lock.__exit__(None, None, None)
                self.lock = None


class _Server(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True
    allow_reuse_address = True


def _host_allowed(value: str | None) -> bool:
    if not value:
        return False
    host = value.rsplit(":", 1)[0] if value.count(":") == 1 else value
    host = host.strip("[]")
    return host in LOOPBACK_HOSTS


def create_server(session: ReviewSession, *, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    if host not in LOOPBACK_HOSTS:
        raise UsageError(f"复核服务只允许绑定回环地址: {host!r}")
    if not 0 <= int(port) <= 65535:
        raise UsageError(f"端口越界: {port}")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "extractvoice-review/1"
        timeout = 1.0

        def log_message(self, format, *args):  # noqa: A002
            return

        def _json(self, code: int, payload: dict, *, head=False):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def _error(self, code: int, message: str):
            self._json(code, {"error": {"code": str(code), "message": message}})

        def _check_host(self) -> bool:
            if not _host_allowed(self.headers.get("Host")):
                self._error(403, "host not allowed")
                return False
            return True

        def _send_file(self, path: Path, *, head=False):
            try:
                size = path.stat().st_size
                fh = open(path, "rb")
            except OSError:
                self._error(404, "file not found")
                return
            with fh:
                start, end, status = 0, size - 1, 200
                header = self.headers.get("Range")
                if header:
                    match = RANGE_RE.match(header.strip())
                    if not match or (not match.group(1) and not match.group(2)):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    left, right = match.groups()
                    if left:
                        start = int(left)
                        end = int(right) if right else size - 1
                    else:
                        start = max(0, size - int(right))
                    end = min(end, size - 1)
                    if start >= size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    status = 206
                length = end - start + 1
                fh.seek(start)
                body = fh.read(length)
            self.send_response(status)
            self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def _handle_get(self, *, head=False):
            if not self._check_host():
                return
            parsed = urlsplit(self.path)
            path = unquote(parsed.path)
            if path in ("/", "/index.html"):
                try:
                    body = session.html().encode("utf-8")
                except Exception as exc:  # noqa: BLE001 - keep HTTP alive
                    self._error(500, str(exc))
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; img-src 'self' data:; style-src 'unsafe-inline'; "
                    "script-src 'unsafe-inline'; media-src 'self'; connect-src 'self'",
                )
                self.end_headers()
                if not head:
                    self.wfile.write(body)
                return
            if path == "/healthz":
                self._json(200, {"status": "ok"}, head=head)
                return
            if path == "/api/session":
                try:
                    self._json(200, session.session_payload(), head=head)
                except Exception as exc:  # noqa: BLE001 - return JSON, never disconnect
                    self._error(500, str(exc))
                return
            if path == "/api/labels":
                try:
                    self._json(200, session.labels_payload(), head=head)
                except Exception as exc:  # noqa: BLE001 - return JSON, never disconnect
                    self._error(500, str(exc))
                return
            if path == "/api/candidates":
                query = parse_qs(parsed.query)
                try:
                    offset = max(0, int(query.get("offset", ["0"])[0]))
                    limit = min(1000, max(1, int(query.get("limit", ["100"])[0])))
                except ValueError:
                    self._error(400, "offset/limit must be integers")
                    return
                self._json(
                    200,
                    {
                        "total": len(session.candidates),
                        "offset": offset,
                        "limit": limit,
                        "candidates": session.candidates[offset : offset + limit],
                    },
                    head=head,
                )
                return
            if path.startswith("/api/candidates/"):
                candidate_id = unquote(path[len("/api/candidates/") :])
                try:
                    candidate = session.candidate(candidate_id)
                except KeyError:
                    self._error(404, "candidate not found")
                    return
                self._json(200, candidate, head=head)
                return
            if path.startswith("/media/"):
                candidate_id = unquote(path[len("/media/") :])
                if "/" in candidate_id or "\\" in candidate_id:
                    self._error(404, "candidate not found")
                    return
                try:
                    candidate = session.candidate(candidate_id)
                except KeyError:
                    self._error(404, "candidate not found")
                    return
                resolved = session.audio_file(candidate)
                if not resolved.is_file():
                    self._error(404, "audio not found")
                    return
                self._send_file(resolved.resolve(), head=head)
                return
            self._error(404, "not found")

        def do_GET(self):  # noqa: N802
            self._handle_get()

        def do_HEAD(self):  # noqa: N802
            self._handle_get(head=True)

        def do_POST(self):  # noqa: N802
            if not self._check_host():
                return
            if unquote(urlsplit(self.path).path) != "/api/labels":
                self._error(404, "not found")
                return
            if not str(self.headers.get("Content-Type", "")).startswith("application/json"):
                self._error(400, "Content-Type must be application/json")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._error(400, "invalid Content-Length")
                return
            if length <= 0 or length > MAX_BODY:
                self._error(400, "invalid body size")
                return
            try:
                payload = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeDecodeError):
                self._error(400, "invalid JSON")
                return
            try:
                record = session.add_decision(payload)
            except KeyError:
                self._error(404, "candidate not found")
                return
            except ServiceConflictError as exc:
                self._error(409, str(exc))
                return
            except ValidationError as exc:
                self._error(400, str(exc))
                return
            except OSError as exc:
                self._error(500, f"save failed: {exc}")
                return
            except Exception as exc:  # noqa: BLE001 - never disconnect on persistence bugs
                self._error(500, f"save failed: {exc}")
                return
            self._json(201, {"label": record})

    try:
        return _Server((host, int(port)), Handler)
    except OSError as exc:
        raise ServiceConflictError(f"无法绑定 {host}:{port}: {exc}") from None


def server_url(server: ThreadingHTTPServer) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}/"


def run_review(
    candidates_path,
    labels_path,
    *,
    reviewer: str = "local",
    port: int = 0,
    open_browser: bool = True,
    on_ready=None,
    workspace: Workspace | None = None,
) -> None:
    session = ReviewSession(
        candidates_path,
        labels_path,
        reviewer=reviewer,
        acquire_lock=True,
        workspace=workspace,
    )
    try:
        server = create_server(session, port=port)
        try:
            url = server_url(server)
            if on_ready:
                on_ready(url, session.labels_path)
            if open_browser:
                def _open():
                    try:
                        if not webbrowser.open(url):
                            print(
                                f"warning: could not open a browser; visit {url}",
                                file=sys.stderr,
                                flush=True,
                            )
                    except Exception as exc:  # noqa: BLE001 - best-effort browser
                        print(
                            f"warning: could not open a browser ({exc}); visit {url}",
                            file=sys.stderr,
                            flush=True,
                        )

                threading.Timer(0.5, _open).start()
            server.serve_forever()
        finally:
            server.server_close()
    finally:
        session.close()
