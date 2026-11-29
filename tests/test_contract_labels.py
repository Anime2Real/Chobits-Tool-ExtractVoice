from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from extractvoice.errors import ServiceConflictError, ValidationError
from extractvoice.candidate import candidate_fingerprint, candidate_is_stale
from extractvoice.labelstore import (
    LabelsLock,
    append_label,
    effective_labels,
    import_labels,
    labels_stats,
    make_label,
    read_labels,
    write_labels,
)


def candidate(cid="c1", sha="a" * 64, duration=1000, similarity=0.5):
    return {
        "candidate_id": cid,
        "clip_sha256": sha,
        "duration_ms": duration,
        "similarity": similarity,
    }


def test_make_label_has_audit_fields_and_rejects_bad_values():
    record = make_label(candidate(), "accept", reviewer="alice", note="ok", reviewed_at="2026-11-29T00:00:00+00:00")
    assert record["schema_version"] == 1
    assert record["candidate_id"] == "c1"
    assert record["decision"] == "accept"
    assert record["reviewer"] == "alice"
    assert record["clip_sha256"] == "a" * 64
    assert record["candidate_duration_ms"] == 1000
    assert record["similarity_at_review"] == 0.5
    assert record["tool_version"] == "0.1.0"

    with pytest.raises(ValidationError):
        make_label(candidate(), "target")
    with pytest.raises(ValidationError):
        make_label(candidate(), "accept", note="bad\x00note")
    with pytest.raises(ValidationError):
        make_label(candidate(sha="short"), "accept")


def test_labels_latest_wins_and_tie_prefers_later_line(tmp_path):
    path = tmp_path / "labels.jsonl"
    first = make_label(candidate(), "reject", reviewed_at="2026-11-29T00:00:00+00:00")
    second = make_label(candidate(), "accept", reviewed_at="2026-11-29T01:00:00+00:00")
    tie = make_label(candidate(), "unsure", reviewed_at="2026-11-29T01:00:00+00:00")
    write_labels(path, [first, second, tie])

    events = read_labels(path)
    assert len(events) == 3
    assert effective_labels(events)["c1"]["decision"] == "unsure"

    append_label(path, make_label(candidate(), "reject", reviewed_at="2026-11-29T02:00:00+00:00"))
    assert len(read_labels(path)) == 4
    assert effective_labels(read_labels(path))["c1"]["decision"] == "reject"
    assert not list(tmp_path.glob(".tmp-*"))


def test_read_labels_rejects_invalid_lines_without_overwriting(tmp_path):
    path = tmp_path / "labels.jsonl"
    path.write_text('{"candidate_id":"c1","decision":"maybe"}\n', encoding="utf-8")
    original = path.read_text(encoding="utf-8")
    with pytest.raises(ValidationError, match="labels.jsonl:1"):
        read_labels(path)
    assert path.read_text(encoding="utf-8") == original


def test_import_labels_merges_and_dry_run(tmp_path):
    existing_path = tmp_path / "labels.jsonl"
    write_labels(existing_path, [make_label(candidate(), "reject", reviewed_at="2026-11-29T00:00:00+00:00")])
    input_path = tmp_path / "download.jsonl"
    write_labels(
        input_path,
        [
            make_label(candidate(), "accept", reviewed_at="2026-11-29T02:00:00+00:00"),
            make_label(candidate("unknown"), "accept", reviewed_at="2026-11-29T02:00:00+00:00"),
        ],
    )

    dry = import_labels(
        input_path,
        existing_path,
        candidates=None,
        reviewer="local",
        dry_run=True,
    )
    assert dry["imported"] == 2
    assert dry["written"] == 0
    assert len(read_labels(existing_path)) == 1

    with pytest.raises(ValidationError, match="unknown"):
        import_labels(input_path, existing_path, candidates=[candidate()])

    result = import_labels(input_path, existing_path, candidates=None)
    assert result["written"] == 3
    state = effective_labels(read_labels(existing_path))
    assert state["c1"]["decision"] == "accept"
    assert state["unknown"]["decision"] == "accept"


def test_import_fills_missing_reviewer_and_rejects_corrupt_input(tmp_path):
    input_path = tmp_path / "in.jsonl"
    input_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "candidate_id": "c1",
                "decision": "accept",
                "reviewed_at": "2026-11-29T00:00:00+00:00",
                "reviewer": "",
                "note": "",
                "clip_sha256": "a" * 64,
                "candidate_duration_ms": 1000,
                "similarity_at_review": None,
                "tool_version": "0.1.0",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    result = import_labels(input_path, tmp_path / "labels.jsonl", reviewer="local")
    assert result["written"] == 1
    assert read_labels(tmp_path / "labels.jsonl")[0]["reviewer"] == "local"

    input_path.write_text("{broken\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        import_labels(input_path, tmp_path / "other.jsonl")


def test_labels_stats_counts_stale_and_unknown(tmp_path):
    path = tmp_path / "labels.jsonl"
    write_labels(
        path,
        [
            make_label(candidate("c1"), "accept"),
            make_label(candidate("c2", sha="b" * 64), "reject"),
        ],
    )
    changed = candidate("c1", sha="c" * 64)
    stats = labels_stats(
        path,
        candidates=[changed, candidate("c2", sha="b" * 64), candidate("c3")],
    )
    assert stats["candidates"] == 3
    assert stats["reviewed"] == 1
    assert stats["accept"] == 0
    assert stats["reject"] == 1
    assert stats["stale"] == 1
    assert stats["unknown"] == 0
    assert stats["unreviewed"] == 2


def test_labels_lock_conflicts_and_reclaims_stale(tmp_path):
    labels = tmp_path / "labels.jsonl"
    with LabelsLock(labels):
        with pytest.raises(ServiceConflictError):
            with LabelsLock(labels):
                pass

    lock_path = tmp_path / "labels.jsonl.lock"
    lock_path.write_text("999999", encoding="utf-8")
    with LabelsLock(labels):
        assert lock_path.exists()
    assert not lock_path.exists()


def test_reviewed_at_must_be_timezone_aware_string(tmp_path):
    with pytest.raises(ValidationError):
        make_label(candidate(), "accept", reviewed_at=123)
    with pytest.raises(ValidationError):
        make_label(candidate(), "accept", reviewed_at="2026-11-29T00:00:00")

    path = tmp_path / "labels.jsonl"
    path.write_text(
        '{"candidate_id":"c1","decision":"accept","reviewed_at":123}\n',
        encoding="utf-8",
    )
    with pytest.raises(ValidationError):
        read_labels(path)


def test_import_requires_lock_when_not_dry_run(tmp_path):
    labels = tmp_path / "labels.jsonl"
    write_labels(labels, [make_label(candidate(), "reject")])
    source = tmp_path / "in.jsonl"
    write_labels(source, [make_label(candidate(), "accept")])

    with LabelsLock(labels):
        with pytest.raises(ServiceConflictError):
            import_labels(source, labels)
        dry = import_labels(source, labels, dry_run=True)
        assert dry["dry_run"] is True
        assert effective_labels(read_labels(labels))["c1"]["decision"] == "reject"


def test_fingerprint_invalidates_labels_when_transcript_changes():
    original = candidate()
    original["transcript"] = "old"
    original["source"] = "ep01"
    original["language"] = "ja"
    original["start_ms"] = 0
    original["end_ms"] = 1000
    record = make_label(original, "accept")
    assert record["candidate_fingerprint"] == candidate_fingerprint(original)
    assert candidate_is_stale(original, record) is False

    changed = dict(original, transcript="new")
    assert candidate_is_stale(changed, record) is True
    legacy = dict(record)
    legacy.pop("candidate_fingerprint")
    assert candidate_is_stale(original, legacy) is True


def test_import_refuses_same_input_and_labels_file(tmp_path):
    labels = tmp_path / "labels.jsonl"
    write_labels(labels, [make_label(candidate(), "reject")])
    with pytest.raises(ValidationError):
        import_labels(labels, labels)
    assert effective_labels(read_labels(labels))["c1"]["decision"] == "reject"


def test_read_labels_rejects_invalid_utf8(tmp_path):
    path = tmp_path / "labels.jsonl"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(ValidationError):
        read_labels(path)


def test_far_future_reviewed_at_is_rejected(tmp_path):
    now = datetime.now(timezone.utc)
    far_future = (now + timedelta(minutes=6)).isoformat()
    with pytest.raises(ValidationError):
        make_label(candidate(), "accept", reviewed_at=far_future)

    record = make_label(candidate(), "accept")
    record["reviewed_at"] = far_future
    path = tmp_path / "labels.jsonl"
    path.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        read_labels(path)

    source = tmp_path / "in.jsonl"
    source.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        import_labels(source, tmp_path / "other.jsonl")


def test_append_monotonic_time_beats_near_future_old_record(tmp_path):
    now = datetime.now(timezone.utc)
    labels = tmp_path / "labels.jsonl"
    old = make_label(
        candidate(),
        "reject",
        reviewed_at=(now + timedelta(minutes=2)).isoformat(),
    )
    write_labels(labels, [old])
    append_label(labels, make_label(candidate(), "accept"))

    events = read_labels(labels)
    assert len(events) == 2
    assert effective_labels(events)["c1"]["decision"] == "accept"
    assert events[0]["decision"] == "reject"
