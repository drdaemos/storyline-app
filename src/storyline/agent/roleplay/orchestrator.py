"""Roleplay orchestrator: coordinates Router, TABLE, STAGE, INFLECTION, cached PLAY, and ASYNC MAINTENANCE."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserContent, UserPromptPart
from pydantic_ai.models import Model
from pydantic_ai.toolsets import AbstractToolset
from pydantic_ai.usage import RunUsage

from storyline.agent.roleplay.context import PULSE_FILENAME, match_active_cast, play_turn_prompt
from storyline.agent.roleplay.contracts import MaintenanceOutcome, RouteDecision, SettledInflection, SideToolRecord
from storyline.agent.roleplay.inflection_agent import InflectionAgent
from storyline.agent.roleplay.maintenance import MaintenanceAgent
from storyline.agent.roleplay.prose_judge import DEFAULT_MAX_PROSE_REVISIONS, ProseGate, ProseJudgeAgent
from storyline.agent.roleplay.router import RoleplayRouter
from storyline.agent.roleplay.stage_agent import StageAgent, StageOutcome
from storyline.agent.roleplay.table_agent import TableAlignAgent
from storyline.agent.story_context import is_table_snapshot_item, visible_prompt_text
from storyline.agent.writer_tools import PLAY_TOOLSET
from storyline.mechanics import Mechanic
from storyline.workspace import LoreEditError, Story
from storyline.workspace.lore_format import lore_body

logger = logging.getLogger(__name__)

ROLEPLAY_PROMPTS_DIR = Path(__file__).with_name("prompts")
PLAY_PROMPT_PATH = ROLEPLAY_PROMPTS_DIR / "play.md"
MAINTENANCE_JOIN_TIMEOUT_SECONDS = 0.8
RECENT_TABLE_TURNS = 4
PROSE_IN_CHAT_CHAR_THRESHOLD = 120
_PLAY_MECHANIC_IDS = frozenset({"clocks", "oracle"})

type BackgroundChangeCallback = Callable[[bool, bool], Awaitable[None]]
"""Notifies listeners (e.g. StoryRoom) when async maintenance changed (lore_changed, clocks_changed)."""


@cache
def play_instructions() -> str:
    """Return the permanently pinned system prompt for the cached PLAY lane."""
    return PLAY_PROMPT_PATH.read_text(encoding="utf-8").strip()


@dataclass
class PlayPreparation:
    """Everything prepared before the cached PLAY agent streams its turn."""

    play_prompt: list[UserContent]
    active_cast: tuple[str, ...]
    route: RouteDecision
    consumed_pulse: bool = False
    side_tools: list[SideToolRecord] = field(default_factory=list)
    background_files_changed: tuple[bool, bool] = (False, False)


def play_toolsets(mechanics: Sequence[Mechanic]) -> list[AbstractToolset[Story]]:
    """Return the lean toolsets exposed to PLAY: prose/read workspace tools plus clocks and oracle only."""
    mechanic_sets = [mechanic.toolset for mechanic in mechanics if mechanic.id in _PLAY_MECHANIC_IDS and mechanic.toolset is not None]
    return [PLAY_TOOLSET, *mechanic_sets]


def recent_table_exchanges(history: Sequence[ModelMessage], *, limit: int = RECENT_TABLE_TURNS) -> list[str]:
    """Extract the latest few table-lane user/assistant exchanges so TABLE has short-term continuity."""
    exchanges: list[str] = []
    index = 0
    while index < len(history):
        message = history[index]
        if isinstance(message, ModelRequest) and _is_table_request(message):
            user_text = next(
                (text for part in message.parts if isinstance(part, UserPromptPart) and (text := visible_prompt_text(part.content))),
                "",
            )
            reply_texts: list[str] = []
            cursor = index + 1
            while cursor < len(history) and not _starts_any_turn(history[cursor]):
                candidate = history[cursor]
                if isinstance(candidate, ModelResponse):
                    reply_texts.extend(part.content.strip() for part in candidate.parts if isinstance(part, TextPart) and part.content.strip())
                cursor += 1
            if user_text or reply_texts:
                exchanges.append(f"User: {user_text}\nTable: {' '.join(reply_texts)}".strip())
            index = cursor
        else:
            index += 1
    return exchanges[-limit:]


def _is_table_request(message: ModelRequest) -> bool:
    return any(
        isinstance(part, UserPromptPart) and not isinstance(part.content, str) and bool(part.content) and is_table_snapshot_item(part.content[0])
        for part in message.parts
    )


def _starts_any_turn(message: ModelMessage) -> bool:
    return isinstance(message, ModelRequest) and any(
        isinstance(part, UserPromptPart) and not isinstance(part.content, str) and bool(part.content) for part in message.parts
    )


class RoleplayOrchestrator:
    """Coordinates proactive routing, isolated lanes, and managed async post-turn maintenance for one roleplay session."""

    def __init__(
        self,
        *,
        router: RoleplayRouter | None = None,
        table_agent: TableAlignAgent | None = None,
        stage_agent: StageAgent | None = None,
        inflection_agent: InflectionAgent | None = None,
        prose_judge: ProseJudgeAgent | None = None,
        maintenance_agent: MaintenanceAgent | None = None,
        on_background_change: BackgroundChangeCallback | None = None,
        enable_prose_judge: bool = True,
        max_prose_revisions: int = DEFAULT_MAX_PROSE_REVISIONS,
        enable_async_maintenance: bool = True,
    ) -> None:
        self.router = router or RoleplayRouter()
        self.table_agent = table_agent or TableAlignAgent()
        self.stage_agent = stage_agent or StageAgent()
        self.inflection_agent = inflection_agent or InflectionAgent()
        self.prose_judge = prose_judge or ProseJudgeAgent()
        self.maintenance_agent = maintenance_agent or MaintenanceAgent()
        self._on_background_change = on_background_change
        self._enable_prose_judge = enable_prose_judge
        self._max_prose_revisions = max(0, max_prose_revisions)
        self._enable_async_maintenance = enable_async_maintenance
        self._maintenance_task: asyncio.Task[MaintenanceOutcome] | None = None

    def create_prose_gate(
        self,
        *,
        user_prompt: str,
        active_cast_filenames: Sequence[str],
        model: Model | str,
        usage: RunUsage | None = None,
    ) -> ProseGate | None:
        """Build a per-turn pre-commit prose judge gate for PLAY, or None when disabled."""
        if not self._enable_prose_judge or self._max_prose_revisions < 1:
            return None
        return ProseGate(
            self.prose_judge,
            user_prompt=user_prompt,
            active_cast_filenames=active_cast_filenames,
            model=model,
            usage=usage,
            max_revisions=self._max_prose_revisions,
        )

    def set_background_change_callback(self, callback: BackgroundChangeCallback | None) -> None:
        self._on_background_change = callback

    async def settle_previous_maintenance(self, *, timeout: float = MAINTENANCE_JOIN_TIMEOUT_SECONDS) -> None:
        """Wait briefly for the previous turn's background maintenance; cancel cleanly if still busy so no race occurs."""
        task = self._maintenance_task
        if task is None:
            return
        if task.done():
            self._maintenance_task = None
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except TimeoutError:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Previous maintenance task ended with an error", exc_info=True)
        finally:
            if self._maintenance_task is task:
                self._maintenance_task = None

    async def wait_for_maintenance(self) -> MaintenanceOutcome | None:
        """Await any running background maintenance task to completion (used by evals and tests)."""
        task = self._maintenance_task
        if task is None:
            return None
        try:
            return await task
        except asyncio.CancelledError:
            return None
        finally:
            if self._maintenance_task is task:
                self._maintenance_task = None

    def cancel_maintenance(self) -> None:
        """Cancel any running background maintenance task (called on clear, undo, or teardown)."""
        task, self._maintenance_task = self._maintenance_task, None
        if task is not None and not task.done():
            task.cancel()

    def schedule_maintenance(
        self,
        story: Story,
        *,
        user_prompt: str,
        active_cast_filenames: Sequence[str],
        mechanics: Sequence[Mechanic],
        model: Model | str,
    ) -> None:
        """Spawn the out-of-band Silent Editor right after a PLAY turn completes."""
        if not self._enable_async_maintenance:
            return
        self.cancel_maintenance()

        async def _run() -> MaintenanceOutcome:
            outcome = await self.maintenance_agent.run(
                story,
                user_prompt=user_prompt,
                active_cast_filenames=active_cast_filenames,
                mechanics=mechanics,
                model=model,
            )
            if (outcome.lore_changed or outcome.clocks_changed) and self._on_background_change is not None:
                try:
                    await self._on_background_change(outcome.lore_changed, outcome.clocks_changed)
                except Exception:
                    logger.exception("Background maintenance notification failed")
            return outcome

        task = asyncio.get_running_loop().create_task(_run())
        self._maintenance_task = task

        def _cleanup(done: asyncio.Task[MaintenanceOutcome]) -> None:
            if self._maintenance_task is done:
                self._maintenance_task = None
            if not done.cancelled() and (error := done.exception()) is not None:
                logger.error("Unhandled roleplay maintenance error", exc_info=error)

        task.add_done_callback(_cleanup)

    async def prepare_play(
        self,
        story: Story,
        *,
        prompt: str,
        user_prompt: str | None = None,
        route: RouteDecision,
        mechanics: Sequence[Mechanic],
        primary_model: Model | str,
        fast_model: Model | str,
        usage: RunUsage,
        run_stage: bool = False,
        run_inflection: bool = False,
    ) -> PlayPreparation:
        """Execute optional STAGE or INFLECTION pre-passes and build the Taste-Blind PLAY turn prompt."""
        side_tools: list[SideToolRecord] = []
        active_cast = list(route.active_cast)
        lore_changed = False
        clocks_changed = False
        match_from_script = True

        if run_stage:
            stage_outcome: StageOutcome = await self.stage_agent.prepare(
                story,
                prompt,
                mechanics=mechanics,
                model=primary_model,
                usage=usage,
            )
            lore_changed = lore_changed or stage_outcome.lore_changed
            clocks_changed = clocks_changed or stage_outcome.clocks_changed
            lore = await story.list_lore()
            stage_cast = stage_outcome.new_cast or stage_outcome.updated_cast
            if stage_cast:
                # On a scene transition, load newly staged cast and prompt-named cast only — do not pull
                # stale characters from the pre-jump-cut script ending or offscreen ticks into the new room.
                match_from_script = False
                active_cast = [
                    item.filename
                    for item in match_active_cast(
                        lore,
                        prompt_text=prompt,
                        script="",
                        explicit_filenames=stage_cast,
                    )
                ]
            else:
                script = await story.read_script()
                active_cast = [
                    item.filename
                    for item in match_active_cast(lore, prompt_text=prompt, script=script, explicit_filenames=active_cast)
                ]

        settled_inflection: SettledInflection | None = None
        if run_inflection:
            settled_inflection = await self.inflection_agent.adjudicate(
                story,
                prompt,
                mechanics=mechanics,
                active_cast_filenames=active_cast,
                inflection_focus=route.inflection_focus,
                model=fast_model,
                usage=usage,
            )
            if settled_inflection is not None and settled_inflection.roll_result and settled_inflection.roll_question:
                side_tools.append(
                    SideToolRecord(
                        name="roll",
                        arguments=json.dumps({"question": settled_inflection.roll_question, "odds": settled_inflection.roll_odds}),
                        result=settled_inflection.roll_result,
                    )
                )

        pulse_text = await _read_pulse(story)
        visible_prompt = user_prompt if user_prompt is not None else prompt
        handoff_text = prompt if user_prompt is not None and prompt.strip() != user_prompt.strip() else None
        play_prompt = await play_turn_prompt(
            story,
            visible_prompt,
            mechanics,
            active_cast_filenames=active_cast,
            settled_inflection=settled_inflection,
            pulse_text=pulse_text,
            scene_handoff=handoff_text,
            match_from_script=match_from_script,
        )
        return PlayPreparation(
            play_prompt=list(play_prompt),
            active_cast=tuple(active_cast),
            route=route,
            consumed_pulse=pulse_text is not None,
            side_tools=side_tools,
            background_files_changed=(lore_changed, clocks_changed),
        )

    async def clear_consumed_pulse(self, story: Story) -> None:
        """Delete single-use ``sealed/pulse.md`` after PLAY has consumed it."""
        try:
            await story.delete_lore(filename=PULSE_FILENAME)
        except LoreEditError:
            pass


async def _read_pulse(story: Story) -> str | None:
    try:
        text = lore_body(await story.read_lore(filename=PULSE_FILENAME)).strip()
        return text or None
    except LoreEditError:
        return None


def create_play_agent(
    base_agent: Agent[Story, str],
    *,
    starting_script_len: int | None = None,
    workspace_toolset: AbstractToolset[Story] | None = None,
    retries: int = 2,
) -> Agent[Story, str]:
    """Create the cached PLAY agent inheriting the writer's model/settings, pinned to ``play.md`` and ``PLAY_TOOLSET``.

    When ``starting_script_len`` is provided, an output validator rejects long prose dumped into chat without calling
    ``append_to_script`` / ``edit_script``, prompting the model to write the beat into ``script.md`` instead.
    """
    agent = Agent(
        base_agent.model,
        name="storyline_roleplay_play",
        deps_type=Story,
        instructions=play_instructions(),
        toolsets=[workspace_toolset or PLAY_TOOLSET],
        model_settings=base_agent.model_settings,
        retries=retries,
    )
    if starting_script_len is not None:

        @agent.output_validator
        async def _require_prose_in_script(ctx: RunContext[Story], output: str) -> str:
            if len(output.strip()) <= PROSE_IN_CHAT_CHAR_THRESHOLD:
                return output
            current_len = len(await ctx.deps.read_script())
            if current_len == starting_script_len:
                raise ModelRetry(
                    "You put story prose in your chat reply instead of writing it to script.md. "
                    "Call append_to_script with that prose now, then finish with a single word like 'Updated.'."
                )
            return output

    return agent
