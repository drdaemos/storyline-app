"""Tests for keeping saved conversations actionable."""

import pytest
from pydantic_ai import ModelRequest, ModelResponse, TextPart, ThinkingPart, ToolCallPart, ToolReturnPart
from pydantic_ai.messages import NativeToolCallPart, NativeToolReturnPart, RetryPromptPart, UserPromptPart

from storyline.agent import actionable_history, compact_history, without_last_turn
from storyline.agent.history import COMPACTION_EPOCH_TURNS


def _prompt(text: str) -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=text)])


def test_complete_history_is_unchanged() -> None:
    history = [
        _prompt("Continue."),
        ModelResponse(parts=[TextPart(content="Reading."), ToolCallPart(tool_name="read_lore", args={"filename": "a.md"}, tool_call_id="c1")]),
        ModelRequest(parts=[ToolReturnPart(tool_name="read_lore", content="A.", tool_call_id="c1")]),
        ModelResponse(parts=[TextPart(content="Done.")]),
    ]

    assert actionable_history(history) == history


def test_unanswered_tool_calls_are_dropped_and_the_rest_of_the_reply_kept() -> None:
    history = [
        _prompt("Try again."),
        ModelResponse(parts=[TextPart(content="Loading research."), ToolCallPart(tool_name="load_capability", args={"id": "research"}, tool_call_id="c1")]),
    ]

    repaired = actionable_history(history)

    assert repaired[0] == history[0]
    assert repaired[1].parts == [TextPart(content="Loading research.")]
    assert len(repaired) == 2


def test_a_reply_left_empty_is_dropped() -> None:
    history = [_prompt("Go."), ModelResponse(parts=[ToolCallPart(tool_name="set_agenda", args={}, tool_call_id="c1")])]

    assert actionable_history(history) == [history[0]]


def test_results_and_retries_without_their_call_are_dropped() -> None:
    history = [
        _prompt("Go."),
        ModelRequest(
            parts=[
                ToolReturnPart(tool_name="read_lore", content="A.", tool_call_id="gone"),
                RetryPromptPart(content="Bad args.", tool_name="edit_lore", tool_call_id="gone-too"),
                UserPromptPart(content="Still here."),
            ]
        ),
    ]

    repaired = actionable_history(history)

    assert repaired[0] == history[0]
    assert [part.content for part in repaired[1].parts] == ["Still here."]
    assert len(repaired) == 2


def test_a_retried_call_counts_as_answered() -> None:
    history = [
        _prompt("Go."),
        ModelResponse(parts=[ToolCallPart(tool_name="edit_lore", args={}, tool_call_id="c1")]),
        ModelRequest(parts=[RetryPromptPart(content="Bad args.", tool_name="edit_lore", tool_call_id="c1")]),
    ]

    assert actionable_history(history) == history


def test_native_calls_need_their_result_in_the_same_reply() -> None:
    searched = ModelResponse(
        parts=[
            NativeToolCallPart(tool_name="web_search", args={"query": "vampires"}, tool_call_id="s1"),
            NativeToolReturnPart(tool_name="web_search", content="results", tool_call_id="s1"),
            NativeToolCallPart(tool_name="web_search", args={"query": "cut off"}, tool_call_id="s2"),
            TextPart(content="Found some."),
        ]
    )

    (_, repaired) = actionable_history([_prompt("Research."), searched])

    assert [part.tool_call_id for part in repaired.parts if isinstance(part, NativeToolCallPart)] == ["s1"]


def _turn_start(text: str) -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=["<story-snapshot>\nThe story is empty.\n</story-snapshot>", text])])


def test_removing_the_last_turn_returns_what_the_user_wrote() -> None:
    first = [_turn_start("Plan it."), ModelResponse(parts=[TextPart(content="Planned.")])]
    last = [
        _turn_start("Write the opening."),
        ModelResponse(parts=[ToolCallPart(tool_name="read_lore", args={}, tool_call_id="c1")]),
        ModelRequest(parts=[ToolReturnPart(tool_name="read_lore", content="A.", tool_call_id="c1"), UserPromptPart(content="Make it rain.")]),
        ModelResponse(parts=[TextPart(content="Wrote it.")]),
    ]

    removed = without_last_turn([*first, *last])

    assert removed is not None
    assert removed.history == first
    assert removed.prompt == "Write the opening.\n\nMake it rain."


def test_an_empty_conversation_has_no_turn_to_remove() -> None:
    assert without_last_turn([]) is None


def test_histories_without_snapshots_remove_from_the_last_user_message() -> None:
    history = [_prompt("One."), ModelResponse(parts=[TextPart(content="A.")]), _prompt("Two."), ModelResponse(parts=[TextPart(content="B.")])]

    removed = without_last_turn(history)

    assert removed is not None
    assert removed.history == history[:2]
    assert removed.prompt == "Two."


def test_reused_tool_call_ids_are_paired_with_their_adjacent_request_only() -> None:
    history = [
        _prompt("Turn 1."),
        ModelResponse(parts=[ToolCallPart(tool_name="list_lore", args={}, tool_call_id="call_1")]),
        ModelRequest(parts=[ToolReturnPart(tool_name="list_lore", content="ok", tool_call_id="call_1")]),
        ModelResponse(parts=[TextPart(content="Done 1.")]),
        _prompt("Turn 2."),
        ModelResponse(parts=[ToolCallPart(tool_name="read_lore", args={"filename": "a.md"}, tool_call_id="call_1")]),
    ]

    repaired = actionable_history(history)

    assert repaired == history[:5]


def test_orphaned_native_tool_return_and_thinking_only_response_are_dropped() -> None:
    history = [
        _prompt("Go."),
        ModelResponse(parts=[ThinkingPart(content="Considering."), ToolCallPart(tool_name="list_lore", args={}, tool_call_id="c1")]),
        ModelResponse(parts=[NativeToolReturnPart(tool_name="web_search", content="orphan", tool_call_id="missing"), TextPart(content="Kept.")]),
    ]

    repaired = actionable_history(history)

    assert len(repaired) == 2
    assert repaired[0] == history[0]
    assert repaired[1].parts == [TextPart(content="Kept.")]


def _turn_messages(index: int, *, large_read: bool = False) -> list[ModelRequest | ModelResponse]:
    body = "Lore details. " * 80 if large_read else "Short lore."
    return [
        ModelRequest(parts=[UserPromptPart(content=[f"<story-snapshot>\nSnapshot {index}\n</story-snapshot>", f"User turn {index}"])]),
        ModelResponse(parts=[ThinkingPart(content=f"Private thought {index}"), ToolCallPart(tool_name="read_lore", args={"filename": "city.md"}, tool_call_id=f"c{index}")]),
        ModelRequest(parts=[ToolReturnPart(tool_name="read_lore", content=body, tool_call_id=f"c{index}")]),
        ModelResponse(parts=[ThinkingPart(content=f"Reply thought {index}"), TextPart(content=f"Reply {index}")]),
    ]


def test_compact_history_leaves_incomplete_epoch_unchanged() -> None:
    history = [message for index in range(COMPACTION_EPOCH_TURNS - 1) for message in _turn_messages(index, large_read=True)]

    assert compact_history(history) == history


def test_compact_history_compacts_completed_epochs_and_keeps_prefix_cache_stable() -> None:
    six_turns = [message for index in range(COMPACTION_EPOCH_TURNS) for message in _turn_messages(index, large_read=True)]
    seven_turns = [*six_turns, *_turn_messages(COMPACTION_EPOCH_TURNS, large_read=True)]
    eight_turns = [*seven_turns, *_turn_messages(COMPACTION_EPOCH_TURNS + 1, large_read=True)]

    compacted_six = compact_history(six_turns)
    compacted_seven = compact_history(seven_turns)
    compacted_eight = compact_history(eight_turns)

    # Prefix for the completed epoch is byte-identical across turns inside the active epoch.
    assert compacted_seven[: len(compacted_six)] == compacted_six
    assert compacted_eight[: len(compacted_six)] == compacted_six
    # Active epoch turns are untouched.
    assert compacted_eight[len(compacted_six) :] == eight_turns[len(six_turns) :]
    # Completed epoch stripped snapshots, stubbed read_lore returns, dropped old ThinkingParts, and kept tool pairing valid.
    first_prompt = compacted_six[0].parts[0]
    assert isinstance(first_prompt, UserPromptPart) and first_prompt.content == "User turn 0"
    assert not any(isinstance(part, ThinkingPart) for message in compacted_six if isinstance(message, ModelResponse) for part in message.parts)
    first_return = compacted_six[2].parts[0]
    assert isinstance(first_return, ToolReturnPart) and "compacted" in str(first_return.content)
    assert actionable_history(compacted_eight) == compacted_eight


def test_compact_history_preserves_thinking_only_response_and_rejects_invalid_epoch_size() -> None:
    history = [
        _prompt("Turn 1"),
        ModelResponse(parts=[ThinkingPart(content="Only thought")]),
        _prompt("Turn 2"),
        ModelResponse(parts=[TextPart(content="Done.")]),
    ]
    compacted = compact_history(history, epoch_turns=2)
    assert compacted[1].parts == [ThinkingPart(content="Only thought")]

    with pytest.raises(ValueError, match="at least 1"):
        compact_history(history, epoch_turns=0)
