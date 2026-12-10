"""Group persisted Pydantic AI messages into first-class, 1-indexed conversation turns."""

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic_ai import ModelMessagesTypeAdapter
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from storyline.agent import visible_prompt_text
from storyline.room.transcript import SealedPredicate, tool_result_summary


@dataclass(frozen=True)
class ParsedToolCall:
    """One tool invocation inside a turn, paired with its outcome."""

    tool_call_id: str
    tool_name: str
    arguments: str
    result: str | None
    outcome: str
    sealed: bool


@dataclass(frozen=True)
class ParsedTurn:
    """One user prompt and everything the writer did in response."""

    turn_index: int
    user_prompt: str
    tool_calls: tuple[ParsedToolCall, ...]
    writer_reply: str
    sealed_touched: bool
    has_errors: bool
    raw_messages: tuple[ModelMessage, ...]

    def dump_raw_messages(self) -> list[dict[str, object]]:
        """Serialize the turn's underlying Pydantic AI messages as JSON-compatible dicts."""
        dumped = ModelMessagesTypeAdapter.dump_python(list(self.raw_messages), mode="json")
        return [item for item in dumped if isinstance(item, dict)]


def parse_turns(history: Sequence[ModelMessage], *, is_sealed: SealedPredicate | None = None) -> list[ParsedTurn]:
    """Partition ``history`` into 1-indexed turns starting at each visible user prompt."""
    results = {
        part.tool_call_id: tool_result_summary(part)
        for message in history
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart | RetryPromptPart) and part.tool_name is not None
    }

    groups: list[tuple[str, list[ModelMessage]]] = []
    for message in history:
        prompt_texts = _visible_prompts(message) if isinstance(message, ModelRequest) else []
        if prompt_texts:
            groups.append(("\n\n".join(prompt_texts), [message]))
        elif groups:
            groups[-1][1].append(message)
        else:
            groups.append(("", [message]))

    turns: list[ParsedTurn] = []
    for index, (user_prompt, messages) in enumerate(groups, start=1):
        tool_calls: list[ParsedToolCall] = []
        replies: list[str] = []
        has_errors = False
        sealed_touched = False

        for message in messages:
            if isinstance(message, ModelResponse):
                for part in message.parts:
                    if isinstance(part, TextPart) and part.content.strip():
                        replies.append(part.content)
                    elif isinstance(part, ToolCallPart):
                        result, outcome = results.get(part.tool_call_id, (None, "interrupted"))
                        sealed = is_sealed is not None and is_sealed(part.tool_name, part.args_as_dict())
                        if sealed:
                            sealed_touched = True
                        if outcome != "success":
                            has_errors = True
                        tool_calls.append(
                            ParsedToolCall(
                                tool_call_id=part.tool_call_id,
                                tool_name=part.tool_name,
                                arguments=part.args_as_json_str(),
                                result=result,
                                outcome=outcome,
                                sealed=sealed,
                            )
                        )
            elif isinstance(message, ModelRequest):
                if any(isinstance(part, RetryPromptPart) for part in message.parts):
                    has_errors = True

        turns.append(
            ParsedTurn(
                turn_index=index,
                user_prompt=user_prompt,
                tool_calls=tuple(tool_calls),
                writer_reply="\n\n".join(replies),
                sealed_touched=sealed_touched,
                has_errors=has_errors,
                raw_messages=tuple(messages),
            )
        )
    return turns


def _visible_prompts(message: ModelRequest) -> list[str]:
    prompts: list[str] = []
    for part in message.parts:
        if isinstance(part, UserPromptPart):
            text = visible_prompt_text(part.content)
            if text:
                prompts.append(text)
    return prompts
