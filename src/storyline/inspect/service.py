"""Read-only, storage-agnostic inspection of users, stories, state and conversation turns."""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

from storyline.agent import validate_model_name
from storyline.agent.sealing import tool_call_is_sealed
from storyline.inspect.turns import ParsedTurn, parse_turns
from storyline.mechanics import Mechanic
from storyline.presets import BUNDLED_PRESETS, DEFAULT_PRESET_ID, setup_for
from storyline.registry import MECHANICS
from storyline.room.transcript import SealedPredicate
from storyline.web.user_workspaces import UserWorkspaces
from storyline.workspace import (
    AgendaError,
    AgendaItem,
    Clock,
    ClockError,
    ConversationHistoryError,
    LoreFile,
    Reaction,
    ReactionLogError,
    Roll,
    RollLogError,
    Story,
    StorySetup,
    StorySetupError,
    TextEdit,
    Workspace,
)
from storyline.workspace.file_story import SEALED_DIRNAME
from storyline.workspace.text_edit import paragraphs

PREVIEW_CHARS = 180
MAX_LIST_LIMIT = 100
MAX_TURN_SPAN = 50
SEARCH_SNIPPET_RADIUS = 100


class UserSummary(BaseModel):
    """High-level summary of one user workspace."""

    model_config = ConfigDict(frozen=True)

    user_id: str
    story_count: int
    active_story: str | None
    has_taste: bool


class LoreIndexEntry(BaseModel):
    """Discoverable lore metadata without the file body."""

    model_config = ConfigDict(frozen=True)

    filename: str
    summary: str | None
    keywords: str | None
    sealed: bool


class StorySummary(BaseModel):
    """Compact metadata for one story in a workspace listing."""

    model_config = ConfigDict(frozen=True)

    name: str
    preset: str | None
    mechanics: list[str]
    model: str | None
    turn_count: int
    script_paragraphs: int
    lore_count: int
    sealed_lore_count: int
    agenda_count: int
    clock_count: int
    reaction_count: int
    roll_count: int
    warnings: list[str]


class StoryOverview(BaseModel):
    """Full structured state snapshot of a story, excluding prose and full chat bodies."""

    model_config = ConfigDict(frozen=True)

    user_id: str
    name: str
    setup: StorySetup | None
    model: str | None
    script_paragraphs: int
    script_chars: int
    turn_count: int
    tool_error_count: int
    lore: list[LoreIndexEntry]
    agenda: list[AgendaItem]
    clocks: list[Clock]
    rolls: list[Roll]
    reactions: list[Reaction]
    warnings: list[str]


class TurnSummary(BaseModel):
    """Compact summary of one conversation turn."""

    model_config = ConfigDict(frozen=True)

    turn_index: int
    user_preview: str
    writer_preview: str
    tool_names: list[str]
    tool_call_count: int
    has_errors: bool
    sealed_touched: bool


class TurnList(BaseModel):
    """Paginated listing of conversation turns."""

    model_config = ConfigDict(frozen=True)

    total_turns: int
    offset: int
    limit: int
    turns: list[TurnSummary]


class TurnToolCallView(BaseModel):
    """One tool call inside a turn with arguments, result and outcome."""

    model_config = ConfigDict(frozen=True)

    tool_call_id: str
    tool_name: str
    arguments: str
    result: str | None
    outcome: str
    sealed: bool


class TurnDetail(BaseModel):
    """Complete content of one conversation turn."""

    model_config = ConfigDict(frozen=True)

    turn_index: int
    user_prompt: str
    tool_calls: list[TurnToolCallView]
    writer_reply: str
    has_errors: bool
    sealed_touched: bool
    raw_messages: list[dict[str, object]] | None = None


class ChatHit(BaseModel):
    """One search match inside a story's conversation history."""

    model_config = ConfigDict(frozen=True)

    turn_index: int
    kind: Literal["user", "writer", "tool_arguments", "tool_result"]
    tool_name: str | None = None
    snippet: str


class ScriptSlice(BaseModel):
    """A full script or 1-indexed paragraph range."""

    model_config = ConfigDict(frozen=True)

    total_paragraphs: int
    start_paragraph: int
    end_paragraph: int
    text: str


class LoreDocument(BaseModel):
    """Full content of one lore file."""

    model_config = ConfigDict(frozen=True)

    filename: str
    sealed: bool
    text: str


class TruncateResult(BaseModel):
    """Result of truncating a story's conversation history."""

    model_config = ConfigDict(frozen=True)

    previous_turns: int
    kept_turns: int


class StoryInspectionService:
    """Operator service operating purely over ``UserWorkspaces`` and ``Story`` protocols."""

    def __init__(self, workspaces: UserWorkspaces, *, is_room_open: Callable[[str, str], bool] | None = None) -> None:
        self._workspaces = workspaces
        self._is_room_open = is_room_open

    async def list_users(self) -> list[UserSummary]:
        """Return every known user workspace with basic counts."""
        summaries: list[UserSummary] = []
        for user_id in await self._workspaces.list_users():
            workspace = self._workspaces.workspace_for(user_id)
            stories = await workspace.list_stories()
            active = await workspace.read_active_story()
            taste = await workspace.read_taste()
            summaries.append(
                UserSummary(
                    user_id=user_id,
                    story_count=len(stories),
                    active_story=active if active in stories else None,
                    has_taste=bool(taste.strip()),
                )
            )
        return summaries

    async def list_stories(self, user_id: str) -> list[StorySummary]:
        """Return compact summaries of every story belonging to ``user_id``."""
        workspace = await self._workspace_for(user_id)
        summaries: list[StorySummary] = []
        for name in await workspace.list_stories():
            story = await workspace.open_story(name=name)
            summaries.append(await self._summarize_story(story))
        return summaries

    async def get_story_overview(self, user_id: str, story_name: str) -> StoryOverview:
        """Return the structured state and stats of one story."""
        story = await self._open_story(user_id, story_name)
        warnings: list[str] = []
        setup = await _safe_read(story.read_setup, StorySetupError, warnings, "setup")
        model = await story.read_model_name()
        script = await story.read_script()
        lore = await story.list_lore()
        agenda = await _safe_read(story.read_agenda, AgendaError, warnings, "agenda") or ()
        clocks = await _safe_read(story.read_clocks, ClockError, warnings, "clocks") or ()
        rolls = await _safe_read(story.read_rolls, RollLogError, warnings, "rolls") or ()
        reactions = await _safe_read(story.read_reactions, ReactionLogError, warnings, "reactions") or ()
        turns = await _read_turns_safe(story, setup, warnings)

        tool_error_count = sum(1 for turn in turns for call in turn.tool_calls if call.outcome != "success")
        return StoryOverview(
            user_id=user_id,
            name=story.name,
            setup=setup,
            model=model,
            script_paragraphs=len(paragraphs(script)),
            script_chars=len(script),
            turn_count=len(turns),
            tool_error_count=tool_error_count,
            lore=[_lore_index_entry(entry) for entry in lore],
            agenda=list(agenda),
            clocks=list(clocks),
            rolls=list(rolls),
            reactions=list(reactions),
            warnings=warnings,
        )

    async def list_turns(self, user_id: str, story_name: str, *, offset: int = 0, limit: int = 20) -> TurnList:
        """Return a paginated, compact turn index for one story."""
        if offset < 0:
            raise ValueError("offset must be non-negative.")
        clamped_limit = max(1, min(limit, MAX_LIST_LIMIT))
        turns = await self._read_turns(user_id, story_name)
        page = turns[offset : offset + clamped_limit]
        return TurnList(
            total_turns=len(turns),
            offset=offset,
            limit=clamped_limit,
            turns=[
                TurnSummary(
                    turn_index=turn.turn_index,
                    user_preview=_preview(turn.user_prompt),
                    writer_preview=_preview(turn.writer_reply),
                    tool_names=[call.tool_name for call in turn.tool_calls],
                    tool_call_count=len(turn.tool_calls),
                    has_errors=turn.has_errors,
                    sealed_touched=turn.sealed_touched,
                )
                for turn in page
            ],
        )

    async def get_turns(
        self,
        user_id: str,
        story_name: str,
        *,
        start: int = 1,
        end: int | None = None,
        include_raw: bool = False,
    ) -> list[TurnDetail]:
        """Return full details for 1-indexed turns ``[start, end]`` (inclusive); defaults to a single turn."""
        if start < 1:
            raise ValueError("start must be at least 1.")
        stop = start if end is None else end
        if stop < start:
            raise ValueError("end must be greater than or equal to start.")
        if stop - start + 1 > MAX_TURN_SPAN:
            raise ValueError(f"At most {MAX_TURN_SPAN} turns can be fetched in one call.")

        turns = await self._read_turns(user_id, story_name)
        selected = [turn for turn in turns if start <= turn.turn_index <= stop]
        return [
            TurnDetail(
                turn_index=turn.turn_index,
                user_prompt=turn.user_prompt,
                tool_calls=[
                    TurnToolCallView(
                        tool_call_id=call.tool_call_id,
                        tool_name=call.tool_name,
                        arguments=call.arguments,
                        result=call.result,
                        outcome=call.outcome,
                        sealed=call.sealed,
                    )
                    for call in turn.tool_calls
                ],
                writer_reply=turn.writer_reply,
                has_errors=turn.has_errors,
                sealed_touched=turn.sealed_touched,
                raw_messages=turn.dump_raw_messages() if include_raw else None,
            )
            for turn in selected
        ]

    async def search_chat(
        self,
        user_id: str,
        story_name: str,
        *,
        query: str,
        role: Literal["user", "writer", "tool"] | None = None,
        tool_name: str | None = None,
        limit: int = 20,
    ) -> list[ChatHit]:
        """Case-insensitive substring search across user prompts, writer replies, and tool calls."""
        needle = query.strip().lower()
        if not needle:
            raise ValueError("query must not be empty.")
        clamped_limit = max(1, min(limit, MAX_LIST_LIMIT))
        turns = await self._read_turns(user_id, story_name)

        hits: list[ChatHit] = []
        for turn in turns:
            if tool_name is None and role in (None, "user") and needle in turn.user_prompt.lower():
                hits.append(ChatHit(turn_index=turn.turn_index, kind="user", snippet=_match_snippet(turn.user_prompt, needle)))
                if len(hits) >= clamped_limit:
                    return hits
            if tool_name is None and role in (None, "writer") and needle in turn.writer_reply.lower():
                hits.append(ChatHit(turn_index=turn.turn_index, kind="writer", snippet=_match_snippet(turn.writer_reply, needle)))
                if len(hits) >= clamped_limit:
                    return hits
            if role in (None, "tool"):
                for call in turn.tool_calls:
                    if tool_name is not None and call.tool_name != tool_name:
                        continue
                    if needle in call.arguments.lower():
                        hits.append(ChatHit(turn_index=turn.turn_index, kind="tool_arguments", tool_name=call.tool_name, snippet=_match_snippet(call.arguments, needle)))
                        if len(hits) >= clamped_limit:
                            return hits
                    if call.result is not None and needle in call.result.lower():
                        hits.append(ChatHit(turn_index=turn.turn_index, kind="tool_result", tool_name=call.tool_name, snippet=_match_snippet(call.result, needle)))
                        if len(hits) >= clamped_limit:
                            return hits
        return hits

    async def read_script(
        self,
        user_id: str,
        story_name: str,
        *,
        start_paragraph: int | None = None,
        end_paragraph: int | None = None,
    ) -> ScriptSlice:
        """Read the full script or a 1-indexed inclusive paragraph range."""
        story = await self._open_story(user_id, story_name)
        script = await story.read_script()
        blocks = paragraphs(script)
        total = len(blocks)
        if start_paragraph is None and end_paragraph is None:
            return ScriptSlice(total_paragraphs=total, start_paragraph=1 if total else 0, end_paragraph=total, text=script)

        start = 1 if start_paragraph is None else start_paragraph
        end = total if end_paragraph is None else end_paragraph
        if start < 1:
            raise ValueError("start_paragraph must be at least 1.")
        if end < start:
            raise ValueError("end_paragraph must be greater than or equal to start_paragraph.")
        selected = [block.text for block in blocks if start <= block.number <= end]
        actual_end = min(end, total) if selected else 0
        actual_start = start if selected else 0
        return ScriptSlice(
            total_paragraphs=total,
            start_paragraph=actual_start,
            end_paragraph=actual_end,
            text="\n\n".join(selected),
        )

    async def read_lore(self, user_id: str, story_name: str, *, filename: str) -> LoreDocument:
        """Read one lore file (public or ``sealed/<name>.md``)."""
        story = await self._open_story(user_id, story_name)
        text = await story.read_lore(filename=filename)
        normalized = filename.strip().replace("\\", "/")
        return LoreDocument(filename=normalized, sealed=normalized.startswith(f"{SEALED_DIRNAME}/"), text=text)

    async def read_taste(self, user_id: str) -> str:
        """Read the user's cross-story taste profile."""
        workspace = await self._workspace_for(user_id)
        return await workspace.read_taste()

    async def write_taste(self, user_id: str, *, content: str) -> None:
        """Replace the user's cross-story taste profile."""
        workspace = await self._workspace_for(user_id)
        await workspace.write_taste(content=content)

    async def create_story(self, user_id: str, story_name: str, *, preset: str | None = None) -> str:
        """Create a new story in ``user_id``'s workspace."""
        workspace = await self._workspace_for(user_id)
        setup = setup_for(BUNDLED_PRESETS.get(preset or DEFAULT_PRESET_ID), MECHANICS)
        story = await workspace.create_story(name=story_name, setup=setup)
        return story.name

    async def append_script(self, user_id: str, story_name: str, *, text: str) -> TextEdit:
        """Append text to a story's script."""
        story = await self._open_story_for_write(user_id, story_name)
        return await story.append_script(text=text)

    async def replace_in_script(self, user_id: str, story_name: str, *, find: str, replace: str) -> TextEdit:
        """Replace a unique passage in a story's script."""
        story = await self._open_story_for_write(user_id, story_name)
        return await story.replace_in_script(find=find, replace=replace)

    async def write_lore(self, user_id: str, story_name: str, *, filename: str, content: str) -> TextEdit:
        """Create or replace a lore file (public or ``sealed/<name>.md``)."""
        story = await self._open_story_for_write(user_id, story_name)
        return await story.write_lore(filename=filename, content=content)

    async def delete_lore(self, user_id: str, story_name: str, *, filename: str) -> None:
        """Delete a lore file."""
        story = await self._open_story_for_write(user_id, story_name)
        await story.delete_lore(filename=filename)

    async def write_agenda(self, user_id: str, story_name: str, *, items: Sequence[AgendaItem]) -> list[AgendaItem]:
        """Replace a story's agenda."""
        story = await self._open_story_for_write(user_id, story_name)
        await story.write_agenda(items=items)
        return list(await story.read_agenda())

    async def write_clocks(self, user_id: str, story_name: str, *, clocks: Sequence[Clock]) -> list[Clock]:
        """Replace a story's clocks."""
        story = await self._open_story_for_write(user_id, story_name)
        updated = await story.change_clocks(change=lambda _: clocks)
        return list(updated)

    async def write_setup(self, user_id: str, story_name: str, *, preset: str, mechanics: Sequence[str]) -> StorySetup:
        """Replace a story's setup record (preset and enabled mechanics)."""
        BUNDLED_PRESETS.get(preset)
        unknown = [mechanic_id for mechanic_id in mechanics if mechanic_id not in MECHANICS]
        if unknown:
            raise ValueError(f"Unknown mechanic id(s): {', '.join(unknown)}.")
        setup = StorySetup(preset=preset, mechanics=tuple(mechanics))
        story = await self._open_story_for_write(user_id, story_name)
        await story.write_setup(setup=setup)
        return setup

    async def write_model(self, user_id: str, story_name: str, *, model_name: str) -> str:
        """Set the model remembered for a story."""
        cleaned = model_name.strip()
        validate_model_name(cleaned)
        story = await self._open_story_for_write(user_id, story_name)
        await story.write_model_name(model_name=cleaned)
        return cleaned

    async def truncate_turns(self, user_id: str, story_name: str, *, keep_turns: int) -> TruncateResult:
        """Keep the first ``keep_turns`` turns of conversation history (0 clears history)."""
        if keep_turns < 0:
            raise ValueError("keep_turns must be non-negative.")
        story = await self._open_story_for_write(user_id, story_name)
        turns = parse_turns(await story.read_message_history())
        kept = turns[:keep_turns]
        messages = [message for turn in kept for message in turn.raw_messages]
        await story.write_message_history(message_history=messages)
        return TruncateResult(previous_turns=len(turns), kept_turns=len(kept))

    async def archive_history(self, user_id: str, story_name: str) -> str:
        """Move a story's conversation history aside (useful for recovering corrupted history) and return where it went."""
        story = await self._open_story_for_write(user_id, story_name)
        return await story.archive_message_history()

    async def _workspace_for(self, user_id: str) -> Workspace:
        known = await self._workspaces.list_users()
        if user_id not in known:
            raise LookupError(f"There is no user {user_id!r}.")
        return self._workspaces.workspace_for(user_id)

    async def _open_story(self, user_id: str, story_name: str) -> Story:
        workspace = await self._workspace_for(user_id)
        return await workspace.open_story(name=story_name)

    async def _open_story_for_write(self, user_id: str, story_name: str) -> Story:
        if self._is_room_open is not None and self._is_room_open(user_id, story_name):
            raise RuntimeError(f"Story {story_name!r} for {user_id!r} currently has an active room open; wait until it closes before mutating.")
        return await self._open_story(user_id, story_name)

    async def _read_turns(self, user_id: str, story_name: str) -> list[ParsedTurn]:
        story = await self._open_story(user_id, story_name)
        setup: StorySetup | None
        try:
            setup = await story.read_setup()
        except StorySetupError:
            setup = None
        history = await story.read_message_history()
        return parse_turns(history, is_sealed=_sealed_predicate(setup))

    async def _summarize_story(self, story: Story) -> StorySummary:
        warnings: list[str] = []
        setup = await _safe_read(story.read_setup, StorySetupError, warnings, "setup")
        model = await story.read_model_name()
        script = await story.read_script()
        lore = await story.list_lore()
        agenda = await _safe_read(story.read_agenda, AgendaError, warnings, "agenda") or ()
        clocks = await _safe_read(story.read_clocks, ClockError, warnings, "clocks") or ()
        rolls = await _safe_read(story.read_rolls, RollLogError, warnings, "rolls") or ()
        reactions = await _safe_read(story.read_reactions, ReactionLogError, warnings, "reactions") or ()
        turns = await _read_turns_safe(story, setup, warnings)
        return StorySummary(
            name=story.name,
            preset=setup.preset if setup is not None else None,
            mechanics=list(setup.mechanics) if setup is not None else [],
            model=model,
            turn_count=len(turns),
            script_paragraphs=len(paragraphs(script)),
            lore_count=len(lore),
            sealed_lore_count=sum(1 for entry in lore if entry.sealed),
            agenda_count=len(agenda),
            clock_count=len(clocks),
            reaction_count=len(reactions),
            roll_count=len(rolls),
            warnings=warnings,
        )


def _lore_index_entry(entry: LoreFile) -> LoreIndexEntry:
    return LoreIndexEntry(filename=entry.filename, summary=entry.summary, keywords=entry.keywords, sealed=entry.sealed)


def _sealed_predicate(setup: StorySetup | None) -> SealedPredicate:
    mechanic_ids = setup.mechanics if setup is not None else StorySetup().mechanics
    mechanics: list[Mechanic] = [MECHANICS.get(mechanic_id) for mechanic_id in mechanic_ids if mechanic_id in MECHANICS]

    def is_sealed(tool_name: str, arguments: Mapping[str, object]) -> bool:
        return tool_call_is_sealed(tool_name, arguments, mechanics)

    return is_sealed


async def _safe_read[T](reader: Callable[[], Awaitable[T]], error_type: type[Exception], warnings: list[str], label: str) -> T | None:
    try:
        return await reader()
    except error_type as error:
        warnings.append(f"{label}: {error}")
        return None


async def _read_turns_safe(story: Story, setup: StorySetup | None, warnings: list[str]) -> list[ParsedTurn]:
    history = await _safe_read(story.read_message_history, ConversationHistoryError, warnings, "history")
    if history is None:
        return []
    return parse_turns(history, is_sealed=_sealed_predicate(setup))


def _preview(text: str) -> str:
    compact = " ".join(text.split())
    if len(compact) <= PREVIEW_CHARS:
        return compact
    return f"{compact[: PREVIEW_CHARS - 1]}…"


def _match_snippet(text: str, needle_lower: str) -> str:
    index = text.lower().find(needle_lower)
    if index < 0:
        return _preview(text)
    start = max(0, index - SEARCH_SNIPPET_RADIUS)
    end = min(len(text), index + len(needle_lower) + SEARCH_SNIPPET_RADIUS)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"
