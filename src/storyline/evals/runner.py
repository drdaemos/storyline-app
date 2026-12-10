"""Playing a scenario against the writer agent and recording what each turn changed."""

import shutil
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent
from pydantic_ai.messages import BaseToolCallPart, ModelMessage, ModelRequest, ModelResponse, RetryPromptPart, ToolReturnPart
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings

from storyline.agent import WritingSession
from storyline.evals.scenarios import Scenario, SimulatorConfig
from storyline.presets import BUNDLED_PRESETS, DEFAULT_PRESET_ID, setup_for
from storyline.registry import MECHANICS
from storyline.workspace import Reaction, Story
from storyline.workspace.contracts import ReactionKind
from storyline.workspace.file_story import FileStory
from storyline.workspace.text_edit import paragraphs

SIMULATOR_MAX_OUTPUT_TOKENS = 500
SIMULATOR_REASONING_EFFORT = "low"
SIMULATOR_PROSE_CHARACTERS = 4000
SIMULATOR_RECENT_TURNS = 4
SIMULATOR_INSTRUCTIONS = """\
You are playing the human user in an interactive fiction writing or roleplay session.
Stay strictly in your assigned role and pursue your goal naturally as a real user or player would.
Respond directly as the user: no meta-commentary about being a simulator, no instructions about
evaluation criteria, and no formatting headers. Keep each message concise and natural (a few sentences at most)."""


class ToolCallRecord(BaseModel):
    """One tool call the agent made, including native tools such as web search."""

    model_config = ConfigDict(frozen=True)

    name: str
    arguments: str
    result: str | None = None


class TurnRecord(BaseModel):
    """One user message, the agent's reply, and the story files before and after the turn."""

    model_config = ConfigDict(frozen=True)

    prompt: str
    reply: str
    tool_calls: tuple[ToolCallRecord, ...]
    script_before: str
    script_after: str
    lore_before: dict[str, str]
    lore_after: dict[str, str]
    input_tokens: int
    output_tokens: int
    requests: int
    reaction: ReactionKind | None = None

    @property
    def new_prose(self) -> str:
        """Paragraphs of script.md that this turn added or rewrote."""
        before = {paragraph.text for paragraph in paragraphs(self.script_before)}
        return "\n\n".join(paragraph.text for paragraph in paragraphs(self.script_after) if paragraph.text not in before)

    @property
    def changed_lore(self) -> tuple[str, ...]:
        """Lore files this turn created, changed or deleted."""
        names = sorted(set(self.lore_before) | set(self.lore_after))
        return tuple(name for name in names if self.lore_before.get(name) != self.lore_after.get(name))


class ScenarioRun(BaseModel):
    """Everything one run of a scenario produced, saved for later checks and comparisons."""

    model_config = ConfigDict(frozen=True)

    case_name: str
    scenario: Scenario
    model_name: str
    prompt_version: str
    turns: tuple[TurnRecord, ...]
    preset: str = DEFAULT_PRESET_ID
    """The preset the story ran as, read from its setup after the seed was copied."""

    @property
    def script(self) -> str:
        return self.turns[-1].script_after

    @property
    def starting_script(self) -> str:
        return self.turns[0].script_before if self.turns else ""

    @property
    def written_prose(self) -> str:
        """Final paragraphs of script.md that were added or rewritten relative to the seed story (counted once)."""
        if not self.turns:
            return ""
        seed = {paragraph.text for paragraph in paragraphs(self.starting_script)}
        return "\n\n".join(paragraph.text for paragraph in paragraphs(self.script) if paragraph.text not in seed)

    @property
    def lore(self) -> dict[str, str]:
        return self.turns[-1].lore_after


class SimulatedUser:
    """Generates the next user or player message in an adaptive long-horizon scenario."""

    def __init__(self, model: Model | str) -> None:
        self._agent = Agent(
            model,
            instructions=SIMULATOR_INSTRUCTIONS,
            name="storyline_simulated_user",
            model_settings=OpenRouterModelSettings(
                max_tokens=SIMULATOR_MAX_OUTPUT_TOKENS,
                openrouter_reasoning={"effort": SIMULATOR_REASONING_EFFORT},
            ),
        )

    async def next_message(self, config: SimulatorConfig, *, turn_number: int, history: Sequence[TurnRecord]) -> str:
        """Produce the next user prompt given the simulator brief and what has happened so far."""
        latest = history[-1]
        recent = history[-SIMULATOR_RECENT_TURNS:]
        transcript = "\n\n".join(
            f"Turn {len(history) - len(recent) + index + 1}:\nUser: {turn.prompt}\nWriter reply: {turn.reply}"
            + (f"\nUser marked turn: {turn.reaction}" if turn.reaction else "")
            for index, turn in enumerate(recent)
        )
        prose = latest.new_prose.strip()
        if len(prose) > SIMULATOR_PROSE_CHARACTERS:
            prose = f"…\n{prose[-SIMULATOR_PROSE_CHARACTERS:]}"
        prompt = (
            f"Role: {config.role.strip()}\n"
            f"Goal: {config.goal.strip()}\n"
            f"This is turn {turn_number} of {config.turns}.\n\n"
            f"Recent exchange:\n{transcript}\n\n"
            f"Latest new prose added to the story:\n{prose or '(no new prose added on the last turn)'}\n\n"
            "Write your next message as the user."
        )
        result = await self._agent.run(prompt)
        return result.output.strip() or "Continue."


class ScenarioRunner:
    """Runs scenarios against one agent and model, each in its own story directory."""

    def __init__(self, agent: Agent[Story, str], *, model: Model | str, seeds_dir: Path, user_model: Model | str | None = None) -> None:
        self._agent = agent
        self._model = model
        self._seeds_dir = seeds_dir
        self._user_model = user_model

    async def run(self, scenario: Scenario, story_dir: Path) -> tuple[TurnRecord, ...]:
        """Play every turn in a fresh copy of the scenario's seed story and return what each turn did."""
        if scenario.seed is None:
            story_dir.mkdir(parents=True)
        else:
            shutil.copytree(self._seeds_dir / scenario.seed, story_dir)
        taste_path = story_dir.parent / f".{story_dir.name}-taste.md" if scenario.taste is not None else None
        story = FileStory(story_dir, taste_path=taste_path)
        if scenario.taste is not None:
            await story.write_taste(content=scenario.taste)
        if scenario.seed is None and scenario.preset is not None:
            await story.write_setup(setup=setup_for(BUNDLED_PRESETS.get(scenario.preset), MECHANICS))

        session = await WritingSession.open(story=story, agent=self._agent, model=self._model, registry=MECHANICS)
        if scenario.simulator is None:
            return tuple([await _play_turn(session, story, turn.prompt, turn.reaction) for turn in scenario.turns])

        simulator = SimulatedUser(self._user_model or self._model)
        turns: list[TurnRecord] = []
        for turn_number in range(1, scenario.simulator.turns + 1):
            prompt = scenario.simulator.opening_prompt if turn_number == 1 else await simulator.next_message(scenario.simulator, turn_number=turn_number, history=turns)
            turns.append(await _play_turn(session, story, prompt, scenario.simulator.reactions.get(turn_number)))
        return tuple(turns)


async def _play_turn(session: WritingSession, story: Story, prompt: str, reaction: ReactionKind | None) -> TurnRecord:
    """Run one turn against the session, wait for background maintenance, and optionally record a user reaction."""
    script_before, lore_before = await _story_files(story)
    writing = session.turn(prompt)
    await writing.run()
    if writing.error is not None:
        raise writing.error
    await session.wait_for_maintenance()
    script_after, lore_after = await _story_files(story)
    if reaction is not None:
        await story.record_reaction(reaction=Reaction(reaction=reaction, at_paragraph=len(paragraphs(script_after)), at=datetime.now(UTC)))
    usage = writing.usage
    side_calls = tuple(ToolCallRecord(name=call.name, arguments=call.arguments, result=call.result) for call in writing.side_tool_calls)
    return TurnRecord(
        prompt=prompt,
        reply=writing.reply,
        tool_calls=(*side_calls, *_tool_calls(writing.new_messages)),
        script_before=script_before,
        script_after=script_after,
        lore_before=lore_before,
        lore_after=lore_after,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        requests=usage.requests,
        reaction=reaction,
    )


async def story_preset(story_dir: Path) -> str:
    """The id of the preset the story in this directory runs as; co-writing when it records none."""
    return (await FileStory(story_dir).read_setup()).preset


async def _story_files(story: Story) -> tuple[str, dict[str, str]]:
    lore = {lore_file.filename: await story.read_lore(filename=lore_file.filename) for lore_file in await story.list_lore()}
    return await story.read_script(), lore


def _tool_calls(messages: list[ModelMessage]) -> tuple[ToolCallRecord, ...]:
    records: list[ToolCallRecord] = []
    for index, message in enumerate(messages):
        if not isinstance(message, ModelResponse):
            continue
        next_message = messages[index + 1] if index + 1 < len(messages) else None
        results: dict[str, str] = {}
        if isinstance(next_message, ModelRequest):
            for part in next_message.parts:
                if isinstance(part, ToolReturnPart):
                    results[part.tool_call_id] = str(part.content)
                elif isinstance(part, RetryPromptPart) and part.tool_name is not None:
                    results[part.tool_call_id] = part.model_response()
        for part in message.parts:
            if isinstance(part, BaseToolCallPart):
                records.append(ToolCallRecord(name=part.tool_name, arguments=part.args_as_json_str(), result=results.get(part.tool_call_id)))
    return tuple(records)
