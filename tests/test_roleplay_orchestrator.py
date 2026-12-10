"""Tests for the reworked multi-lane roleplay core: router, information firewall, lanes, oracle, cache projection, and async maintenance."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic_ai import ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.messages import ModelMessage, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from storyline.agent import TurnOutcome, WritingSession, create_writer_agent, project_play_history
from storyline.agent.roleplay import (
    DIRECTOR_FILENAME,
    PULSE_FILENAME,
    InflectionDecision,
    NpcReaction,
    PendingRoll,
    RoleplayOrchestrator,
    RoleplayRouter,
    RouteDecision,
    SettledInflection,
    extract_play_bounds,
    extract_play_continuity,
    play_instructions,
    play_turn_prompt,
)
from storyline.agent.roleplay.context import inflection_prompt, stage_prompt
from storyline.mechanics import OracleMechanic, resolve_mechanics
from storyline.presets import BUNDLED_PRESETS, setup_for
from storyline.registry import MECHANICS
from storyline.room import ClocksChanged, RoomEvent, StoryFilesChanged, StoryRoom
from storyline.workspace import Reaction, StorySetup, set_clock
from storyline.workspace.file_story import FileStory

LORE_HEADER = "---\nsummary: {summary}\nkeywords: {keywords}\n---\n{body}\n"


async def _roleplay_story(tmp_path: Path, *, with_script: bool = True, taste: str | None = None) -> FileStory:
    taste_path = tmp_path / ".taste.md" if taste is not None else None
    story_dir = tmp_path / "story"
    story_dir.mkdir(parents=True, exist_ok=True)
    story = FileStory(story_dir, taste_path=taste_path)
    await story.write_setup(setup=setup_for(BUNDLED_PRESETS.get("roleplay"), MECHANICS))
    if taste is not None:
        await story.write_taste(content=taste)
    await story.write_lore(
        filename="collaboration.md",
        content=LORE_HEADER.format(
            summary="Agreement.",
            keywords="collaboration",
            body=(
                "# Collaboration\n\n"
                "- **Persona autonomy:** only what I say.\n"
                "- **Content limits:** no harm to kids.\n"
                "## Pacing & craft notes\n"
                "- Lead with action and make scenes cleverly horny.\n"
            ),
        ),
    )
    await story.write_lore(
        filename="plan.md",
        content=LORE_HEADER.format(
            summary="Plan.",
            keywords="plan",
            body=(
                "# Plan\n\n"
                "## Direction\n"
                "Open-ended, heat-heavy nightlife where NPCs escalate boldly.\n\n"
                "## Continuity\n"
                "- Tuesday night at Krome warehouse bay.\n\n"
                "## Commitments\n"
                "- Promised Jules to help load out the PA.\n"
            ),
        ),
    )
    await story.write_lore(
        filename="persona.md",
        content=LORE_HEADER.format(
            summary="Adam, mechanic and bassist.",
            keywords="adam, persona",
            body="# Persona\nAdam, 26, mechanic by day, bassist at night.",
        ),
    )
    await story.write_lore(
        filename="style.md",
        content=LORE_HEADER.format(summary="Style.", keywords="style", body="Second person, tight past, concrete sensory detail."),
    )
    await story.write_lore(
        filename=DIRECTOR_FILENAME,
        content=LORE_HEADER.format(
            summary="Showrunner brief.",
            keywords="director",
            body="Player coasts on detached coolness; put him across from warm, blunt people who find that smug.",
        ),
    )
    await story.write_lore(
        filename="sealed/camila.md",
        content=LORE_HEADER.format(
            summary="Camila — opinionated keys player.",
            keywords="camila, keys, rhodes",
            body=(
                "## Own Gravity\nRuns a print shop; fiercely protects the Tuesday jam from drama.\n\n"
                "## Grain & Friction\nWarm and fast-talking; irritated by cool-guy detachment and low-effort lines.\n\n"
                "## Live Read\nBarely knows Adam yet; thinks he plays it a bit too safe."
            ),
        ),
    )
    await story.write_lore(
        filename="sealed/val.md",
        content=LORE_HEADER.format(
            summary="Val — hospitality coordinator.",
            keywords="val, vice-dale",
            body=(
                "## Own Gravity\nJuggles event crews in Vice-Dale.\n\n"
                "## Grain & Friction\nDry, guarded, slow to trust.\n\n"
                "## Live Read\nNot texting Adam first after Saturday."
            ),
        ),
    )
    if with_script:
        await story.append_script(text="Tuesday night in the concrete warehouse bay off Krome. Camila adjusts her Rhodes amp while Jules tunes.")
    return story


# Information firewall and extractors


def test_extractors_strip_craft_essays_and_genre_wishlists_while_preserving_bounds_and_continuity() -> None:
    bounds = extract_play_bounds(
        "# Collaboration\n- **Persona autonomy:** only what I say.\n- **Content limits:** no gore.\n## Craft\n- Lead with action and cleverly horny beats.\n"
    )
    assert "only what I say" in bounds
    assert "no gore" in bounds
    assert "cleverly horny" not in bounds
    assert "Lead with action" not in bounds

    continuity = extract_play_continuity(
        "## Direction\nHeat-heavy romance.\n\n## Continuity\nTuesday at the dock.\n\n## Commitments\nOwes Jules fifty bucks.\n"
    )
    assert "Heat-heavy" not in continuity
    assert "Tuesday at the dock." in continuity
    assert "Owes Jules fifty bucks." in continuity


@pytest.mark.asyncio
async def test_play_and_inflection_snapshots_enforce_information_firewall_and_auto_inject_active_cast(tmp_path: Path) -> None:
    story = await _roleplay_story(tmp_path, taste="SECRET_TASTE_TOKEN: prefers cleverly horny mutual push-and-pull.")
    mechanics = resolve_mechanics(BUNDLED_PRESETS.get("roleplay").mechanics, MECHANICS)
    settled = SettledInflection(
        decision=InflectionDecision(
            reactions=[
                NpcReaction(
                    character="Camila",
                    proportionality="ordinary",
                    internal_read="Reads the remark as low-effort coasting.",
                    status_move="Deflects coolly and holds ground.",
                    concrete_move="Shrugs, packs her cables, and heads out.",
                )
            ],
            bystander_presence="Jules stays by the amp asking about the turnaround.",
        ),
        roll_question="Does Camila stick around for tacos?",
        roll_odds="unlikely",
        roll_result="No (rolled 78 against unlikely).",
    )

    [snapshot, user_msg] = await play_turn_prompt(
        story,
        "Unless there's a better offer?",
        mechanics,
        active_cast_filenames=["sealed/camila.md"],
        settled_inflection=settled,
        pulse_text="Keep dialogue casual; do not glaze mundane competence.",
    )
    snap_text = str(snapshot)

    assert user_msg == "Unless there's a better offer?"
    # Firewall: taste, director brief, genre direction wishlist, and collaboration craft notes are strictly absent.
    assert "SECRET_TASTE_TOKEN" not in snap_text
    assert "Showrunner brief" not in snap_text
    assert "Player coasts on detached coolness" not in snap_text
    assert "heat-heavy nightlife" not in snap_text
    assert "cleverly horny" not in snap_text
    # Active cast sheet IS auto-injected in full, while absent cast is not dumped in full.
    assert "Warm and fast-talking; irritated by cool-guy detachment" in snap_text
    assert "Juggles event crews" not in snap_text
    # Bounds, continuity, actor commitments, and single-use pulse are present.
    assert "only what I say" in snap_text
    assert "Promised Jules to help load out the PA." in snap_text
    assert "<actor-commitments>" in snap_text and "rolled 78 against unlikely" in snap_text
    assert "<director-pulse>" in snap_text and "do not glaze mundane competence" in snap_text

    # Inflection snapshot is equally Taste-Blind and Director-Blind.
    inf_text = await inflection_prompt(story, "Unless there's a better offer?", mechanics, active_cast_filenames=["sealed/camila.md"], inflection_focus="Premature invite")
    assert "SECRET_TASTE_TOKEN" not in inf_text
    assert "Player coasts on detached coolness" not in inf_text
    assert "Warm and fast-talking; irritated by cool-guy detachment" in inf_text
    assert "Premature invite" in inf_text

    # Stage snapshot DOES see both Cast Contrast Digest (all cast) and director brief.
    stg_text = await stage_prompt(story, "Jump cut to Friday at the bar.", mechanics)
    assert "Cast Contrast Digest" in stg_text
    assert "sealed/camila.md" in stg_text and "sealed/val.md" in stg_text
    assert "Player coasts on detached coolness" in stg_text


# Router fast-paths, classification, and fallback


@pytest.mark.asyncio
async def test_router_deterministic_fast_paths_require_zero_model_calls(tmp_path: Path) -> None:
    mechanics = resolve_mechanics(BUNDLED_PRESETS.get("roleplay").mechanics, MECHANICS)
    calls = 0

    def fail_if_called(_: list[ModelMessage], __: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        raise AssertionError("Router should have taken deterministic fast-path")

    router = RoleplayRouter()

    # 1. Empty script -> table
    empty_story = await _roleplay_story(tmp_path / "empty", with_script=False)
    decision = await router.route(empty_story, "Let's start in Miami.", history=[], mechanics=mechanics, model=FunctionModel(fail_if_called))
    assert decision.lane == "table" and calls == 0

    # 2. Pure OOC -> table; mixed IC+OOC -> mixed_table_then_play
    live_story = await _roleplay_story(tmp_path / "live", with_script=True)
    assert (await router.route(live_story, "OOC: can we dial down the drama?", history=[], mechanics=mechanics, model=FunctionModel(fail_if_called))).lane == "table"
    assert (await router.route(live_story, "(Quick question about Jules?)", history=[], mechanics=mechanics, model=FunctionModel(fail_if_called))).lane == "table"
    assert (await router.route(live_story, "I nod to Camila. OOC: keep replies short.", history=[], mechanics=mechanics, model=FunctionModel(fail_if_called))).lane == "mixed_table_then_play"
    assert calls == 0

    # 3. Unhandled flat reaction (newer than last response) -> table; handled reaction (older) -> invokes classifier
    now = datetime.now(UTC)
    await live_story.record_reaction(reaction=Reaction(reaction="flat", at_paragraph=1, at=now))
    older_history: list[ModelMessage] = [ModelResponse(parts=[TextPart(content="Ok.")], timestamp=now - timedelta(seconds=10))]
    assert (await router.route(live_story, "Continue.", history=older_history, mechanics=mechanics, model=FunctionModel(fail_if_called))).lane == "table"
    assert calls == 0

    newer_history: list[ModelMessage] = [ModelResponse(parts=[TextPart(content="Adjusted.")], timestamp=now + timedelta(seconds=10))]

    def classify(_: list[ModelMessage], __: AgentInfo) -> ModelResponse:
        nonlocal calls
        calls += 1
        return ModelResponse(
            parts=[TextPart(content=json.dumps({"lane": "play_inflection", "active_cast": ["sealed/camila.md", DIRECTOR_FILENAME], "inflection_focus": "Testing her patience", "reason": "push"}))]
        )

    classified = await router.route(live_story, "I ask Camila back to my place.", history=newer_history, mechanics=mechanics, model=FunctionModel(classify))
    assert calls == 1
    assert classified.lane == "play_inflection"
    assert classified.active_cast == ["sealed/camila.md"]  # non-cast sealed/director.md filtered out!


@pytest.mark.asyncio
async def test_router_falls_back_safely_to_play_with_keyword_matched_cast_on_error(tmp_path: Path) -> None:
    story = await _roleplay_story(tmp_path)
    mechanics = resolve_mechanics(BUNDLED_PRESETS.get("roleplay").mechanics, MECHANICS)

    def broken(_: list[ModelMessage], __: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content="not valid json at all")])

    decision = await RoleplayRouter().route(story, "I glance at Camila.", history=[], mechanics=mechanics, model=FunctionModel(broken))
    assert decision.lane == "play"
    assert "sealed/camila.md" in decision.active_cast


# Cache-safe history projection


def test_project_play_history_drops_pure_table_turns_and_preserves_play_turns() -> None:
    history: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content=["<table-snapshot>\nmeta\n</table-snapshot>", "OOC: let's set tone"])]),
        ModelResponse(parts=[TextPart(content="Sure, keeping it grounded.")]),
        ModelRequest(parts=[UserPromptPart(content=["<story-snapshot>\nscene 1\n</story-snapshot>", "I sit by the amp."])]),
        ModelResponse(parts=[TextPart(content="Updated.")]),
        ModelRequest(parts=[UserPromptPart(content=["<table-snapshot>\nmeta 2\n</table-snapshot>", "(flat check)"])]),
        ModelResponse(parts=[TextPart(content="Adjusting course.")]),
        ModelRequest(parts=[UserPromptPart(content=["<story-snapshot>\nscene 2\n</story-snapshot>", "I nod to Jules."])]),
        ModelResponse(parts=[TextPart(content="Updated.")]),
    ]

    projected = project_play_history(history)
    prompts = [str(part.content) for message in projected if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, UserPromptPart)]
    assert len(projected) == 4
    assert any("I sit by the amp." in text for text in prompts)
    assert any("I nod to Jules." in text for text in prompts)
    assert all("let's set tone" not in text and "flat check" not in text for text in prompts)


# End-to-end orchestrator flows


def _roleplay_scripted_model(
    *,
    route: RouteDecision,
    inflection: InflectionDecision | None = None,
    stage_cast_write: tuple[str, str] | None = None,
    maintenance_pulse: str | None = None,
    maintenance_clock_tick: str | None = None,
    observed_play_instructions: list[str] | None = None,
    observed_play_tools: list[set[str]] | None = None,
    observed_play_snapshots: list[str] | None = None,
    table_enter_scene: tuple[bool, str] | None = None,
) -> FunctionModel:
    """Multi-lane scripted FunctionModel dispatching cleanly by each lane's distinct system prompt."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        instructions = str(info.instructions)
        tool_names = {tool.name for tool in info.function_tools}
        returned = [part for message in messages if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, ToolReturnPart)]

        if "You route incoming messages in an interactive roleplay session" in instructions:
            return ModelResponse(parts=[TextPart(content=route.model_dump_json())])

        if "You are the Taste-Blind Actor Mind" in instructions:
            assert inflection is not None
            return ModelResponse(parts=[TextPart(content=inflection.model_dump_json())])

        if "You are the dramaturg and table partner" in instructions:
            assert "append_to_script" not in tool_names  # Hard firewall: TABLE never writes prose directly.
            if table_enter_scene is not None and not returned:
                stage_needed, ic_prompt = table_enter_scene
                return ModelResponse(parts=[ToolCallPart(tool_name="enter_scene", args={"stage_needed": stage_needed, "ic_prompt": ic_prompt}, tool_call_id="t-enter")])
            return ModelResponse(parts=[TextPart(content="Table reply.")])

        if "You are the Showrunner preparing a scene transition" in instructions:
            assert "append_to_script" not in tool_names  # STAGE never writes prose.
            if stage_cast_write is not None and not returned:
                filename, content = stage_cast_write
                return ModelResponse(parts=[ToolCallPart(tool_name="write_lore", args={"filename": filename, "content": content}, tool_call_id="s-cast")])
            return ModelResponse(parts=[TextPart(content="Staged.")])

        if "You are the Silent Editor running out of band" in instructions:
            assert "append_to_script" not in tool_names
            if maintenance_pulse is not None and not any(part.tool_name == "write_lore" for part in returned):
                content = LORE_HEADER.format(summary="Drift nudge.", keywords="pulse", body=maintenance_pulse)
                return ModelResponse(parts=[ToolCallPart(tool_name="write_lore", args={"filename": PULSE_FILENAME, "content": content}, tool_call_id="m-pulse")])
            if maintenance_clock_tick is not None and not any(part.tool_name == "tick_clock" for part in returned):
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="tick_clock", args={"clock_id": maintenance_clock_tick, "reason": "Scene tension moved."}, tool_call_id="m-clock")]
                )
            return ModelResponse(parts=[TextPart(content="Maintained.")])

        # PLAY lane
        if observed_play_instructions is not None:
            observed_play_instructions.append(instructions)
        if observed_play_tools is not None:
            observed_play_tools.append(tool_names)
        if observed_play_snapshots is not None:
            latest_user = next(
                (str(part.content[0]) for message in reversed(messages) if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, UserPromptPart) and isinstance(part.content, list)),
                "",
            )
            observed_play_snapshots.append(latest_user)
        if not any(part.tool_name == "append_to_script" for part in returned):
            return ModelResponse(parts=[ToolCallPart(tool_name="append_to_script", args={"text": "\n\nCamila barely looked up from coiling her cable."}, tool_call_id="p-write")])
        return ModelResponse(parts=[TextPart(content="Updated.")])

    async def stream_respond(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        response = respond(messages, info)
        for index, part in enumerate(response.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {index: DeltaToolCall(name=part.tool_name, json_args=part.args_as_json_str(), tool_call_id=part.tool_call_id)}

    return FunctionModel(respond, stream_function=stream_respond)


@pytest.mark.asyncio
async def test_inflection_rolls_code_oracle_pins_play_prompt_and_runs_pulse_lifecycle(tmp_path: Path) -> None:
    story = await _roleplay_story(tmp_path, taste="SECRET_TASTE_NEVER_LEAK")
    oracle = OracleMechanic(roll_die=lambda: 88)  # Against "unlikely" (25%) -> Strong no!
    play_prompts_seen: list[str] = []
    play_tools_seen: list[set[str]] = []
    play_snapshots_seen: list[str] = []

    model = _roleplay_scripted_model(
        route=RouteDecision(lane="play_inflection", active_cast=["sealed/camila.md"], inflection_focus="Uninvited late-night push"),
        inflection=InflectionDecision(
            reactions=[
                NpcReaction(
                    character="Camila",
                    proportionality="ordinary",
                    internal_read="Finds the smooth line rehearsed.",
                    status_move="Cools off and ends the night.",
                    concrete_move="Thanks him flatly for carrying the amp and locks her hatch.",
                )
            ],
            bystander_presence="Jules waves from his van and lingers to ask about next Tuesday.",
            roll=PendingRoll(question="Does Camila still bother grabbing tacos?", odds="unlikely"),
        ),
        maintenance_pulse="Camila was slightly too polite; let her annoyance show more bluntly next beat.",
        observed_play_instructions=play_prompts_seen,
        observed_play_tools=play_tools_seen,
        observed_play_snapshots=play_snapshots_seen,
    )

    session = await WritingSession.open(
        story=story,
        agent=create_writer_agent(),
        model=model,
        registry={**MECHANICS, "oracle": oracle},
    )

    # Turn 1: INFLECTION -> code-rolled oracle -> PLAY -> async MAINTENANCE writes sealed/pulse.md
    turn1 = session.turn("Unless there's a better offer?")
    await turn1.run()
    assert turn1.outcome is TurnOutcome.COMPLETED
    await session.wait_for_maintenance()

    # Code-enforced oracle persisted roll to rolls.json and exposed side_tool_calls for evals.
    rolls = await story.read_rolls()
    assert len(rolls) == 1 and rolls[0].answer == "no" and rolls[0].strong is True
    assert len(turn1.side_tool_calls) == 1 and turn1.side_tool_calls[0].name == "roll"

    # PLAY saw pinned prompt, lean toolset (no edit_lore / write_taste / request_review), and committed inflection + roll.
    assert play_instructions() in play_prompts_seen[0]
    assert "append_to_script" in play_tools_seen[0] and "roll" in play_tools_seen[0]
    assert not ({"write_lore", "edit_lore", "write_taste", "set_agenda", "request_review"} & play_tools_seen[0])
    assert "<actor-commitments>" in play_snapshots_seen[0] and "Strong no (rolled 88 against unlikely)" in play_snapshots_seen[0]
    assert "SECRET_TASTE_NEVER_LEAK" not in play_snapshots_seen[0]

    # Async maintenance wrote sealed/pulse.md.
    assert PULSE_FILENAME in {item.filename for item in await story.list_lore()}

    # Turn 2: Next PLAY turn consumes sealed/pulse.md once and deletes it; system instructions remain identical (cache-safe!).
    model2 = _roleplay_scripted_model(
        route=RouteDecision(lane="play", active_cast=["sealed/camila.md"]),
        maintenance_pulse=None,
        observed_play_instructions=play_prompts_seen,
        observed_play_snapshots=play_snapshots_seen,
    )
    session2 = await WritingSession.open(story=story, agent=create_writer_agent(), model=model2, registry=MECHANICS)
    turn2 = session2.turn("Alright, see you next week.")
    await turn2.run()
    await session2.wait_for_maintenance()

    assert "<director-pulse>" in play_snapshots_seen[-1]
    assert "let her annoyance show more bluntly" in play_snapshots_seen[-1]
    assert PULSE_FILENAME not in {item.filename for item in await story.list_lore()}
    assert play_prompts_seen[0] == play_prompts_seen[-1]


@pytest.mark.asyncio
async def test_kickoff_table_handoff_runs_stage_and_preloads_newly_minted_cast_into_play(tmp_path: Path) -> None:
    story = await _roleplay_story(tmp_path, with_script=False)
    snapshots_seen: list[str] = []
    new_sheet = LORE_HEADER.format(
        summary="Toby — loud drummer.",
        keywords="toby, drums",
        body="## Own Gravity\nEarly lumberyard shift; hates late starts.\n\n## Grain & Friction\nLoud, chatty, interrupts cool silences.",
    )
    model = _roleplay_scripted_model(
        route=RouteDecision(lane="table"),
        table_enter_scene=(True, "Drop me into Tuesday night at the warehouse."),
        stage_cast_write=("sealed/toby.md", new_sheet),
        observed_play_snapshots=snapshots_seen,
    )
    session = await WritingSession.open(
        story=story,
        agent=create_writer_agent(),
        model=model,
        registry=MECHANICS,
        roleplay=RoleplayOrchestrator(enable_async_maintenance=False),
    )

    turn = session.turn("Drop me into Tuesday night at the warehouse.")
    await turn.run()

    assert turn.outcome is TurnOutcome.COMPLETED
    assert "Camila barely looked up" in await story.read_script()
    assert snapshots_seen and "Loud, chatty, interrupts cool silences." in snapshots_seen[0]


@pytest.mark.asyncio
async def test_room_receives_background_change_events_from_async_maintenance(tmp_path: Path) -> None:
    story = await _roleplay_story(tmp_path)

    await story.change_clocks(change=lambda clocks: set_clock(clocks, name="Jam tension", segments=4, visible=True, when_full="Jules calls it.", at_paragraph=1))
    [clock] = await story.read_clocks()

    model = _roleplay_scripted_model(
        route=RouteDecision(lane="play", active_cast=["sealed/camila.md"]),
        maintenance_pulse="Watch for bystander evaporation.",
        maintenance_clock_tick=clock.id,
    )
    room = await StoryRoom.open(story=story, agent=create_writer_agent(), model=model)
    events: list[RoomEvent] = []

    async def record(event: RoomEvent) -> None:
        events.append(event)

    room.add_listener(record)
    await room.send_prompt("I tune up quietly.")
    await room.wait_until_idle()
    await room._session.wait_for_maintenance()

    assert any(isinstance(event, ClocksChanged) and event.clocks and event.clocks[0].filled == 1 for event in events)
    assert any(isinstance(event, StoryFilesChanged) and event.lore for event in events)


@pytest.mark.asyncio
async def test_clear_and_undo_cancel_pending_background_maintenance(tmp_path: Path) -> None:
    story = await _roleplay_story(tmp_path)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    class SlowMaintenance:
        async def run(self, *_args: object, **_kwargs: object) -> object:
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    orchestrator = RoleplayOrchestrator(maintenance_agent=SlowMaintenance())  # type: ignore[arg-type]
    model = _roleplay_scripted_model(route=RouteDecision(lane="play", active_cast=["sealed/camila.md"]))
    session = await WritingSession.open(story=story, agent=create_writer_agent(), model=model, registry=MECHANICS, roleplay=orchestrator)

    await session.turn("I plug in.").run()
    await asyncio.wait_for(started.wait(), timeout=2.0)
    await session.clear()
    await asyncio.wait_for(cancelled.wait(), timeout=2.0)
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_co_writing_stories_stay_on_single_agent_path_with_taste_visible(tmp_path: Path) -> None:
    taste_path = tmp_path / ".taste.md"
    story_dir = tmp_path / "cowrite"
    story_dir.mkdir()
    story = FileStory(story_dir, taste_path=taste_path)
    await story.write_setup(setup=StorySetup(preset="co-writing", mechanics=()))
    await story.write_taste(content="COWRITE_TASTE_VISIBLE")
    seen_snapshots: list[str] = []

    def respond(messages: list[ModelMessage], _: AgentInfo) -> ModelResponse:
        seen_snapshots.append(str(messages[-1].parts[0].content))
        return ModelResponse(parts=[TextPart(content="Done.")])

    session = await WritingSession.open(story=story, agent=create_writer_agent(), model=FunctionModel(respond), registry=MECHANICS)
    turn = session.turn("Sketch a short opening.")
    await turn.run()

    assert turn.outcome is TurnOutcome.COMPLETED
    assert seen_snapshots and "COWRITE_TASTE_VISIBLE" in seen_snapshots[0]


@pytest.mark.asyncio
async def test_play_output_validator_retries_when_prose_is_dumped_into_chat_instead_of_script(tmp_path: Path) -> None:
    story = await _roleplay_story(tmp_path)
    play_calls = 0

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal play_calls
        instructions = str(info.instructions)
        if "You route incoming messages in an interactive roleplay session" in instructions:
            return ModelResponse(parts=[TextPart(content=RouteDecision(lane="play", active_cast=["sealed/camila.md"]).model_dump_json())])
        returned = [part for message in messages if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, ToolReturnPart)]
        play_calls += 1
        if play_calls == 1:
            # First attempt forgets append_to_script and dumps prose directly into chat.
            return ModelResponse(parts=[TextPart(content="The rain hammered on the tin roof while Camila kept coiling her cables without looking up at you across the concrete bay. " * 2)])
        if not returned:
            return ModelResponse(parts=[ToolCallPart(tool_name="append_to_script", args={"text": "\n\nCamila kept coiling her cables without looking up."}, tool_call_id="p-fix")])
        return ModelResponse(parts=[TextPart(content="Updated.")])

    session = await WritingSession.open(
        story=story,
        agent=create_writer_agent(),
        model=FunctionModel(respond),
        registry=MECHANICS,
        roleplay=RoleplayOrchestrator(enable_async_maintenance=False),
    )

    turn = session.turn("I nod toward the amp.")
    await turn.run()

    assert turn.outcome is TurnOutcome.COMPLETED
    assert turn.reply == "Updated."
    assert "Camila kept coiling her cables" in await story.read_script()
    assert play_calls >= 2


@pytest.mark.asyncio
async def test_transition_loads_newly_minted_cast_without_pulling_offscreen_or_stale_cast(tmp_path: Path) -> None:
    story = await _roleplay_story(tmp_path)
    snapshots_seen: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        instructions = str(info.instructions)
        returned = [part for message in messages if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, ToolReturnPart)]
        if "You route incoming messages in an interactive roleplay session" in instructions:
            return ModelResponse(parts=[TextPart(content=RouteDecision(lane="transition", active_cast=["sealed/camila.md"]).model_dump_json())])
        if "You are the Showrunner preparing a scene transition" in instructions:
            if len(returned) == 0:
                # Offscreen update to Val (should NOT pull Val into the new room!)
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            tool_name="edit_lore",
                            args={"filename": "sealed/val.md", "find": "Not texting Adam first after Saturday.", "replace": "Moved on with her week."},
                            tool_call_id="s-val",
                        )
                    ]
                )
            if len(returned) == 1:
                # Mint brand-new character for the new room
                sheet = LORE_HEADER.format(
                    summary="Toby — loud drummer.",
                    keywords="toby, drums",
                    body="## Own Gravity\nEarly lumberyard shift.\n\n## Grain & Friction\nLoud and blunt.",
                )
                return ModelResponse(parts=[ToolCallPart(tool_name="write_lore", args={"filename": "sealed/toby.md", "content": sheet}, tool_call_id="s-toby")])
            return ModelResponse(parts=[TextPart(content="Staged.")])
        latest_user = next(
            (str(part.content[0]) for message in reversed(messages) if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, UserPromptPart) and isinstance(part.content, list)),
            "",
        )
        snapshots_seen.append(latest_user)
        if not returned:
            return ModelResponse(parts=[ToolCallPart(tool_name="append_to_script", args={"text": "\n\nToby tapped the snare."}, tool_call_id="p-1")])
        return ModelResponse(parts=[TextPart(content="Updated.")])

    session = await WritingSession.open(
        story=story,
        agent=create_writer_agent(),
        model=FunctionModel(respond),
        registry=MECHANICS,
        roleplay=RoleplayOrchestrator(enable_async_maintenance=False),
    )

    turn = session.turn("Jump cut to Thursday night at the rehearsal loft.")
    await turn.run()

    assert turn.outcome is TurnOutcome.COMPLETED
    active_section = snapshots_seen[0].split("Active cast sheets")[1].split("persona.md:")[0]
    assert "### sealed/toby.md" in active_section
    assert "### sealed/val.md" not in active_section
    assert "### sealed/camila.md" not in active_section
