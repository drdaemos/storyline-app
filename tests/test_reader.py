"""Tests for the reader mechanic: what the cold reader is given, how its reading reads and how it fails."""

import json
from collections.abc import Callable

import pytest
from pydantic_ai import ModelResponse, TextPart, ThinkingPart, ToolCallPart
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel

from storyline.agent import TurnOutcome, WritingSession, create_writer_agent, tool_call_is_sealed
from storyline.agent.reader import USER_WORDS_CHARACTERS, user_words
from storyline.agent.reviewer import REVIEW_MODEL_ENV_VAR
from storyline.mechanics import Mechanic, resolve_mechanics
from storyline.presets import BUNDLED_PRESETS
from storyline.registry import MECHANICS, build_mechanics
from storyline.workspace import StorySetup
from storyline.workspace.file_story import FileStory
from tests.mechanics_support import run_turn, story_with, tool_returns, user_prompts

PITCH = "A salvage diver finds her missing brother's dive tag in a wreck that sank before he was born."
READING = {"pull": "his dive tag", "drag": "nothing", "generic": ["the corporation that owns the wrecks"], "question": "How did the tag get there?", "verdict": "hooked"}


class Reader:
    """A fake reader model: records everything it is asked and answers with a scripted reading."""

    def __init__(self, reading: dict[str, object] | None = None, *, error: Exception | None = None) -> None:
        self.reading = reading if reading is not None else READING
        self.error = error
        self.instructions: list[str] = []
        self.tools: list[list[str]] = []
        self.output_tools: list[list[str]] = []
        self.text_output: list[bool] = []
        self.prompts: list[list[str]] = []
        self.model = FunctionModel(self.respond)

    def respond(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.instructions.append(str(info.instructions))
        self.tools.append([tool.name for tool in info.function_tools])
        self.output_tools.append([tool.name for tool in info.output_tools])
        self.text_output.append(info.allow_text_output)
        self.prompts.append(user_prompts(messages))
        if self.error is not None:
            raise self.error
        return ModelResponse(parts=[TextPart(content=json.dumps(self.reading))])


def _writer(reader: Reader, text: str = PITCH) -> FunctionModel:
    """A writer that asks for one reading per turn and then stops; a request without the writer's tools goes to the reader."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if not any(tool.name == "request_reading" for tool in info.function_tools):
            return reader.respond(messages, info)
        if not tool_returns(messages[-1:]):
            return ModelResponse(parts=[ToolCallPart(tool_name="request_reading", args={"text": text}, tool_call_id="call-0")])
        return ModelResponse(parts=[TextPart(content="Done.")])

    return FunctionModel(respond)


async def _read(tmp_path, reader: Reader, *, prompt: str = "I like salvage crews and drowned cities.", mechanic: Mechanic | None = None):
    story = await story_with(tmp_path, preset="co-writing", mechanics=("reader",))
    _, outcome, results = await run_turn(story, _writer(reader), prompt, replacing={"reader": mechanic or MECHANICS["reader"]})
    return outcome, results


# What the reader is given


@pytest.mark.asyncio
async def test_the_reader_gets_what_the_user_said_and_the_text_but_no_story_files(tmp_path) -> None:
    reader = Reader()

    await _read(tmp_path, reader, prompt="I like salvage crews and drowned cities.")

    [request] = reader.prompts[0]
    assert "I like salvage crews and drowned cities." in request and PITCH in request
    assert request.index("drowned cities") < request.index(PITCH)
    assert "<story-snapshot>" not in request and "sealed/vera.md" not in request
    assert reader.tools[0] == []


@pytest.mark.asyncio
async def test_the_reader_answers_in_text_so_no_tool_call_is_forced_on_its_model(tmp_path) -> None:
    reader = Reader()

    await _read(tmp_path, reader)

    assert reader.output_tools[0] == [] and reader.text_output[0] is True
    assert "reader" in reader.instructions[0].lower()


@pytest.mark.asyncio
async def test_the_reader_is_told_when_the_user_has_said_nothing(tmp_path) -> None:
    reader = Reader()

    await _read(tmp_path, reader, prompt="")

    assert "not said anything" in reader.prompts[0][0]


@pytest.mark.asyncio
async def test_the_reader_keeps_the_newest_of_what_the_user_said_within_its_budget(tmp_path) -> None:
    reader = Reader()
    story = await story_with(tmp_path, preset="co-writing", mechanics=("reader",))
    session = await WritingSession.open(story=story, agent=create_writer_agent(), model=_writer(reader), registry=MECHANICS)
    await session.turn("OLD " + "a" * USER_WORDS_CHARACTERS).run()
    first_turn_readings = len(reader.prompts)

    await session.turn("Start over.").run()

    [request] = reader.prompts[first_turn_readings]
    assert "Start over." in request and "OLD" not in request


# Readings


@pytest.mark.asyncio
async def test_a_reading_reports_the_verdict_what_pulled_what_dragged_what_was_generic_and_the_open_question(tmp_path) -> None:
    outcome, [result] = await _read(tmp_path, Reader())

    text = str(result.content)
    assert outcome is TurnOutcome.COMPLETED and result.outcome == "success"
    assert "hooked" in text and "his dive tag" in text and "the corporation that owns the wrecks" in text and "How did the tag get there?" in text


@pytest.mark.asyncio
async def test_a_flat_reading_with_nothing_familiar_and_no_question_says_so(tmp_path) -> None:
    reading = {"pull": "nothing", "drag": "the first line", "generic": [], "question": "", "verdict": "flat"}

    _, [result] = await _read(tmp_path, Reader(reading))

    lines = str(result.content).splitlines()
    assert lines[0] == "Verdict: flat."
    assert any(line.startswith("Seen before: nothing") for line in lines)
    assert any(line.startswith("Wants to know: nothing") for line in lines)


@pytest.mark.asyncio
async def test_a_reading_with_an_unknown_verdict_is_not_accepted(tmp_path) -> None:
    _, [result] = await _read(tmp_path, Reader({**READING, "verdict": "great"}))

    assert result.outcome == "failed"


# Failure and the reader's model


@pytest.mark.asyncio
async def test_a_reader_that_fails_fails_the_tool_and_not_the_turn(tmp_path) -> None:
    outcome, [result] = await _read(tmp_path, Reader(error=RuntimeError("provider down")))

    assert outcome is TurnOutcome.COMPLETED
    assert result.outcome == "failed" and "reader" in str(result.content).lower()


def _resolver(models: dict[str, FunctionModel]) -> Callable[[str], FunctionModel]:
    return lambda name: models[name]


@pytest.mark.asyncio
async def test_the_review_model_named_in_the_environment_reads_when_it_is_set(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(REVIEW_MODEL_ENV_VAR, "openai:reader")
    elsewhere, writer = Reader(), Reader()
    mechanic = build_mechanics(review_model_resolver=_resolver({"openai:reader": elsewhere.model}))["reader"]

    _, [result] = await _read(tmp_path, writer, mechanic=mechanic)

    assert "hooked" in str(result.content)
    assert len(elsewhere.prompts) == 1 and writer.prompts == []


@pytest.mark.asyncio
async def test_the_writers_model_reads_when_nothing_is_set(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(REVIEW_MODEL_ENV_VAR, raising=False)
    writer = Reader()

    await _read(tmp_path, writer)

    assert len(writer.prompts) == 1


@pytest.mark.asyncio
async def test_request_reading_rejects_blank_text(tmp_path) -> None:
    reader = Reader()
    story = await story_with(tmp_path, preset="co-writing", mechanics=("reader",))
    _, outcome, [result] = await run_turn(story, _writer(reader, text="   \n  "), "Pitch something.")

    assert outcome is TurnOutcome.COMPLETED
    assert result.outcome == "failed"
    assert reader.prompts == []


@pytest.mark.asyncio
async def test_invalid_review_model_fails_the_reader_tool_without_leaking_review_error(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(REVIEW_MODEL_ENV_VAR, "not-a-model")
    reader = Reader()

    outcome, [result] = await _read(tmp_path, reader)

    assert outcome is TurnOutcome.COMPLETED
    assert result.outcome == "failed" and REVIEW_MODEL_ENV_VAR in str(result.content)
    assert reader.prompts == []


def test_user_words_returns_empty_when_limit_is_non_positive() -> None:
    assert user_words([], limit=0) == []
    assert user_words([], limit=-5) == []


# Registration


def test_the_reader_needs_nothing_else_offers_one_tool_and_seals_nothing() -> None:
    reader = MECHANICS["reader"]

    assert [mechanic.id for mechanic in resolve_mechanics(["reader"], MECHANICS)] == ["reader"]
    assert reader.toolset is not None and set(reader.toolset.tools) == {"request_reading"}
    assert reader.prompt.strip()
    assert not tool_call_is_sealed("request_reading", {"text": PITCH}, [reader])


@pytest.mark.parametrize("preset_id", ["co-writing", "roleplay"])
def test_every_bundled_preset_reads_its_work_cold(preset_id: str) -> None:
    assert "reader" in BUNDLED_PRESETS.get(preset_id).mechanics


def test_a_story_without_a_setup_record_reads_its_work_cold_like_a_new_co_writing_story() -> None:
    assert "reader" in StorySetup().mechanics


@pytest.mark.asyncio
async def test_a_story_without_the_reader_has_no_reading_tool(tmp_path) -> None:
    seen: list[list[str]] = []

    def respond(_: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append([tool.name for tool in info.function_tools])
        return ModelResponse(parts=[TextPart(content="Done.")])

    story = FileStory(tmp_path)
    await story.write_setup(setup=StorySetup(mechanics=()))

    await run_turn(story, FunctionModel(respond))

    assert "request_reading" not in seen[0]


@pytest.mark.asyncio
async def test_reader_includes_taste_profile_when_present_and_retries_cutoff(tmp_path) -> None:
    reader = Reader()
    story_dir = tmp_path / "story"
    story_dir.mkdir()
    story = await story_with(story_dir, preset="co-writing", mechanics=("reader",))
    story.taste_path = tmp_path / "taste.md"
    await story.write_taste(content="Prefers grim maritime trade details and plain prose.")

    await run_turn(story, _writer(reader), "Pitch me something.")

    [request] = reader.prompts[0]
    assert "enjoy or dislike" in request
    assert "grim maritime trade details" in request

    efforts: list[str | None] = []
    calls = 0

    def flaky_reader(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal calls
        if any(tool.name == "request_reading" for tool in info.function_tools):
            if not tool_returns(messages[-1:]):
                return ModelResponse(parts=[ToolCallPart(tool_name="request_reading", args={"text": PITCH}, tool_call_id="c1")])
            return ModelResponse(parts=[TextPart(content="Done.")])
        calls += 1
        efforts.append((info.model_settings or {}).get("openrouter_reasoning", {}).get("effort"))
        if calls == 1:
            return ModelResponse(parts=[ThinkingPart(content="Overthinking... " * 40)], finish_reason="length")
        return ModelResponse(parts=[TextPart(content=json.dumps(READING))])

    _, outcome, [result] = await run_turn(story, FunctionModel(flaky_reader), "Try again.")
    assert outcome is TurnOutcome.COMPLETED
    assert "hooked" in str(result.content)
    assert efforts == ["low", "minimal"]
