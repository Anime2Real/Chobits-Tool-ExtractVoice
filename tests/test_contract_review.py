from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from array import array

import pytest

from extractvoice.candidate import candidate_id, write_candidates
from extractvoice.errors import ValidationError
from extractvoice.jsonio import sha256_file
from extractvoice.labelstore import make_label, write_labels
from extractvoice.paths import Workspace
from extractvoice.review_ui import (
    ReviewSession,
    build_offline_review_html,
    create_server,
)
from extractvoice.wavio import write_mono16


def setup(tmp_path, count=2):
    ws = Workspace(tmp_path / "复核 工作区")
    rows = []
    for index, name in enumerate([f"c{i}" for i in range(1, count + 1)]):
        clip = ws.contract_clips_dir / f"{name}.wav"
        write_mono16(clip, 16000, array("h", [500 + index] * 16000))
        rows.append(
            {
                "schema_version": 1,
                "candidate_id": name,
                "audio_path": ws.relative(clip),
                "source": "ep01",
                "start_ms": index * 1000,
                "end_ms": (index + 1) * 1000,
                "duration_ms": 1000,
                "transcript": f"台词{index}",
                "language": "ja",
                "clip_sha256": sha256_file(clip),
                "source_sha256": "a" * 64,
                "similarity": 0.7 - index * 0.1,
                "reference_id": "ref1",
                "score_kind": "ranking_only",
                "created_at": "2026-11-29T00:00:00+00:00",
                "tool_version": "0.1.0",
            }
        )
    candidates = ws.contract_candidates_dir / "candidates.jsonl"
    write_candidates(candidates, rows)
    return ws, candidates, rows


def start(session):
    server = create_server(session, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    return server, thread, f"http://{host}:{port}"


def request(url, method="GET", payload=None, headers=None):
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=5) as response:
        return response.status, dict(response.headers), response.read()


def test_review_http_contract_decisions_and_media(tmp_path):
    ws, candidates, _ = setup(tmp_path)
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    server, thread, base = start(session)
    try:
        status, _, body = request(base + "/api/session")
        assert status == 200
        session_payload = json.loads(body)
        assert session_payload["candidates"] == 2
        assert session_payload["reviewed"] == 0
        assert session_payload["unreviewed"] == 2

        _, _, body = request(base + "/api/candidates?offset=0&limit=1")
        page = json.loads(body)
        assert page["total"] == 2
        assert len(page["candidates"]) == 1
        assert page["candidates"][0]["candidate_id"] == "c1"

        _, _, body = request(base + "/api/candidates/c2")
        assert json.loads(body)["candidate_id"] == "c2"

        status, _, body = request(
            base + "/api/labels",
            method="POST",
            payload={"candidate_id": "c1", "decision": "accept", "note": "ok"},
        )
        assert status == 201
        record = json.loads(body)["label"]
        assert record["decision"] == "accept"
        assert record["reviewer"] == "local"
        assert len(record["clip_sha256"]) == 64
        assert len((ws.labels_file).read_text(encoding="utf-8").splitlines()) == 1

        _, _, body = request(base + "/api/labels")
        labels = json.loads(body)
        assert labels["labels"]["c1"]["decision"] == "accept"
        assert labels["stats"]["reviewed"] == 1
        assert labels["stats"]["unreviewed"] == 1

        status, headers, body = request(base + "/media/c1")
        assert status == 200
        assert headers["Content-Type"] == "audio/wav"
        assert len(body) > 100
        status, headers, body = request(base + "/media/c1", headers={"Range": "bytes=0-99"})
        assert status == 206
        assert len(body) == 100
        assert headers["Content-Range"].startswith("bytes 0-99/")

        for bad in (
            {"candidate_id": "c999", "decision": "accept"},
            {"candidate_id": "c1", "decision": "target"},
            {"candidate_id": "c1"},
        ):
            with pytest.raises(urllib.error.HTTPError) as caught:
                request(base + "/api/labels", method="POST", payload=bad)
            assert caught.value.code in (400, 404)

        for path in ("/media/../labels.jsonl", "/media/c999", "/api/candidates/nope"):
            with pytest.raises(urllib.error.HTTPError) as caught:
                request(base + path)
            assert caught.value.code == 404

        with pytest.raises(urllib.error.HTTPError) as caught:
            request(base + "/api/session", headers={"Host": "evil.example"})
        assert caught.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_review_page_has_manual_decisions_and_no_external_assets(tmp_path):
    ws, candidates, _ = setup(tmp_path)
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    server, thread, base = start(session)
    try:
        _, _, body = request(base + "/")
        html = body.decode("utf-8")
        assert '"accept"' in html
        assert '"reject"' in html
        assert '"unsure"' in html
        assert "ranking only" in html.lower() or "仅排序" in html
        assert "https://" not in html
        assert "http://" not in html
        assert "<script src=" not in html
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_stale_label_is_flagged_but_not_deleted(tmp_path):
    ws, candidates, rows = setup(tmp_path)
    old = dict(rows[0], clip_sha256="b" * 64)
    write_labels(ws.labels_file, [make_label(old, "accept")])
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    payload = session.labels_payload()
    assert payload["labels"]["c1"]["stale"] is True
    assert payload["stats"]["stale"] == 1
    assert len((ws.labels_file).read_text(encoding="utf-8").splitlines()) == 1


def test_offline_html_uses_relative_audio_and_downloads_labels(tmp_path):
    ws, candidates, rows = setup(tmp_path)
    write_labels(ws.labels_file, [make_label(rows[0], "reject", note="no")])
    out = ws.labels_dir / "review.html"

    build_offline_review_html(candidates, ws.labels_file, out, workspace=ws)

    html = out.read_text(encoding="utf-8")
    assert "c1" in html
    assert "台词0" in html
    assert "labels.jsonl" in html
    assert "../work/candidates/clips/c1.wav" in html
    assert "https://" not in html
    assert "http://" not in html
    assert "<script src=" not in html
    assert "下载" in html
    assert '"decision":"reject"' in html or '"decision": "reject"' in html


def test_offline_html_must_stay_inside_workspace(tmp_path):
    ws, candidates, _ = setup(tmp_path)
    outside = tmp_path.parent / "outside.html"
    with pytest.raises(ValidationError):
        build_offline_review_html(candidates, ws.labels_file, outside, workspace=ws)


def test_offline_html_preserves_stale_hash_for_download(tmp_path):
    ws, candidates, rows = setup(tmp_path)
    old = dict(rows[0], clip_sha256="b" * 64)
    write_labels(ws.labels_file, [make_label(old, "accept")])
    out = ws.labels_dir / "review.html"
    build_offline_review_html(candidates, ws.labels_file, out, workspace=ws)

    html = out.read_text(encoding="utf-8")
    assert "b" * 64 in html
    assert '"stale":true' in html


def test_concurrent_post_serializes_disk_writes(tmp_path, monkeypatch):
    import time
    from concurrent.futures import ThreadPoolExecutor

    import extractvoice.review_ui as review_ui

    ws, candidates, rows = setup(tmp_path, count=4)
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    server, thread, base = start(session)
    original_append = review_ui.append_label
    guard = threading.Lock()
    active = 0
    max_active = 0

    def slow_append(path, record):
        nonlocal active, max_active
        with guard:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.15)
        try:
            return original_append(path, record)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(review_ui, "append_label", slow_append)
    try:
        def post(row):
            return request(
                base + "/api/labels",
                method="POST",
                payload={"candidate_id": row["candidate_id"], "decision": "accept"},
            )[0]

        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = list(pool.map(post, rows))
        assert statuses == [201] * 4
        assert max_active == 1
        lines = ws.labels_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 4
        assert set(json.loads(line)["candidate_id"] for line in lines) == {"c1", "c2", "c3", "c4"}
        assert set(session.labels) == {"c1", "c2", "c3", "c4"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_corrupt_labels_get_returns_json_error_not_disconnect(tmp_path):
    ws, candidates, _ = setup(tmp_path)
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    server, thread, base = start(session)
    try:
        write_labels(ws.labels_file, [])
        ws.labels_file.write_text(
            '{"candidate_id":"c1"}\n',
            encoding="utf-8",
        )
        with pytest.raises(urllib.error.HTTPError) as caught:
            request(base + "/api/labels")
        assert caught.value.code == 500
        payload = json.loads(caught.value.read().decode("utf-8"))
        assert "error" in payload
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_review_html_refuses_to_overwrite_inputs(tmp_path):
    ws, candidates, _ = setup(tmp_path)
    write_labels(ws.labels_file, [])
    candidates_before = candidates.read_bytes()
    with pytest.raises(ValidationError):
        build_offline_review_html(
            candidates,
            ws.labels_file,
            candidates,
            workspace=ws,
            force=True,
        )
    assert candidates.read_bytes() == candidates_before

    with pytest.raises(ValidationError):
        build_offline_review_html(
            candidates,
            ws.labels_file,
            ws.labels_file,
            workspace=ws,
            force=True,
        )


def test_transcript_change_marks_existing_label_stale(tmp_path):
    ws, candidates, rows = setup(tmp_path)
    write_labels(ws.labels_file, [make_label(rows[0], "accept")])
    changed = dict(rows[0], transcript="changed transcript")
    write_candidates(candidates, [changed, rows[1]])
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    payload = session.labels_payload()
    assert payload["labels"]["c1"]["stale"] is True
    assert payload["stats"]["stale"] == 1


def test_review_html_escapes_reviewer_tokens_and_limits_notes(tmp_path):
    ws, candidates, _ = setup(tmp_path)
    out = ws.labels_dir / "review.html"
    reviewer = "__CANDIDATES__</script><b>&"
    build_offline_review_html(candidates, ws.labels_file, out, workspace=ws, reviewer=reviewer)
    html = out.read_text(encoding="utf-8")
    assert "</script><b>" not in html
    assert "&lt;/script&gt;" in html
    assert "__CANDIDATES__" in html
    assert 'maxlength="2000"' in html


def test_media_allows_dots_inside_candidate_id(tmp_path):
    ws, candidates, rows = setup(tmp_path)
    clip = ws.contract_clips_dir / "a..b.wav"
    write_mono16(clip, 16000, array("h", [700] * 16000))
    dotted = dict(rows[0], candidate_id="a..b", audio_path=ws.relative(clip))
    write_candidates(candidates, [dotted, rows[1]])
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    server, thread, base = start(session)
    try:
        status, _, body = request(base + "/media/a..b")
        assert status == 200
        assert len(body) > 100
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_offline_html_survives_one_missing_wav(tmp_path):
    ws, candidates, rows = setup(tmp_path)
    (ws.root / rows[1]["audio_path"]).unlink()
    out = ws.labels_dir / "review.html"
    result = build_offline_review_html(candidates, ws.labels_file, out, workspace=ws)
    assert result["candidates"] == 2
    html = out.read_text(encoding="utf-8")
    assert "c2" in html


def test_post_bad_note_type_returns_json_400(tmp_path):
    ws, candidates, rows = setup(tmp_path)
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    server, thread, base = start(session)
    try:
        with pytest.raises(urllib.error.HTTPError) as caught:
            request(
                base + "/api/labels",
                method="POST",
                payload={"candidate_id": "c1", "decision": "accept", "note": 123},
            )
        assert caught.value.code == 400
        payload = json.loads(caught.value.read().decode("utf-8"))
        assert "error" in payload
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_review_html_output_must_be_html_and_outside_protected_dirs(tmp_path):
    ws, candidates, _ = setup(tmp_path)
    for out in (
        ws.labels_dir / "x.jsonl",
        ws.media_dir / "x.html",
        ws.models_dir / "x.html",
        ws.audio_dir / "x.html",
        ws.contract_clips_dir / "x.html",
    ):
        with pytest.raises(ValidationError):
            build_offline_review_html(candidates, ws.labels_file, out, workspace=ws, force=True)
    ok = ws.labels_dir / "custom.htm"
    build_offline_review_html(candidates, ws.labels_file, ok, workspace=ws)
    assert ok.is_file()


def test_modified_wav_marks_label_stale_caches_and_warns(tmp_path, monkeypatch):
    ws, candidates, rows = setup(tmp_path)
    write_labels(ws.labels_file, [make_label(rows[0], "accept")])
    clip = ws.root / rows[0]["audio_path"]
    write_mono16(clip, 16000, array("h", [999] * 16000))
    import extractvoice.review_ui as review_ui

    real_hash = review_ui.sha256_file
    calls = []

    def counted(path):
        calls.append(path)
        return real_hash(path)

    monkeypatch.setattr(review_ui, "sha256_file", counted)
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    payload = session.labels_payload()
    assert payload["labels"]["c1"]["stale"] is True
    assert len(calls) == 1
    html = session.html()
    assert "stalebox" in html
    assert "音频加载失败" in html
    session.labels_payload()
    assert len(calls) == 1


def test_offline_html_marks_modified_wav_stale(tmp_path):
    ws, candidates, rows = setup(tmp_path)
    write_labels(ws.labels_file, [make_label(rows[0], "accept")])
    write_mono16(ws.root / rows[0]["audio_path"], 16000, array("h", [999] * 16000))
    out = ws.labels_dir / "review.html"
    build_offline_review_html(candidates, ws.labels_file, out, workspace=ws)
    html = out.read_text(encoding="utf-8")
    assert '"stale":true' in html
    assert "stalebox" in html


def test_idle_keepalive_does_not_block_server_close(tmp_path):
    ws, candidates, _ = setup(tmp_path)
    session = ReviewSession(candidates, ws.labels_file, acquire_lock=False)
    server, thread, base = start(session)
    host, port = server.server_address[:2]
    sock = socket.create_connection((host, port), timeout=5)
    closer = None
    try:
        sock.sendall(b"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        sock.recv(4096)
        server.shutdown()
        closer = threading.Thread(target=server.server_close)
        closer.start()
        closer.join(timeout=3)
        assert not closer.is_alive()
    finally:
        sock.close()
        if closer is not None:
            closer.join(timeout=5)
        server.server_close()
        thread.join(timeout=5)
