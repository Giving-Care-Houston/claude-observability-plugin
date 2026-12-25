"""A backlog read in 64 MB pieces must send each turn once, with its real final answer."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest


def _config(hook_module: Any) -> Any:
    return hook_module.LangfuseConfig("public", "secret", "https://example.test", "user-1")


def _roots(fake_langfuse: Any) -> list[Any]:
    return [o for o in fake_langfuse.observations if o.name == "Conversational Turn"]


def _cut_after(transcript: Path, rows: int) -> int:
    return sum(len(line) for line in transcript.read_bytes().splitlines(keepends=True)[:rows])


def _emit_in_pieces(hook_module: Any, fake_langfuse: Any, transcript: Path, piece: int,
                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_module, "MAX_READ_BYTES", piece)
    hook_module.emit_new_turns_from_transcript(fake_langfuse, _config(hook_module), "session-cut", transcript)


def test_a_turn_cut_between_pieces_ends_with_its_final_answer(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = fixture_transcript_path("tool_turn")
    _emit_in_pieces(hook_module, fake_langfuse, transcript, _cut_after(transcript, 3), monkeypatch)

    roots = _roots(fake_langfuse)
    assert len(roots) == 1
    assert roots[0].output == {"role": "assistant", "content": "The file starts with a heading."}


def test_an_agent_turn_cut_between_pieces_ends_with_its_final_answer(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    transcript = fixture_transcript_path("async_agent_completed")
    _emit_in_pieces(hook_module, fake_langfuse, transcript, _cut_after(transcript, 13), monkeypatch)

    roots = _roots(fake_langfuse)
    assert len(roots) == 1
    assert roots[0].output == {"role": "assistant", "content": "Here is the summary."}


def test_a_failed_save_stops_the_catch_up_after_that_piece(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = fixture_transcript_path("simple_turn").read_text(encoding="utf-8")
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("".join(text.replace("simple-1", f"simple-1-n{n}") for n in range(5)), encoding="utf-8")
    monkeypatch.setattr(hook_module, "MAX_READ_BYTES", 512)

    def disk_full(path: Path, data: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(hook_module, "_write_json_atomic", disk_full)
    reads = []
    original = hook_module.read_new_jsonl

    def counting(path: Path, state: Any) -> Any:
        reads.append(state.offset)
        if len(reads) > 10:
            pytest.fail("catch-up kept looping after the save failed")
        return original(path, state)

    monkeypatch.setattr(hook_module, "read_new_jsonl", counting)
    logged: list[str] = []
    monkeypatch.setattr(hook_module, "info", lambda msg: logged.append(msg))

    hook_module.emit_new_turns_from_transcript(fake_langfuse, _config(hook_module), "session-full", transcript)

    assert reads == [0], "the same piece was read again after a failed save"
    assert sum("save" in m for m in logged) == 1, logged


def test_a_catch_up_stops_between_pieces_before_the_hook_timeout(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude Code cancels a hook at its timeout and drops whatever it had not
    flushed. The hook ends a long catch-up on its own, between pieces, so a cut
    never lands mid-piece; the next run carries on where it stopped."""
    text = fixture_transcript_path("simple_turn").read_text(encoding="utf-8")
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("".join(text.replace("simple-1", f"simple-1-n{n}") for n in range(5)), encoding="utf-8")
    monkeypatch.setattr(hook_module, "MAX_READ_BYTES", 512)
    monkeypatch.setattr(hook_module, "RUN_BUDGET_S", 0, raising=False)
    config = _config(hook_module)

    hook_module.emit_new_turns_from_transcript(fake_langfuse, config, "session-slow", transcript)
    assert len(_roots(fake_langfuse)) < 4, "the whole backlog went in one run despite the time budget"

    for _ in range(100):
        hook_module.emit_new_turns_from_transcript(fake_langfuse, config, "session-slow", transcript)
    assert len(_roots(fake_langfuse)) == 5, "a turn was lost or sent twice"


def test_session_end_reads_to_the_end_despite_the_run_budget(
    hook_module: Any, fixture_transcript_path: Any, fake_langfuse: Any, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = fixture_transcript_path("simple_turn").read_text(encoding="utf-8")
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("".join(text.replace("simple-1", f"simple-1-n{n}") for n in range(5)), encoding="utf-8")
    monkeypatch.setattr(hook_module, "MAX_READ_BYTES", 512)
    monkeypatch.setattr(hook_module, "RUN_BUDGET_S", 0)

    emitted = hook_module.emit_new_turns_from_transcript(
        fake_langfuse, _config(hook_module), "session-end", transcript, flush_deferred_agent_turns=True
    )

    assert emitted == 5, "no later run follows SessionEnd, so it must not pause"
