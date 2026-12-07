"""Tests for a story's conversation with the writer, driven by scripted models."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from pydantic_ai import ModelRequest, ModelResponse, TextPart, ThinkingPart, ToolCallPart, ToolReturnPart
from pydantic_ai.messages import ModelMessage, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from storyline.agent import ModelNameError, PromptDelivered, TurnOutcome, WritingSession, WritingTurn, create_writer_agent, turn_prompt, visible_prompt_text
from storyline.agent.writing_session import RETRY_REASONING_EFFORT
from storyline.registry import MECHANICS
from storyline.workspace.file_story import AGENDA_FILENAME, CONVERSATION_HISTORY_FILENAME, FileStory

DEFAULT_MODEL = "openrouter:default/model"


def _story(tmp_path) -> FileStory:
    tmp_path.mkdir(exist_ok=True)
    return FileStory(tmp_path)


def _user_request(text: str) -> ModelRequest:
    return ModelRequest(parts=[UserPromptPart(content=text)])


def _user_prompts(messages: list[ModelMessage]) -> list[str]:
    texts = [visible_prompt_text(part.content) for message in messages if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, UserPromptPart)]
    return [text for text in texts if text]


def _is_actionable(messages: list[ModelMessage]) -> bool:
    calls = {part.tool_call_id for message in messages if isinstance(message, ModelResponse) for part in message.parts if isinstance(part, ToolCallPart)}
    results = {part.tool_call_id for message in messages if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, ToolReturnPart)}
    return calls == results


async def _say_done(_: list[ModelMessage], __: AgentInfo) -> AsyncIterator[str]:
    yield "Done."


async def _open(story: FileStory) -> WritingSession:
    return await WritingSession.open(story=story, agent=create_writer_agent(), default_model_name=DEFAULT_MODEL, registry=MECHANICS)


async def _consume(turn: WritingTurn) -> None:
    async for _ in turn.events():
        pass


def _blocks_after_a_tool_call(started: asyncio.Event):
    """A model that calls a tool, then waits forever for its next step."""
    never = asyncio.Event()

    async def stream_response(messages: list[ModelMessage], _: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        if any(isinstance(message, ModelResponse) for message in messages):
            started.set()
            await never.wait()
        yield {0: DeltaToolCall(name="list_lore", json_args="{}", tool_call_id="c1")}

    return FunctionModel(stream_function=stream_response)


@pytest.mark.asyncio
async def test_a_turn_saves_the_conversation_and_remembers_the_model(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    with agent.override(model=FunctionModel(stream_function=_say_done)):
        turn = session.turn("Continue.")
        await _consume(turn)

    assert turn.outcome is TurnOutcome.COMPLETED
    assert turn.reply == "Done."
    assert turn.usage.requests == 1
    assert await story.read_message_history() == session.message_history
    assert len(session.message_history) == 2
    assert await story.read_model_name() == DEFAULT_MODEL


@pytest.mark.asyncio
async def test_a_failed_turn_reports_its_error(tmp_path) -> None:
    agent = create_writer_agent()
    session = await WritingSession.open(story=_story(tmp_path), agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)

    async def explode(_: list[ModelMessage], __: AgentInfo) -> AsyncIterator[str]:
        raise RuntimeError("provider down")
        yield ""

    with agent.override(model=FunctionModel(stream_function=explode)):
        turn = session.turn("Continue.")
        await _consume(turn)

    assert turn.outcome is TurnOutcome.FAILED
    assert str(turn.error) == "provider down"


@pytest.mark.asyncio
async def test_a_failed_turn_keeps_the_users_message_in_an_actionable_history(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)

    async def explode(_: list[ModelMessage], __: AgentInfo) -> AsyncIterator[str]:
        raise RuntimeError("provider down")
        yield ""

    with agent.override(model=FunctionModel(stream_function=explode)):
        turn = session.turn("Set up the agenda.")
        await _consume(turn)

    saved = await story.read_message_history()
    assert turn.outcome is TurnOutcome.FAILED
    assert _user_prompts(saved) == ["Set up the agenda."]
    assert _is_actionable(saved)
    assert session.message_history == saved


@pytest.mark.asyncio
async def test_the_users_prompt_is_saved_before_the_model_answers(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    saved_while_answering: list[ModelMessage] = []

    async def answer(_: list[ModelMessage], __: AgentInfo) -> AsyncIterator[str]:
        saved_while_answering.extend(await story.read_message_history())
        yield "Done."

    with agent.override(model=FunctionModel(stream_function=answer)):
        turn = session.turn("Open with the storm.")
        await _consume(turn)

    assert turn.outcome is TurnOutcome.COMPLETED
    assert _user_prompts(saved_while_answering) == ["Open with the storm."]
    assert _user_prompts(await story.read_message_history()) == ["Open with the storm."]
    assert len(session.message_history) == 2


@pytest.mark.asyncio
async def test_a_turn_that_cannot_start_a_run_still_keeps_the_users_prompt(tmp_path) -> None:
    story = _story(tmp_path)
    session = await WritingSession.open(story=story, agent=create_writer_agent(), default_model_name="not-a-model", registry=MECHANICS)

    turn = session.turn("Continue the scene.")
    await _consume(turn)

    assert turn.outcome is TurnOutcome.FAILED
    assert _user_prompts(await story.read_message_history()) == ["Continue the scene."]


@pytest.mark.asyncio
async def test_open_repairs_a_history_with_an_unanswered_tool_call_and_writes_it_back(tmp_path) -> None:
    story = _story(tmp_path)
    await story.write_message_history(
        message_history=[
            _user_request("Try again."),
            ModelResponse(parts=[TextPart(content="Loading."), ToolCallPart(tool_name="load_capability", args={}, tool_call_id="c1")]),
        ]
    )

    session = await _open(story)

    for messages in (session.message_history, await story.read_message_history()):
        assert not any(isinstance(part, ToolCallPart) for message in messages for part in message.parts)
        assert len(messages) == 2


@pytest.mark.asyncio
async def test_unreadable_history_is_archived_and_reported(tmp_path) -> None:
    story = _story(tmp_path)
    (tmp_path / CONVERSATION_HISTORY_FILENAME).write_text("not json", encoding="utf-8")

    session = await _open(story)

    assert session.message_history == []
    assert session.archived_history is not None
    assert (tmp_path / session.archived_history.archive_name).exists()
    assert not (tmp_path / CONVERSATION_HISTORY_FILENAME).exists()


@pytest.mark.asyncio
async def test_the_model_remembered_in_the_story_wins_over_the_default(tmp_path) -> None:
    story = _story(tmp_path)
    fresh = await _open(story)
    assert (fresh.model_name, fresh.model_from_story) == (DEFAULT_MODEL, False)

    await story.write_model_name(model_name="openrouter:story/model")
    remembered = await _open(story)

    assert (remembered.model_name, remembered.model_from_story) == ("openrouter:story/model", True)


@pytest.mark.asyncio
async def test_set_model_is_remembered_in_the_story(tmp_path) -> None:
    story = _story(tmp_path)
    session = await _open(story)

    await session.set_model("openrouter:other/model")

    assert session.model_name == "openrouter:other/model"
    assert await story.read_model_name() == "openrouter:other/model"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["not-a-valid-model", "nosuchprovider:model", "openrouter:", ":model", "  "])
async def test_set_model_refuses_names_no_turn_could_run_on(tmp_path, name: str) -> None:
    story = _story(tmp_path)
    session = await _open(story)

    with pytest.raises(ModelNameError):
        await session.set_model(name)

    assert session.model_name == DEFAULT_MODEL
    assert await story.read_model_name() is None


@pytest.mark.asyncio
async def test_clear_starts_a_new_conversation(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    with agent.override(model=FunctionModel(stream_function=_say_done)):
        await _consume(session.turn("Continue."))
    assert session.message_history

    await session.clear()

    assert session.message_history == []
    assert await story.read_message_history() == []


@pytest.mark.asyncio
async def test_cancelling_a_turn_leaves_an_actionable_history_and_reports_it_interrupted(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    started = asyncio.Event()

    with agent.override(model=_blocks_after_a_tool_call(started)):
        turn = session.turn("Write the opening.")
        task = asyncio.create_task(_consume(turn))
        await started.wait()
        turn.cancel()
        await task

    assert turn.outcome is TurnOutcome.INTERRUPTED
    saved = await story.read_message_history()
    assert _user_prompts(saved) == ["Write the opening."]
    assert _is_actionable(saved)
    assert session.message_history == saved


@pytest.mark.asyncio
async def test_cancelling_the_task_running_a_turn_still_saves_an_actionable_history(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    started = asyncio.Event()

    with agent.override(model=_blocks_after_a_tool_call(started)):
        turn = session.turn("Write the opening.")
        task = asyncio.create_task(_consume(turn))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert turn.outcome is TurnOutcome.INTERRUPTED
    saved = await story.read_message_history()
    assert _user_prompts(saved) == ["Write the opening."]
    assert _is_actionable(saved)


@pytest.mark.asyncio
async def test_prompts_enqueued_before_the_run_starts_are_delivered(tmp_path) -> None:
    agent = create_writer_agent()
    session = await WritingSession.open(story=_story(tmp_path), agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    seen: list[list[str]] = []

    async def stream_response(messages: list[ModelMessage], _: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        seen.append(_user_prompts(messages))
        if len(seen) == 1:
            yield {0: DeltaToolCall(name="list_lore", json_args="{}", tool_call_id="c1")}
        else:
            yield "Added rain."

    with agent.override(model=FunctionModel(stream_function=stream_response)):
        turn = session.turn("Write the opening.")
        enqueue_id = turn.enqueue("Also make it rain.")
        events = [event async for event in turn.events()]

    assert [event.enqueue_id for event in events if isinstance(event, PromptDelivered)] == [enqueue_id]
    assert "Also make it rain." in seen[-1]
    assert turn.undelivered_prompts == ()
    assert turn.outcome is TurnOutcome.COMPLETED


@pytest.mark.asyncio
async def test_prompts_the_agent_never_read_are_reported_in_order(tmp_path) -> None:
    agent = create_writer_agent()
    session = await WritingSession.open(story=_story(tmp_path), agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    started = asyncio.Event()

    with agent.override(model=_blocks_after_a_tool_call(started)):
        turn = session.turn("Write the opening.")
        task = asyncio.create_task(_consume(turn))
        await started.wait()
        turn.cancel()
        turn.enqueue("First.")
        turn.enqueue("Second.")
        await task

    assert turn.outcome is TurnOutcome.INTERRUPTED
    assert turn.undelivered_prompts == ("First.", "Second.")


@pytest.mark.asyncio
async def test_undoing_the_last_turn_saves_the_shorter_conversation_and_returns_the_prompt(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    with agent.override(model=FunctionModel(stream_function=_say_done)):
        for prompt in ("First.", "Second."):
            await _consume(session.turn(prompt))

    assert await session.undo_last_turn() == "Second."
    assert _user_prompts(await story.read_message_history()) == ["First."]
    assert _user_prompts(session.message_history) == ["First."]

    assert await session.undo_last_turn() == "First."
    assert await session.undo_last_turn() is None


@pytest.mark.asyncio
async def test_run_tracks_delivered_enqueued_prompts_and_set_model_updates_from_story(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    calls = 0

    def model(messages: list[ModelMessage], _: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="list_lore", args={}, tool_call_id="c1")])
        return ModelResponse(parts=[TextPart(content="Done.")])

    with agent.override(model=FunctionModel(model)):
        turn = session.turn("Start.")
        turn.enqueue("Mid-turn note.")
        await turn.run()

    assert turn.outcome is TurnOutcome.COMPLETED
    assert turn.undelivered_prompts == ()

    await session.set_model("openrouter:other/model")
    assert session.model_from_story is True


@pytest.mark.asyncio
async def test_set_model_does_not_mutate_memory_if_writing_fails(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    story = _story(tmp_path)
    session = await _open(story)

    async def fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("read-only filesystem")

    monkeypatch.setattr(story, "write_model_name", fail_write)
    with pytest.raises(OSError, match="read-only"):
        await session.set_model("openrouter:other/model")

    assert session.model_name == DEFAULT_MODEL
    assert session.model_from_story is False


@pytest.mark.asyncio
async def test_early_cancel_preserves_user_prompt_and_turn_prompt_survives_corrupt_agenda(tmp_path) -> None:
    story = _story(tmp_path)
    (tmp_path / AGENDA_FILENAME).write_text("corrupt", encoding="utf-8")

    prompt_parts = await turn_prompt(story, "<story-snapshot> literal user text", (), registry=MECHANICS)
    assert visible_prompt_text(prompt_parts) == "<story-snapshot> literal user text"
    assert AGENDA_FILENAME in str(prompt_parts[0])

    started = asyncio.Event()

    async def stall(_: list[ModelMessage], __: AgentInfo) -> AsyncIterator[str]:
        started.set()
        await asyncio.Event().wait()
        yield "never"

    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    with agent.override(model=FunctionModel(stream_function=stall)):
        turn = session.turn("Keep this prompt.")
        task = asyncio.create_task(_consume(turn))
        await started.wait()
        turn.cancel()
        await task

    assert turn.outcome is TurnOutcome.INTERRUPTED
    assert _user_prompts(await story.read_message_history()) == ["Keep this prompt."]


# A response that spends the whole output cap reasoning


def _reasons_past_the_cap(*, cut_offs: int, efforts: list[str | None]):
    """A model that calls a tool, then answers with reasoning cut off by the cap ``cut_offs`` times, then says done."""
    responses = 0

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal responses
        responses += 1
        efforts.append((info.model_settings or {}).get("openrouter_reasoning", {}).get("effort"))
        if responses == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="list_lore", args={}, tool_call_id="c1")])
        if responses <= 1 + cut_offs:
            return ModelResponse(parts=[ThinkingPart(content="Let me think. " * 50)], finish_reason="length")
        return ModelResponse(parts=[TextPart(content="Done.")])

    return FunctionModel(respond)


@pytest.mark.asyncio
async def test_a_response_cut_off_while_reasoning_is_retried_once_with_less_reasoning(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    efforts: list[str | None] = []

    with agent.override(model=_reasons_past_the_cap(cut_offs=1, efforts=efforts)):
        turn = session.turn("Write the next scene.")
        await turn.run()

    saved = await story.read_message_history()
    assert turn.outcome is TurnOutcome.COMPLETED and turn.reply == "Done."
    assert efforts[-1] == RETRY_REASONING_EFFORT and efforts[0] != RETRY_REASONING_EFFORT
    assert _user_prompts(saved) == ["Write the next scene."]
    assert _is_actionable(saved)
    assert not any(isinstance(message, ModelResponse) and all(isinstance(part, ThinkingPart) for part in message.parts) for message in saved)
    assert turn.usage.requests == 3


@pytest.mark.asyncio
async def test_a_second_cut_off_fails_the_turn_and_keeps_what_it_did(tmp_path) -> None:
    story = _story(tmp_path)
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    efforts: list[str | None] = []

    with agent.override(model=_reasons_past_the_cap(cut_offs=2, efforts=efforts)):
        turn = session.turn("Write the next scene.")
        await turn.run()

    saved = await story.read_message_history()
    assert turn.outcome is TurnOutcome.FAILED
    assert len(efforts) == 3
    assert any(isinstance(part, ToolReturnPart) for message in saved if isinstance(message, ModelRequest) for part in message.parts)


@pytest.mark.asyncio
async def test_session_sends_compacted_history_after_epoch_while_preserving_full_history_on_disk(tmp_path) -> None:
    story = _story(tmp_path)
    await story.write_lore(filename="city.md", content="---\nsummary: Port city.\nkeywords: harbour\n---\n" + ("Detailed harbour canon. " * 60))
    agent = create_writer_agent()
    session = await WritingSession.open(story=story, agent=agent, default_model_name=DEFAULT_MODEL, registry=MECHANICS)
    seen_histories: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        seen_histories.append(list(messages))
        last = messages[-1]
        if isinstance(last, ModelRequest) and any(isinstance(part, UserPromptPart) for part in last.parts):
            user_parts = [part for part in last.parts if isinstance(part, UserPromptPart)]
            if any("Turn 1" in str(part.content) for part in user_parts):
                return ModelResponse(parts=[ToolCallPart(tool_name="read_lore", args={"filename": "city.md"}, tool_call_id="read-1")])
        return ModelResponse(parts=[TextPart(content="Noted.")])

    with agent.override(model=FunctionModel(respond)):
        for index in range(1, 8):
            turn = session.turn(f"Turn {index}")
            await turn.run()
            assert turn.outcome is TurnOutcome.COMPLETED

    # Turn 7's request saw the completed epoch (turns 1..6) compacted: turn 1 snapshot stripped and read_lore stubbed.
    turn_7_messages = seen_histories[-1]
    turn_1_prompt = turn_7_messages[0].parts[0]
    assert isinstance(turn_1_prompt, UserPromptPart) and turn_1_prompt.content == "Turn 1"
    turn_1_return = next(
        part for message in turn_7_messages if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, ToolReturnPart) and part.tool_call_id == "read-1"
    )
    assert "compacted" in str(turn_1_return.content)

    # Disk history remains completely uncompacted (with original snapshot and full read_lore output).
    saved = await story.read_message_history()
    saved_prompt = saved[0].parts[0]
    assert isinstance(saved_prompt, UserPromptPart) and isinstance(saved_prompt.content, list)
    assert any("<story-snapshot>" in str(item) for item in saved_prompt.content)
    saved_return = next(
        part for message in saved if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, ToolReturnPart) and part.tool_call_id == "read-1"
    )
    assert "Detailed harbour canon." in str(saved_return.content)
