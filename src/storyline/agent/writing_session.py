"""One story's conversation with the writer agent.

A ``WritingSession`` owns what every interface needs around the agent: reading and repairing the saved conversation,
remembering the model in the story, and starting turns. A ``WritingTurn`` is one run of the agent: it builds the turn
prompt, streams the run's events, saves the conversation as it grows, and takes prompts typed while it works.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Self
from uuid import uuid4

from pydantic_ai import Agent, AgentRun
from pydantic_ai.exceptions import RunCancelled, UnexpectedModelBehavior, UserError
from pydantic_ai.messages import AgentStreamEvent, EnqueuedMessagesEvent, HandleResponseEvent, ModelMessage, ModelRequest, ModelResponse, UserContent, UserPromptPart
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings
from pydantic_ai.usage import RunUsage

from storyline.agent.assembly import RunAssembly, assemble
from storyline.agent.history import actionable_history, compact_history, project_play_history, without_last_turn
from storyline.agent.models import resolve_model, validate_model_name
from storyline.agent.roleplay import (
    BackgroundChangeCallback,
    RoleplayOrchestrator,
    SideToolRecord,
    create_play_agent,
    play_toolsets,
    recent_table_exchanges,
)
from storyline.agent.roleplay.prose_judge import gated_play_toolset
from storyline.agent.roleplay.table_agent import TableRunResult
from storyline.agent.story_context import turn_prompt, visible_prompt_text
from storyline.agent.writer import DEFAULT_MODEL_NAME
from storyline.agent.writer_tools import mechanic_toolset
from storyline.mechanics import Mechanic, MechanicError, resolve_mechanics
from storyline.presets import BUNDLED_PRESETS, PresetCatalog, PresetError
from storyline.workspace import ConversationHistoryError, Story, StorySetup, StorySetupError

ROLEPLAY_PRESET_ID = "roleplay"
RETRY_REASONING_EFFORT = "low"
_DEFAULT_ROLEPLAY = object()
"""Reasoning effort for the one retry of a response that spent the whole output cap reasoning."""
_REASONING_CUT_OFF = "Model token limit"
"""How Pydantic AI's error starts when a response hit the output cap before it produced anything but reasoning."""


def _reasoning_cut_off(error: UnexpectedModelBehavior) -> bool:
    return error.message.startswith(_REASONING_CUT_OFF)


def _without_cut_off_response(messages: list[ModelMessage]) -> list[ModelMessage]:
    """Drop the reasoning-only response at the end, so the history ends on the request the retry answers."""
    return messages[:-1] if messages and isinstance(messages[-1], ModelResponse) else messages


def _resolve_turn_model(agent: Agent[Story, str], model_override: Model | str | None, model_name: str) -> tuple[Model | str, bool]:
    """Return ``(model, is_override)``, honouring both explicit session overrides and ``agent.override(model=...)``."""
    if model_override is not None:
        return model_override, True
    override = agent._override_model.get()
    if override is not None:
        return override.value, True
    return resolve_model(model_name), False


@dataclass(frozen=True)
class PromptDelivered:
    """A prompt enqueued with ``WritingTurn.enqueue`` has reached the running agent."""

    enqueue_id: str


@dataclass(frozen=True)
class RunSetup:
    """What one turn runs with: the story's assembled preset and mechanics as they were when the turn started."""

    assembly: RunAssembly
    mechanics: tuple[Mechanic, ...]
    preset_id: str = "co-writing"


type SetupProvider = Callable[[], Awaitable[RunSetup]]
"""Reads the story's setup afresh and returns what a turn runs with; raises ``StorySetupError`` when the setup cannot be used."""

type TurnEvent = AgentStreamEvent | HandleResponseEvent | PromptDelivered


class TurnOutcome(StrEnum):
    """How a turn ended."""

    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    FAILED = "failed"


@dataclass(frozen=True)
class ArchivedHistory:
    """Saved history that could not be read and was moved aside."""

    reason: str
    archive_name: str


class SavedHistory:
    """The conversation as saved in a story: only what the next turn can run on."""

    def __init__(self, story: Story, messages: list[ModelMessage]) -> None:
        self._story = story
        self._messages = messages

    @property
    def messages(self) -> list[ModelMessage]:
        return list(self._messages)

    async def save(self, messages: list[ModelMessage]) -> None:
        """Save the conversation, dropping tool calls without results so an interrupted run never leaves the story broken."""
        self._messages = actionable_history(messages)
        await self._story.write_message_history(message_history=self._messages)


@dataclass
class _EnqueuedPrompt:
    id: str
    text: str
    delivery_id: str | None = None
    """The id the running agent reports once it has read the prompt."""
    delivered: bool = False


class WritingTurn:
    """One run of the writer agent on a prompt."""

    def __init__(
        self,
        *,
        story: Story,
        agent: Agent[Story, str],
        setup: SetupProvider,
        registry: Mapping[str, Mechanic],
        history: SavedHistory,
        prompt: str,
        model_name: str,
        model: Model | str | None,
        roleplay: RoleplayOrchestrator | None = None,
        on_background_change: BackgroundChangeCallback | None = None,
    ) -> None:
        self._story = story
        self._agent = agent
        self._setup = setup
        self._registry = registry
        self._history = history
        self._prompt = prompt
        self._model_name = model_name
        self._model_override = model
        self._roleplay = roleplay
        self._on_background_change = on_background_change
        self._run: AgentRun[Story, str] | None = None
        self._accepts_enqueue = False
        self._cancel_requested = False
        self._enqueued: list[_EnqueuedPrompt] = []
        self._outcome: TurnOutcome | None = None
        self._error: Exception | None = None
        self._reply = ""
        self._new_messages: list[ModelMessage] = []
        self._side_tool_calls: list[SideToolRecord] = []
        self._usage = RunUsage()

    @property
    def side_tool_calls(self) -> tuple[SideToolRecord, ...]:
        """Sealed tool calls executed by roleplay side-agents (e.g. code-rolled oracle calls in INFLECTION)."""
        return tuple(self._side_tool_calls)

    @property
    def outcome(self) -> TurnOutcome | None:
        """How the turn ended; ``None`` until it has."""
        return self._outcome

    @property
    def error(self) -> Exception | None:
        """The error that failed the turn."""
        return self._error

    @property
    def reply(self) -> str:
        """The agent's final reply, once the turn completed."""
        return self._reply

    @property
    def new_messages(self) -> list[ModelMessage]:
        """The messages this turn added, once it completed."""
        return list(self._new_messages)

    @property
    def usage(self) -> RunUsage:
        """What the completed turn used."""
        return self._usage

    @property
    def undelivered_prompts(self) -> tuple[str, ...]:
        """Prompts enqueued that the agent never read, in the order they were enqueued."""
        return tuple(prompt.text for prompt in self._enqueued if not prompt.delivered)

    def enqueue(self, text: str) -> str:
        """Hand the agent a prompt to read at its next model request, even before the run has started.

        Returns an id that the ``PromptDelivered`` event repeats once the agent has read it.
        """
        prompt = _EnqueuedPrompt(id=uuid4().hex, text=text)
        self._enqueued.append(prompt)
        self._hand_over(prompt)
        return prompt.id

    def cancel(self) -> None:
        """Stop the turn; what the agent completed so far is kept."""
        self._cancel_requested = True
        if self._run is not None:
            self._run.cancel()

    async def run(self) -> None:
        """Run the turn to its end without streaming; read ``outcome`` afterwards."""
        async for _ in self._drive(stream=False):
            pass

    def events(self) -> AsyncIterator[TurnEvent]:
        """Run the turn, yielding its events as they happen; read ``outcome`` once the iterator ends."""
        return self._drive(stream=True)

    async def _drive(self, *, stream: bool) -> AsyncIterator[TurnEvent]:
        run: AgentRun[Story, str] | None = None
        previous = self._history.messages
        try:
            if self._model_override is None:
                await self._story.write_model_name(model_name=self._model_name)
            setup = await self._setup()
            if setup.preset_id == ROLEPLAY_PRESET_ID and self._roleplay is not None:
                async for event in self._drive_roleplay(setup, stream=stream):
                    yield event
                return
            model = self._model_override if self._model_override is not None else resolve_model(self._model_name)
            prompt = await turn_prompt(self._story, self._prompt, setup.mechanics, registry=self._registry)
            previous = self._history.messages
            # The prompt is kept from the start, so a turn that dies before it saves anything still leaves what the user asked.
            await self._history.save([*previous, ModelRequest(parts=[UserPromptPart(content=prompt)])])
            if self._cancel_requested:
                self._outcome = TurnOutcome.INTERRUPTED
                return
            projected = compact_history(previous)
            prior_turn_messages: list[ModelMessage] = []
            model_history = projected
            user_prompt: list[UserContent] | None = prompt
            settings: OpenRouterModelSettings | None = None
            usage = RunUsage()
            while True:
                try:
                    try:
                        async with self._agent.iter(
                            user_prompt,
                            deps=self._story,
                            message_history=model_history,
                            model=model,
                            model_settings=settings,
                            instructions=setup.assembly.instructions,
                            capabilities=list(setup.assembly.capabilities),
                            toolsets=[mechanic_toolset(self._registry), *setup.assembly.toolsets],
                        ) as run:
                            self._run = run
                            self._accepts_enqueue = True
                            for enqueued in self._enqueued:
                                self._hand_over(enqueued)
                            if self._cancel_requested:
                                run.cancel()
                            seen_model_request = False
                            async for node in run:
                                if Agent.is_model_request_node(node):
                                    if seen_model_request:
                                        await self._history.save([*previous, *prior_turn_messages, *run.new_messages(), node.request])
                                    seen_model_request = True
                                if Agent.is_model_request_node(node) or Agent.is_call_tools_node(node):
                                    if stream:
                                        async with node.stream(run.ctx) as events:
                                            async for event in events:
                                                yield self._translate(event)
                    finally:
                        self._accepts_enqueue = False
                        self._run = None
                    break
                except UnexpectedModelBehavior as error:
                    # A response that spent the whole output cap reasoning produced nothing to keep. Rather than fail the
                    # turn, so the user resends and the same thing happens again, retry that one response once with less
                    # reasoning, from what the turn has saved so far.
                    if settings is not None or run is None or not _reasoning_cut_off(error):
                        raise
                    usage.incr(run.usage)
                    cleaned = _without_cut_off_response(run.new_messages())
                    prior_turn_messages.extend(cleaned)
                    await self._history.save([*previous, *prior_turn_messages])
                    model_history = [*projected, *prior_turn_messages]
                    user_prompt = None
                    settings = OpenRouterModelSettings(openrouter_reasoning={"effort": RETRY_REASONING_EFFORT})
                    for enqueued in self._enqueued:
                        if not enqueued.delivered:
                            enqueued.delivery_id = None
            all_new = [*prior_turn_messages, *run.new_messages()]
            await self._history.save([*previous, *all_new])
            self._reply = run.result.output if run.result is not None else ""
            self._new_messages = all_new
            if not stream:
                self._mark_delivered_from_messages(self._new_messages)
            usage.incr(run.usage)
            self._usage = usage
            self._outcome = TurnOutcome.COMPLETED
        except RunCancelled as error:
            run_new = error.all_messages()[len(model_history) :]
            full = [*previous, *prior_turn_messages, *run_new]
            if len(full) > len(previous):
                await self._history.save(full)
            self._outcome = TurnOutcome.INTERRUPTED
        except asyncio.CancelledError:
            self._outcome = TurnOutcome.INTERRUPTED
            if run is not None:
                full = [*previous, *prior_turn_messages, *run.new_messages()]
                if len(full) > len(previous):
                    await self._history.save(full)
            raise
        except Exception as error:
            self._error = error
            self._outcome = TurnOutcome.FAILED
            if run is not None:
                full = [*previous, *prior_turn_messages, *run.new_messages()]
                if len(full) > len(previous):
                    await self._history.save(full)
        finally:
            self._accepts_enqueue = False
            self._run = None

    async def _drive_roleplay(self, setup: RunSetup, *, stream: bool) -> AsyncIterator[TurnEvent]:
        """Run a roleplay turn through the proactive router, isolated lanes, cached PLAY, and async maintenance."""
        assert self._roleplay is not None
        previous = self._history.messages
        usage = RunUsage()
        run: AgentRun[Story, str] | None = None
        prior_turn_messages: list[ModelMessage] = []
        model_history: list[ModelMessage] = []
        try:
            primary_model, _ = _resolve_turn_model(self._agent, self._model_override, self._model_name)
            await self._roleplay.settle_previous_maintenance()
            if self._cancel_requested:
                await self._history.save([*previous, ModelRequest(parts=[UserPromptPart(content=self._prompt)])])
                self._outcome = TurnOutcome.INTERRUPTED
                return

            route = await self._roleplay.router.route(
                self._story,
                self._prompt,
                history=previous,
                mechanics=setup.mechanics,
                model=primary_model,
                usage=usage,
            )
            if self._cancel_requested:
                await self._history.save([*previous, ModelRequest(parts=[UserPromptPart(content=self._prompt)])])
                self._outcome = TurnOutcome.INTERRUPTED
                return

            effective_prompt = self._prompt
            visible_user_prompt = self._prompt
            run_stage = route.lane == "transition"
            run_inflection = route.lane == "play_inflection"

            if route.lane in ("table", "mixed_table_then_play"):
                mixed = route.lane == "mixed_table_then_play"
                table_result: TableRunResult | None = None

                async def _save_table_start(request: ModelRequest) -> None:
                    if not mixed:
                        await self._history.save([*previous, request])

                def _set_active_run(active: AgentRun[Story, str] | None) -> None:
                    self._run = active
                    self._accepts_enqueue = active is not None and not mixed
                    if active is not None:
                        if self._accepts_enqueue:
                            for enqueued in self._enqueued:
                                self._hand_over(enqueued)
                        if self._cancel_requested:
                            active.cancel()

                def _stop_table_enqueues() -> None:
                    self._accepts_enqueue = False

                async for item in self._roleplay.table_agent.stream_turn(
                    self._story,
                    self._prompt,
                    mechanics=setup.mechanics,
                    model=primary_model,
                    recent_table_exchanges=recent_table_exchanges(previous),
                    mixed_mode=mixed,
                    stream=stream,
                    on_start_save=_save_table_start,
                    on_run_changed=_set_active_run,
                    on_handoff_queued=_stop_table_enqueues,
                ):
                    if isinstance(item, TableRunResult):
                        table_result = item
                    else:
                        yield self._translate(item)

                self._accepts_enqueue = False
                assert table_result is not None
                if not stream:
                    self._mark_delivered_from_messages(table_result.new_messages)
                usage.incr(table_result.usage)
                if table_result.handoff is None:
                    await self._history.save([*previous, *table_result.new_messages])
                    self._reply = table_result.reply
                    self._new_messages = table_result.new_messages
                    self._usage = usage
                    self._outcome = TurnOutcome.COMPLETED
                    return
                delivered_at_table = [enqueued.text for enqueued in self._enqueued if enqueued.delivered]
                if delivered_at_table:
                    visible_user_prompt = "\n\n".join([self._prompt, *delivered_at_table])
                effective_prompt = table_result.handoff.ic_prompt or visible_user_prompt
                run_stage = table_result.handoff.stage_needed
                run_inflection = False

            prep = await self._roleplay.prepare_play(
                self._story,
                prompt=effective_prompt,
                user_prompt=visible_user_prompt,
                route=route,
                mechanics=setup.mechanics,
                primary_model=primary_model,
                fast_model=primary_model,
                usage=usage,
                run_stage=run_stage,
                run_inflection=run_inflection,
            )
            self._side_tool_calls.extend(prep.side_tools)
            if prep.background_files_changed != (False, False) and self._on_background_change is not None:
                await self._on_background_change(*prep.background_files_changed)

            await self._history.save([*previous, ModelRequest(parts=[UserPromptPart(content=prep.play_prompt)])])
            if self._cancel_requested:
                self._outcome = TurnOutcome.INTERRUPTED
                return

            projected = project_play_history(previous)
            model_history = projected
            user_prompt: list[UserContent] | None = prep.play_prompt
            settings: OpenRouterModelSettings | None = None
            starting_script_len = len(await self._story.read_script())
            prose_gate = self._roleplay.create_prose_gate(
                user_prompt=visible_user_prompt,
                active_cast_filenames=prep.active_cast,
                model=primary_model,
                usage=usage,
            )
            play_agent = create_play_agent(
                self._agent,
                starting_script_len=starting_script_len,
                workspace_toolset=gated_play_toolset(prose_gate) if prose_gate is not None else None,
                retries=max(2, prose_gate.max_revisions + 2) if prose_gate is not None else 2,
            )
            extra_toolsets = play_toolsets(setup.mechanics)[1:]

            try:
                while True:
                    try:
                        try:
                            async with play_agent.iter(
                                user_prompt,
                                deps=self._story,
                                message_history=model_history,
                                model=primary_model,
                                model_settings=settings,
                                toolsets=extra_toolsets,
                            ) as run:
                                # Keep PLAY cancellable, but never inject raw mid-turn enqueues directly into
                                # the taste-blind PLAY lane: queued prompts stay for the next routed turn.
                                self._run = run
                                self._accepts_enqueue = False
                                if self._cancel_requested:
                                    run.cancel()
                                seen_model_request = False
                                async for node in run:
                                    if Agent.is_model_request_node(node):
                                        if seen_model_request:
                                            await self._history.save([*previous, *prior_turn_messages, *run.new_messages(), node.request])
                                        seen_model_request = True
                                    if Agent.is_model_request_node(node) or Agent.is_call_tools_node(node):
                                        if stream:
                                            async with node.stream(run.ctx) as events:
                                                async for event in events:
                                                    yield self._translate(event)
                        finally:
                            self._run = None
                        break
                    except UnexpectedModelBehavior as error:
                        if settings is not None or run is None or not _reasoning_cut_off(error):
                            raise
                        usage.incr(run.usage)
                        cleaned = _without_cut_off_response(run.new_messages())
                        prior_turn_messages.extend(cleaned)
                        await self._history.save([*previous, *prior_turn_messages])
                        model_history = [*projected, *prior_turn_messages]
                        user_prompt = None
                        settings = OpenRouterModelSettings(openrouter_reasoning={"effort": RETRY_REASONING_EFFORT})
            finally:
                if prose_gate is not None and prose_gate.records:
                    self._side_tool_calls.extend(prose_gate.records)

            all_new = [*prior_turn_messages, *run.new_messages()]
            await self._history.save([*previous, *all_new])
            if prep.consumed_pulse:
                await self._roleplay.clear_consumed_pulse(self._story)
            self._reply = run.result.output if run.result is not None else ""
            self._new_messages = all_new
            usage.incr(run.usage)
            self._usage = usage
            self._outcome = TurnOutcome.COMPLETED
            self._roleplay.schedule_maintenance(
                self._story,
                user_prompt=effective_prompt,
                active_cast_filenames=prep.active_cast,
                mechanics=setup.mechanics,
                model=primary_model,
            )
        except RunCancelled as error:
            run_new = error.all_messages()[len(model_history) :]
            full = [*previous, *prior_turn_messages, *run_new]
            if len(full) > len(previous):
                await self._history.save(full)
            self._outcome = TurnOutcome.INTERRUPTED
        except asyncio.CancelledError:
            self._outcome = TurnOutcome.INTERRUPTED
            if run is not None:
                full = [*previous, *prior_turn_messages, *run.new_messages()]
                if len(full) > len(previous):
                    await self._history.save(full)
            raise
        except Exception as error:
            self._error = error
            self._outcome = TurnOutcome.FAILED
            if run is not None:
                full = [*previous, *prior_turn_messages, *run.new_messages()]
                if len(full) > len(previous):
                    await self._history.save(full)
        finally:
            self._accepts_enqueue = False
            self._run = None

    def _hand_over(self, prompt: _EnqueuedPrompt) -> None:
        if self._accepts_enqueue and self._run is not None and prompt.delivery_id is None:
            try:
                prompt.delivery_id = self._run.enqueue(prompt.text)
            except UserError:
                self._run = None

    def _mark_delivered_from_messages(self, new_messages: list[ModelMessage]) -> None:
        """When running without streaming events, infer delivered enqueued prompts from the messages added after the first request."""
        if not self._enqueued:
            return
        follow_up_texts = [
            text
            for message in new_messages[1:]
            if isinstance(message, ModelRequest)
            for part in message.parts
            if isinstance(part, UserPromptPart) and (text := visible_prompt_text(part.content)) is not None
        ]
        for text in follow_up_texts:
            for enqueued in self._enqueued:
                if not enqueued.delivered and enqueued.text == text:
                    enqueued.delivered = True
                    break

    def _translate(self, event: AgentStreamEvent | HandleResponseEvent) -> TurnEvent:
        if isinstance(event, EnqueuedMessagesEvent):
            for enqueued in self._enqueued:
                if enqueued.delivery_id == event.enqueue_id:
                    enqueued.delivered = True
                    return PromptDelivered(enqueue_id=enqueued.id)
        return event


class WritingSession:
    """A story's conversation with the writer: its history, its model and the turns that extend them."""

    def __init__(
        self,
        *,
        story: Story,
        agent: Agent[Story, str],
        setup: StorySetup,
        run_setup: RunSetup,
        presets: PresetCatalog,
        registry: Mapping[str, Mechanic],
        history: SavedHistory,
        model_name: str,
        model_from_story: bool,
        review_model_name: str | None = None,
        archived_history: ArchivedHistory | None,
        model: Model | str | None,
        roleplay: RoleplayOrchestrator | None = None,
    ) -> None:
        self._story = story
        self._agent = agent
        self._setup = setup
        self._run_setup = run_setup
        self._presets = presets
        self._registry = registry
        self._history = history
        self._model_name = model_name
        self._review_model_name = review_model_name
        self._model_override = model
        self._roleplay = roleplay
        self._on_background_change: BackgroundChangeCallback | None = None
        self.model_from_story = model_from_story
        """Whether the model was the one remembered in the story rather than the default."""
        self.archived_history = archived_history
        """Set when the saved history was unreadable and was moved aside to start a new conversation."""

    @classmethod
    async def open(
        cls,
        *,
        story: Story,
        agent: Agent[Story, str],
        default_model_name: str = DEFAULT_MODEL_NAME,
        model: Model | str | None = None,
        registry: Mapping[str, Mechanic],
        presets: PresetCatalog = BUNDLED_PRESETS,
        roleplay: RoleplayOrchestrator | None | object = _DEFAULT_ROLEPLAY,
    ) -> Self:
        """Open a story's conversation, repairing or archiving saved history that a run could not continue from.

        ``model`` runs turns on that model instead of the one ``model_name`` names, and the story does not remember it.
        Raise ``StorySetupError`` when the story's setup is unreadable or names a preset or mechanic that ``presets`` and
        ``registry`` do not have.
        """
        setup = await story.read_setup()
        run_setup = _run_setup(setup, presets, registry)
        archived: ArchivedHistory | None = None
        try:
            saved = await story.read_message_history()
        except ConversationHistoryError as error:
            archived = ArchivedHistory(reason=str(error), archive_name=await story.archive_message_history())
            saved = []
        history = SavedHistory(story, actionable_history(saved))
        if history.messages != saved:
            await history.save(history.messages)
        remembered = await story.read_model_name()
        remembered_review = await story.read_review_model_name()
        resolved_roleplay = RoleplayOrchestrator() if roleplay is _DEFAULT_ROLEPLAY else roleplay
        assert resolved_roleplay is None or isinstance(resolved_roleplay, RoleplayOrchestrator)
        return cls(
            story=story,
            agent=agent,
            setup=setup,
            run_setup=run_setup,
            presets=presets,
            registry=registry,
            history=history,
            model_name=remembered or default_model_name,
            model_from_story=remembered is not None,
            review_model_name=remembered_review,
            archived_history=archived,
            model=model,
            roleplay=resolved_roleplay,
        )

    @property
    def story(self) -> Story:
        return self._story

    @property
    def preset_id(self) -> str:
        """The preset the story runs as; it follows the story's setup from the turn that notices a change."""
        return self._setup.preset

    @property
    def mechanics(self) -> tuple[Mechanic, ...]:
        """The story's mechanics as of the last turn that started, in the order they are assembled."""
        return self._run_setup.mechanics

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def review_model_name(self) -> str | None:
        """The separate reviewer model remembered for this story, or None when it defaults to the main story model."""
        return self._review_model_name

    @property
    def message_history(self) -> list[ModelMessage]:
        """A copy of the saved conversation."""
        return self._history.messages

    async def set_model(self, model_name: str) -> None:
        """Use a model from the next turn on and remember it in the story; raise ``ModelNameError`` for a name no turn could run on."""
        validate_model_name(model_name)
        await self._story.write_model_name(model_name=model_name)
        self._model_name = model_name
        self.model_from_story = True

    async def set_review_model(self, model_name: str | None) -> None:
        """Use a separate reviewer model from the next turn on, or pass None/empty to default to the main story model."""
        cleaned = (model_name or "").strip() or None
        if cleaned is not None:
            validate_model_name(cleaned)
        await self._story.write_review_model_name(model_name=cleaned)
        self._review_model_name = cleaned

    async def clear(self) -> None:
        """Start a new conversation; the story's script and lore are unchanged."""
        if self._roleplay is not None:
            self._roleplay.cancel_maintenance()
        await self._history.save([])

    async def undo_last_turn(self) -> str | None:
        """Remove the last turn from the conversation and return what the user wrote in it, or None when there is none.

        Only the conversation changes: whatever the agent wrote to the story's files in that turn stays.
        """
        if self._roleplay is not None:
            self._roleplay.cancel_maintenance()
        removed = without_last_turn(self._history.messages)
        if removed is None:
            return None
        await self._history.save(removed.history)
        return removed.prompt

    def set_background_change_callback(self, callback: BackgroundChangeCallback | None) -> None:
        """Register a listener notified when roleplay background maintenance updates lore or clocks."""
        self._on_background_change = callback
        if self._roleplay is not None:
            self._roleplay.set_background_change_callback(callback)

    async def wait_for_maintenance(self) -> None:
        """Wait for any out-of-band roleplay maintenance task to finish (used by evals and tests)."""
        if self._roleplay is not None:
            await self._roleplay.wait_for_maintenance()

    def cancel_maintenance(self) -> None:
        """Cancel any out-of-band roleplay maintenance task."""
        if self._roleplay is not None:
            self._roleplay.cancel_maintenance()

    async def refresh_setup(self) -> RunSetup:
        """Read the story's setup and, if it changed since the last read, assemble it again; return what a turn runs with.

        Raise ``StorySetupError`` when the setup is unreadable or names a preset or mechanic this version does not have.
        """
        setup = await self._story.read_setup()
        if setup != self._setup:
            self._run_setup = _run_setup(setup, self._presets, self._registry)
            self._setup = setup
        return self._run_setup

    def turn(self, prompt: str) -> WritingTurn:
        """Prepare a turn on the current model and conversation; nothing runs until its events are consumed.

        The turn reads the story's setup when it starts, so a mechanic enabled during one turn applies from the next.
        """
        return WritingTurn(
            story=self._story,
            agent=self._agent,
            setup=self.refresh_setup,
            registry=self._registry,
            history=self._history,
            prompt=prompt,
            model_name=self._model_name,
            model=self._model_override,
            roleplay=self._roleplay,
            on_background_change=self._on_background_change,
        )


def _run_setup(setup: StorySetup, presets: PresetCatalog, registry: Mapping[str, Mechanic]) -> RunSetup:
    try:
        preset = presets.get(setup.preset)
    except PresetError as error:
        raise StorySetupError(f"story.json names a preset this version does not have: {error}") from error
    try:
        mechanics = resolve_mechanics(setup.mechanics, registry)
    except MechanicError as error:
        raise StorySetupError(f"story.json names a mechanic this version does not have: {error}") from error
    return RunSetup(assembly=assemble(preset, mechanics), mechanics=mechanics, preset_id=preset.id)
