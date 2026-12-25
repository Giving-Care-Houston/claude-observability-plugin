"""State must stay cheap as sessions pile up and transcripts grow.

Real failure (2026-12-25): one state file held all 2,277 sessions (583 MB, mostly
held rows of sessions that never sent SessionEnd). Every turn parsed and rewrote
all of it, and every turn re-read the whole transcript, so two hook runs held
about 7 GB each.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest


def _config(hook_module: Any) -> Any:
    return hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")


def _emit(hook_module: Any, fake_langfuse: Any, session_id: str, transcript: Path, *, end: bool = True) -> int:
    emitted: int = hook_module.emit_new_turns_from_transcript(
        fake_langfuse, _config(hook_module), session_id, transcript, flush_deferred_agent_turns=end
    )
    return emitted


def _session_entry(hook_module: Any, session_id: str, transcript: Path) -> dict[str, Any]:
    key = hook_module.get_session_state_key(session_id, str(transcript))
    entry: dict[str, Any] = json.loads(hook_module.session_state_path(key).read_text(encoding="utf-8"))
    return entry


def _write_legacy_state_with_dead_sessions(
    state_dir: Path, count: int = 2000, row_chars: int = 50_000, idle_hours: float = 48
) -> None:
    """The old single-file layout with `count` sessions that died holding an open turn,
    last written `idle_hours` ago by a pre-fork hook."""
    old = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    blob = "x" * row_chars
    state = {
        f"{i:064x}": {
            "offset": 10,
            "buffer": "",
            "turn_count": 1,
            "pending_agent_turns": [],
            "pending_task_notifications": [],
            "open_turn": {"user_row_uuid": f"u{i}", "rows": [{"uuid": f"u{i}", "message": {"content": blob}}]},
            "turn_numbers": {},
            "turn_progress": {},
            "updated": old,
        }
        for i in range(count)
    }
    state_dir.mkdir(parents=True, exist_ok=True)
    legacy = state_dir / "langfuse_state.json"
    legacy.write_text(json.dumps(state), encoding="utf-8")
    stamp = time.time() - idle_hours * 3600
    os.utime(legacy, (stamp, stamp))


def test_2000_dead_sessions_do_not_slow_a_run(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path
) -> None:
    _write_legacy_state_with_dead_sessions(isolated_hook_state)
    transcript = fixture_transcript_path("simple_turn")

    _emit(hook_module, fake_langfuse, "session-a", transcript)

    start = time.perf_counter()
    _emit(hook_module, fake_langfuse, "session-b", transcript)
    elapsed = time.perf_counter() - start

    assert elapsed < 0.5, f"a run took {elapsed:.2f}s with 2,000 dead sessions on disk"
    own = hook_module.session_state_path(hook_module.get_session_state_key("session-b", str(transcript)))
    assert own.stat().st_size < 100_000, "a session's own state should not carry other sessions"


def test_a_dead_sessions_held_rows_are_cleared(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path
) -> None:
    _write_legacy_state_with_dead_sessions(isolated_hook_state, count=3)
    _emit(hook_module, fake_langfuse, "session-a", fixture_transcript_path("simple_turn"))

    stale = time.time() - (hook_module.STALE_HELD_HOURS + 1) * 3600
    for path in hook_module.sessions_dir().glob("*.json"):
        os.utime(path, (stale, stale))
    _emit(hook_module, fake_langfuse, "session-b", fixture_transcript_path("simple_turn"))

    dead = json.loads(hook_module.session_state_path(f"{0:064x}").read_text(encoding="utf-8"))
    assert dead["open_turn"] == {}, "a dead session keeps its held rows forever"
    assert dead["offset"] == 10, "clearing held rows must not move the offset"


def test_two_sessions_ending_a_turn_together_lose_nothing(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path
) -> None:
    _write_legacy_state_with_dead_sessions(isolated_hook_state)
    transcripts = {"session-a": fixture_transcript_path("simple_turn"), "session-b": fixture_transcript_path("tool_turn")}
    results: dict[str, Any] = {}
    barrier = threading.Barrier(2)

    def run(session_id: str) -> None:
        barrier.wait()
        try:
            results[session_id] = _emit(hook_module, fake_langfuse, session_id, transcripts[session_id])
        except Exception as e:  # a lock timeout here is the lost turn
            results[session_id] = e

    threads = [threading.Thread(target=run, args=(sid,)) for sid in transcripts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results == {"session-a": 1, "session-b": 1}
    for sid, transcript in transcripts.items():
        assert _session_entry(hook_module, sid, transcript)["turn_count"] == 1


def test_an_existing_state_file_migrates_without_sending_turns_twice(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path, tmp_path: Path
) -> None:
    transcript = tmp_path / "transcript.jsonl"
    shutil.copy(fixture_transcript_path("simple_turn"), transcript)
    assert _emit(hook_module, fake_langfuse, "session-m", transcript) == 1

    key = hook_module.get_session_state_key("session-m", str(transcript))
    entry = _session_entry(hook_module, "session-m", transcript)
    shutil.rmtree(hook_module.sessions_dir())
    legacy = isolated_hook_state / "langfuse_state.json"
    legacy.write_text(json.dumps({key: entry}), encoding="utf-8")

    assert _emit(hook_module, fake_langfuse, "session-m", transcript) == 0, "migration re-sent a turn"
    assert _session_entry(hook_module, "session-m", transcript)["turn_count"] == 1
    assert legacy.exists(), "sessions still on the old hook need the old file"

    stamp = time.time() - (hook_module.LEGACY_RETIRE_HOURS + 1) * 3600
    os.utime(legacy, (stamp, stamp))
    assert _emit(hook_module, fake_langfuse, "session-m", transcript) == 0
    assert hook_module.legacy_retired_marker().exists(), "an old file nobody writes anymore should be retired"
    assert set(json.loads(legacy.read_text(encoding="utf-8"))[key]) <= set(hook_module.LEGACY_POSITION_FIELDS)


def test_a_session_moving_off_the_old_hook_continues_from_its_newest_entry(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path, tmp_path: Path
) -> None:
    """A session that ran on the old hook after the split must not resend its turns."""
    _write_legacy_state_with_dead_sessions(isolated_hook_state, count=1, idle_hours=0)
    transcript = tmp_path / "transcript.jsonl"
    shutil.copy(fixture_transcript_path("simple_turn"), transcript)
    _emit(hook_module, fake_langfuse, "other-session", fixture_transcript_path("tool_turn"))

    # Meanwhile the old hook sends this session's turn and records it in the old file.
    assert _emit(hook_module, fake_langfuse, "session-old", transcript) == 1
    key = hook_module.get_session_state_key("session-old", str(transcript))
    entry = _session_entry(hook_module, "session-old", transcript)
    hook_module.session_state_path(key).unlink()
    legacy = isolated_hook_state / "langfuse_state.json"
    state = json.loads(legacy.read_text(encoding="utf-8"))
    state[key] = entry
    legacy.write_text(json.dumps(state), encoding="utf-8")

    assert _emit(hook_module, fake_langfuse, "session-old", transcript) == 0, "the turn was sent twice"


def test_a_big_backlog_is_read_in_pieces_and_sent_once(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path,
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = fixture_transcript_path("simple_turn").read_text(encoding="utf-8")
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("".join(text.replace("simple-1", f"simple-1-n{n}") for n in range(5)), encoding="utf-8")
    monkeypatch.setattr(hook_module, "MAX_READ_BYTES", 512)
    reads: list[int] = []
    original = hook_module.read_new_jsonl

    def spy(path: Path, state: Any) -> Any:
        before = state.offset
        out = original(path, state)
        reads.append(out[1].offset - before)
        return out

    monkeypatch.setattr(hook_module, "read_new_jsonl", spy)

    emitted = _emit(hook_module, fake_langfuse, "session-big", transcript)

    assert emitted == 5
    assert len(reads) > 1, "the whole backlog was read in one piece"
    longest_line = max(len(line) + 1 for line in transcript.read_bytes().split(b"\n"))
    assert max(reads) <= max(512, longest_line)
    assert _emit(hook_module, fake_langfuse, "session-big", transcript) == 0


def test_held_rows_are_capped_in_the_state_file(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path, tmp_path: Path
) -> None:
    rows = [json.loads(line) for line in fixture_transcript_path("async_agent_completed").read_text().splitlines() if line.strip()]
    for row in rows:
        content = (row.get("message") or {}).get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    block["content"] = "y" * 2_000_000
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    _emit(hook_module, fake_langfuse, "session-held", transcript, end=False)

    entry = _session_entry(hook_module, "session-held", transcript)
    assert entry["open_turn"]["rows"], "the trailing turn should still be held"
    path = hook_module.session_state_path(hook_module.get_session_state_key("session-held", str(transcript)))
    assert path.stat().st_size < 500_000, "a held tool result was stored in full"
    assert _emit(hook_module, fake_langfuse, "session-held", transcript) == 1


def test_history_reads_only_the_tail_of_a_long_transcript(
    hook_module: Any, fixture_transcript_path: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = fixture_transcript_path("simple_turn").read_text()
    transcript = tmp_path / "long.jsonl"
    transcript.write_text(("\n" * 4000) + text, encoding="utf-8")
    monkeypatch.setattr(hook_module, "HISTORY_BYTES", len(text.encode()) + 10)
    opened: list[Any] = []
    real_open = open

    def tracking_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        fh = real_open(file, mode, *args, **kwargs)
        if Path(str(file)) == transcript:
            opened.append(fh)
        return fh

    monkeypatch.setattr("builtins.open", tracking_open)
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: pytest.fail("whole-file read"), raising=True)

    history = hook_module.build_session_history(transcript)

    assert history is not None and history.start_index_by_user_row_uuid


def test_migrated_dead_sessions_are_swept_without_waiting(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path
) -> None:
    """Migration keeps each session's last-save time, so dead ones are cleared at once."""
    _write_legacy_state_with_dead_sessions(isolated_hook_state, count=3)

    _emit(hook_module, fake_langfuse, "session-a", fixture_transcript_path("simple_turn"))

    dead = json.loads(hook_module.session_state_path(f"{0:064x}").read_text(encoding="utf-8"))
    assert dead["open_turn"] == {}, "migrated files looked fresh, so their held rows stayed"


def test_an_old_hook_waking_after_retirement_keeps_its_offset(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path
) -> None:
    """An old-hook session idle for over a day still reads langfuse_state.json.
    Retiring that file must leave its offset there, or it resends its whole transcript;
    and the file left behind must be small, since a new session parses it once."""
    _write_legacy_state_with_dead_sessions(isolated_hook_state, count=200)
    legacy = isolated_hook_state / "langfuse_state.json"
    size_before = legacy.stat().st_size

    _emit(hook_module, fake_langfuse, "session-a", fixture_transcript_path("simple_turn"))

    assert legacy.exists(), "an old hook that wakes up would start from byte 0"
    kept = json.loads(legacy.read_text(encoding="utf-8"))
    assert kept[f"{0:064x}"]["offset"] == 10 and kept[f"{0:064x}"]["turn_count"] == 1
    assert legacy.stat().st_size < size_before / 100, "the kept file still carries held rows"
    own = json.loads(hook_module.session_state_path(f"{0:064x}").read_text(encoding="utf-8"))
    assert own["offset"] == 10

    stamp = time.time() - (hook_module.LEGACY_RETIRE_HOURS + 1) * 3600
    os.utime(legacy, (stamp, stamp))
    hook_module.session_state_path(f"{1:064x}").unlink()
    _emit(hook_module, fake_langfuse, "session-b", fixture_transcript_path("tool_turn"))
    assert not hook_module.session_state_path(f"{1:064x}").exists()


def test_a_session_an_old_hook_moved_on_after_retirement_resumes_from_there(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path, tmp_path: Path
) -> None:
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("", encoding="utf-8")
    key = hook_module.get_session_state_key("session-w", str(transcript))
    _write_legacy_state_with_dead_sessions(isolated_hook_state, count=1)
    legacy = isolated_hook_state / "langfuse_state.json"
    state = json.loads(legacy.read_text(encoding="utf-8"))
    state[key] = {"offset": 0, "turn_count": 0}
    legacy.write_text(json.dumps(state), encoding="utf-8")
    stamp = time.time() - (hook_module.LEGACY_RETIRE_HOURS + 1) * 3600
    os.utime(legacy, (stamp, stamp))
    _emit(hook_module, fake_langfuse, "other", fixture_transcript_path("tool_turn"))
    own = hook_module.session_state_path(key)
    assert own.exists()
    os.utime(own, (stamp, stamp))

    # The old hook wakes, sends this session's turn and saves its offset in the old file.
    shutil.copy(fixture_transcript_path("simple_turn"), transcript)
    state = json.loads(legacy.read_text(encoding="utf-8"))
    state[key] = {"offset": transcript.stat().st_size, "turn_count": 1, "buffer": ""}
    legacy.write_text(json.dumps(state), encoding="utf-8")

    assert _emit(hook_module, fake_langfuse, "session-w", transcript) == 0, "the old hook's turn was sent again"


def test_an_empty_idle_old_file_does_not_stop_the_hook(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, isolated_hook_state: Path
) -> None:
    isolated_hook_state.mkdir(parents=True, exist_ok=True)
    legacy = isolated_hook_state / "langfuse_state.json"
    legacy.write_text("{}", encoding="utf-8")
    stamp = time.time() - (hook_module.LEGACY_RETIRE_HOURS + 1) * 3600
    os.utime(legacy, (stamp, stamp))

    assert _emit(hook_module, fake_langfuse, "session-e", fixture_transcript_path("simple_turn")) == 1


def test_a_second_hook_waiting_on_the_lock_does_not_retire_again(
    hook_module: Any, isolated_hook_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_legacy_state_with_dead_sessions(isolated_hook_state, count=2)
    hook_module.migrate_legacy_state()
    legacy = isolated_hook_state / "langfuse_state.json"
    # An old hook saves fresh held rows after the first split.
    state = json.loads(legacy.read_text(encoding="utf-8"))
    state[f"{0:064x}"]["open_turn"] = {"rows": [{"uuid": "fresh"}]}
    legacy.write_text(json.dumps(state), encoding="utf-8")

    hook_module.migrate_legacy_state()  # a second hook that passed the marker check before the first finished

    assert json.loads(legacy.read_text(encoding="utf-8"))[f"{0:064x}"]["open_turn"] == {"rows": [{"uuid": "fresh"}]}
