"""Keeping a saved conversation actionable.

A run can stop between a model asking for a tool and the tool's result arriving: the user interrupts, a tool raises,
the process dies. A history saved at that moment holds a tool call without its result, and every provider rejects
such a conversation on the next turn. Calls without results, and results whose call is gone, are dropped instead;
the story files already show whatever those tools changed.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from pydantic_ai.messages import (
    BaseToolCallPart,
    ModelMessage,
    ModelRequest,
    ModelRequestPart,
    ModelResponse,
    ModelResponsePart,
    NativeToolCallPart,
    NativeToolReturnPart,
    RetryPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from storyline.agent.story_context import is_snapshot_item, is_table_snapshot_item, visible_prompt_text


def actionable_history(messages: Sequence[ModelMessage]) -> list[ModelMessage]:
    """Return the conversation without unanswered tool calls or orphaned results, so the next turn can run on it."""
    repaired: list[ModelMessage] = []
    last_kept_calls: set[str] = set()
    for index, message in enumerate(messages):
        if isinstance(message, ModelResponse):
            next_message = messages[index + 1] if index + 1 < len(messages) else None
            next_answered = (
                {part.tool_call_id for part in next_message.parts if _is_function_result(part)}
                if isinstance(next_message, ModelRequest)
                else set()
            )
            native_calls = {part.tool_call_id for part in message.parts if isinstance(part, NativeToolCallPart)}
            native_results = {part.tool_call_id for part in message.parts if isinstance(part, NativeToolReturnPart)}
            parts = [part for part in message.parts if _keep_response_part(part, next_answered, native_calls, native_results)]
            dropped_tool_call = any(isinstance(part, BaseToolCallPart) and part not in parts for part in message.parts)
            if dropped_tool_call and parts and all(isinstance(part, ThinkingPart) for part in parts):
                parts = []
            last_kept_calls = {part.tool_call_id for part in parts if isinstance(part, ToolCallPart)}
            if parts:
                repaired.append(message if len(parts) == len(message.parts) else _with_parts(message, parts))
        else:
            request_parts = [part for part in message.parts if not _is_function_result(part) or part.tool_call_id in last_kept_calls]
            last_kept_calls = set()
            if request_parts:
                repaired.append(message if len(request_parts) == len(message.parts) else _with_parts(message, request_parts))
    return repaired


@dataclass(frozen=True)
class RemovedTurn:
    """The conversation without its last turn, and what the user wrote in that turn."""

    history: list[ModelMessage]
    prompt: str


def without_last_turn(messages: Sequence[ModelMessage]) -> RemovedTurn | None:
    """Remove the last turn: the user's message that started it and everything after, including messages sent mid-turn.

    A turn starts with the message carrying the story snapshot; histories from before snapshots fall back to the last
    message the user typed. Returns None when there is no turn to remove.
    """
    start = _last_turn_start(messages)
    if start is None:
        return None
    prompt = "\n\n".join(text for message in messages[start:] for text in _user_texts(message))
    return RemovedTurn(history=list(messages[:start]), prompt=prompt)


def current_turn_user_texts(messages: Sequence[ModelMessage]) -> list[str]:
    """Return every visible user prompt in the current turn, in order (including mid-turn steering messages)."""
    start = _last_turn_start(messages)
    if start is None:
        return []
    return [text for message in messages[start:] for text in _user_texts(message)]


COMPACTION_EPOCH_TURNS = 6
"""Compact completed turns in fixed epochs so provider prompt caching stays hot for every turn within an epoch."""
COMPACTED_TOOL_RESULT_CHARS = 400
"""Tool results longer than this in compacted epochs are replaced by a short pointer to the files on disk."""
COMPACTABLE_TOOL_NAMES = frozenset({"read_lore", "read_script", "list_lore", "request_review", "request_reading"})
"""Read/review tool outputs in compacted epochs are always stubbed because the story files remain authoritative."""


def compact_history(messages: Sequence[ModelMessage], *, epoch_turns: int = COMPACTION_EPOCH_TURNS) -> list[ModelMessage]:
    """Project a conversation for the model by compacting completed epochs while leaving recent turns untouched.

    Full history remains on disk for undo and UI replay. In completed epochs (multiples of ``epoch_turns``),
    stale ``<story-snapshot>`` blocks are stripped from user prompts, bulky read/review tool outputs are replaced
    with compact stubs pointing back to the story files, and old thinking parts are dropped when other parts exist.
    """
    if epoch_turns < 1:
        raise ValueError("epoch_turns must be at least 1.")
    starts = _turn_start_indices(messages)
    compacted_turns = (len(starts) // epoch_turns) * epoch_turns
    if compacted_turns == 0:
        return list(messages)
    cutoff = starts[compacted_turns] if compacted_turns < len(starts) else len(messages)
    projected: list[ModelMessage] = []
    for index, message in enumerate(messages):
        if index >= cutoff:
            projected.append(message)
        else:
            projected.append(_compact_message(message))
    return projected


def _compact_message(message: ModelMessage) -> ModelMessage:
    if isinstance(message, ModelRequest):
        changed = False
        new_parts: list[ModelRequestPart] = []
        for part in message.parts:
            compacted = _compact_request_part(part)
            if compacted is not part:
                changed = True
            new_parts.append(compacted)
        return _with_parts(message, new_parts) if changed else message
    kept = [part for part in message.parts if not isinstance(part, ThinkingPart)]
    if kept and len(kept) < len(message.parts):
        return _with_parts(message, kept)
    return message


def _compact_request_part(part: ModelRequestPart) -> ModelRequestPart:
    if isinstance(part, UserPromptPart) and not isinstance(part.content, str):
        non_snapshot = [item for item in part.content if not is_snapshot_item(item)]
        if len(non_snapshot) != len(part.content):
            if len(non_snapshot) == 1 and isinstance(non_snapshot[0], str):
                return replace(part, content=non_snapshot[0])
            return replace(part, content=non_snapshot or "")
        return part
    if isinstance(part, ToolReturnPart):
        if part.tool_name in COMPACTABLE_TOOL_NAMES or len(str(part.content)) > COMPACTED_TOOL_RESULT_CHARS:
            stub = f"[Earlier {part.tool_name} output compacted — check the current snapshot or re-read from disk if needed.]"
            return replace(part, content=stub)
    return part


def project_play_history(messages: Sequence[ModelMessage], *, epoch_turns: int = COMPACTION_EPOCH_TURNS) -> list[ModelMessage]:
    """Project conversation history for the cached PLAY lane.

    Drops pure table-lane turns (started with ``<table-snapshot>``) so OOC/meta exchanges never pollute PLAY or
    bust its prompt cache, then applies epoch compaction to the remaining play turns. Full history stays intact
    on disk for UI replay and ``undo_last_turn``.
    """
    starts = _turn_start_indices(messages)
    if not starts:
        return compact_history(messages, epoch_turns=epoch_turns)
    play_only: list[ModelMessage] = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(messages)
        if not _is_table_turn_start(messages[start]):
            play_only.extend(messages[start:end])
    return compact_history(play_only, epoch_turns=epoch_turns)


def _is_table_turn_start(message: ModelMessage) -> bool:
    return isinstance(message, ModelRequest) and any(
        isinstance(part, UserPromptPart) and not isinstance(part.content, str) and bool(part.content) and is_table_snapshot_item(part.content[0])
        for part in message.parts
    )


def _turn_start_indices(messages: Sequence[ModelMessage]) -> list[int]:
    starts = [index for index, message in enumerate(messages) if _starts_turn(message)]
    if not starts:
        starts = [index for index, message in enumerate(messages) if _user_texts(message)]
    return starts


def _last_turn_start(messages: Sequence[ModelMessage]) -> int | None:
    starts = _turn_start_indices(messages)
    return starts[-1] if starts else None


def _starts_turn(message: ModelMessage) -> bool:
    return isinstance(message, ModelRequest) and any(
        isinstance(part, UserPromptPart) and not isinstance(part.content, str) and bool(part.content) and is_snapshot_item(part.content[0])
        for part in message.parts
    )


def _user_texts(message: ModelMessage) -> list[str]:
    if not isinstance(message, ModelRequest):
        return []
    texts = (visible_prompt_text(part.content) for part in message.parts if isinstance(part, UserPromptPart))
    return [text for text in texts if text]


def _keep_response_part(
    part: ModelResponsePart,
    answered: set[str],
    native_calls: set[str],
    native_results: set[str],
) -> bool:
    if isinstance(part, NativeToolCallPart):
        return part.tool_call_id in native_results
    if isinstance(part, NativeToolReturnPart):
        return part.tool_call_id in native_calls
    if isinstance(part, BaseToolCallPart):
        return part.tool_call_id in answered
    if isinstance(part, TextPart):
        return True
    return True


def _is_function_result(part: ModelRequestPart) -> bool:
    """Tool results and tool retries; a retry without a tool name answers the final output and has no call."""
    return isinstance(part, ToolReturnPart) or (isinstance(part, RetryPromptPart) and part.tool_name is not None)


def _with_parts[M: (ModelRequest, ModelResponse)](message: M, parts: Sequence[ModelRequestPart] | Sequence[ModelResponsePart]) -> M:
    return replace(message, parts=list(parts))
