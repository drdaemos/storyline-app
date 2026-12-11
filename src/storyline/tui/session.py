"""Interactive terminal interface for the writing agent."""

import sys
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass

import pydantic_ai
from textual.app import App, ComposeResult
from textual.worker import Worker

from storyline.agent import DEFAULT_MODEL_NAME, ModelCatalog, ModelNameError, create_writer_agent, filter_model_entries, validate_model_name
from storyline.presets import DEFAULT_PRESET_ID, PresetError, setup_for
from storyline.registry import MECHANICS
from storyline.room import (
    ActivityChanged,
    AgendaChanged,
    ClocksChanged,
    ConversationReplaced,
    DraftRestored,
    ModelChanged,
    Notice,
    Operation,
    QueueChanged,
    ReplyDelta,
    ReplyFinished,
    ReplyStarted,
    ReviewModelChanged,
    RoomBusyError,
    RoomEvent,
    StoryFilesChanged,
    StoryRoom,
    ToolCallFinished,
    ToolCallStarted,
    TurnFinished,
    UserMessageAdded,
)
from storyline.tui.agenda_panel import AgendaPanel
from storyline.tui.message_log import AgentReply, MessageLog
from storyline.tui.models import MessageKind, PromptCommand, TuiConfig, TuiState
from storyline.tui.prompt import PromptBlock
from storyline.tui.status_line import StatusLine
from storyline.workspace import ReactionKind, Story, StoryLibrary, StorySelectionError, StorySetupError, Workspace, WorkspaceEditError
from storyline.workspace.file_story import SEALED_DIRNAME

if sys.platform == "win32":
    from storyline.tui.windows_input import ModifierAwareWindowsDriver

# Pydantic AI's first-run banner writes to the terminal Textual is drawing on.
pydantic_ai.BANNER_ENABLED = False

THINKING_STATUS = "Thinking…"
WRITING_STATUS = "Writing…"
INTERRUPTED_NOTICE = "Interrupted."
BUSY_NOTICE = "The agent is working · wait or press esc first."
REACTION_WORDS: Mapping[str, ReactionKind] = {"liked": "liked", "like": "liked", "+": "liked", "flat": "flat", "meh": "flat", "-": "flat"}
"""What /react takes, and the reaction each word means."""
STORY_HINT = "/story <name> opens a story · /new <name> [--as <kind>] creates one · /presets lists the kinds"
SEALED_WARNING = "Spoilers ahead: sealed files hold what the writer keeps from you on purpose."
NEW_USAGE = "Name the story: /new <name> [--as <preset id>]"


@dataclass(frozen=True)
class SlashCommand(PromptCommand):
    """A prompt command together with the handler that receives its argument."""

    run: Callable[[str], Awaitable[None]]


class StorylineTui(App[None]):
    """A streamed chat interface with slash commands, interruption and steering.

    It offers each room operation as a slash command or a key (``OPERATION_BINDINGS``) and draws each room event with
    one handler (``EVENT_HANDLERS``); ``tests/test_tui_parity.py`` fails when either misses one.
    """

    CSS = """
    StorylineTui, Screen { background: ansi_default; }
    """
    BINDINGS = [("ctrl+c", "quit", "Quit"), ("escape", "interrupt_or_clear", "Interrupt or clear")]
    ENABLE_COMMAND_PALETTE = False

    OPERATION_BINDINGS: Mapping[Operation, str] = {
        Operation.LIST_STORIES: "/stories",
        Operation.CREATE_STORY: "/new",
        Operation.OPEN_STORY: "/story",
        Operation.SEND_PROMPT: "enter",
        Operation.INTERRUPT: "escape",
        Operation.SET_MODEL: "/model",
        Operation.SET_REVIEW_MODEL: "/review-model",
        Operation.LIST_MODELS: "/models",
        Operation.UNDO_LAST_TURN: "/undo",
        Operation.CLEAR_CONVERSATION: "/clear",
        Operation.READ_SCRIPT: "/script",
        Operation.LIST_PRESETS: "/presets",
        Operation.LIST_LORE: "/lore",
        Operation.READ_LORE: "/lore",
        Operation.REACT: "/react",
    }
    """How the terminal offers each operation: a slash command, or a key."""

    EVENT_HANDLERS: Mapping[type, str] = {
        UserMessageAdded: "_show_user_message",
        ReplyStarted: "_show_reply_started",
        ReplyDelta: "_show_reply_delta",
        ReplyFinished: "_show_reply_finished",
        ToolCallStarted: "_show_tool_call_started",
        ToolCallFinished: "_show_tool_call_finished",
        ActivityChanged: "_show_activity",
        QueueChanged: "_show_queue",
        AgendaChanged: "_show_agenda",
        ClocksChanged: "_show_clocks",
        StoryFilesChanged: "_show_story_files_changed",
        TurnFinished: "_show_turn_finished",
        ConversationReplaced: "_show_conversation_replaced",
        DraftRestored: "_show_draft",
        ModelChanged: "_show_model_changed",
        ReviewModelChanged: "_show_review_model_changed",
        Notice: "_show_notice",
    }
    """The method that draws each kind of room event."""

    def __init__(self, config: TuiConfig) -> None:
        # Native ANSI colors let the terminal's own (possibly transparent) background show through.
        super().__init__(ansi_color=True)
        self._config = config
        self._state = TuiState(default_model_name=config.initial_model_name)
        self._replies: dict[str, AgentReply] = {}
        self._activity = ""
        self._stop_listening: Callable[[], None] | None = None
        self._model_catalog = config.model_catalog or ModelCatalog(default_model_name=config.initial_model_name)
        self._commands = {
            command.name: command
            for command in (
                SlashCommand(name="/help", description="List commands and keys", run=self._help_command),
                SlashCommand(name="/model", description="Show or set the active model", run=self._model_command),
                SlashCommand(
                    name="/review-model",
                    description="Show or set the reviewer model (/review-model default resets to the story model)",
                    run=self._review_model_command,
                ),
                SlashCommand(name="/models", description="List models from the configured provider; /models <query> filters them", run=self._models_command),
                SlashCommand(name="/stories", description="List the stories in the workspace", run=self._stories_command),
                SlashCommand(name="/story", description="Show or switch the active story", run=self._story_command),
                SlashCommand(name="/presets", description="List the kinds of story /new --as can create", run=self._presets_command),
                SlashCommand(name="/new", description="Create a story and switch to it; /new <name> --as <preset id> picks the kind", run=self._new_command),
                SlashCommand(name="/script", description="Show the story text", run=self._script_command),
                SlashCommand(name="/lore", description="List lore files, or show one with /lore <file>", run=self._lore_command),
                SlashCommand(name="/sealed", description="Peek at sealed lore (spoilers): /sealed [file]", run=self._sealed_command),
                SlashCommand(name="/react", description="Tell the writer how its latest turn landed: /react liked, or /react flat", run=self._react_command),
                SlashCommand(name="/undo", description="Remove the last exchange and put your message back to edit", run=self._undo_command),
                SlashCommand(name="/clear", description="Start a new conversation", run=self._clear_command),
                SlashCommand(name="/quit", description="Exit Storyline", run=self._quit_command),
            )
        }

    def compose(self) -> ComposeResult:
        yield AgendaPanel(id="agenda")
        yield MessageLog(id="messages")
        yield PromptBlock(commands=tuple(self._commands.values()))
        yield StatusLine(id="footer")

    async def on_mount(self) -> None:
        self._prompt.placeholder = self._prompt_placeholder()
        self._refresh_status()
        self._prompt.focus_input()
        await self._open_initial_story()

    async def on_prompt_block_submitted(self, message: PromptBlock.Submitted) -> None:
        text = message.value
        if not text:
            return
        if text.startswith("/"):
            self._prompt.clear()
            await self._run_command(text)
            return
        room = await self._require_room()
        if room is None:
            return
        self._prompt.clear()
        await room.send_prompt(text)

    def on_prompt_block_changed(self, _: PromptBlock.Changed) -> None:
        self._refresh_status()

    def on_message_log_reached_bottom(self, _: MessageLog.ReachedBottom) -> None:
        self._status.has_unseen_messages = False

    def on_message_log_new_messages(self, _: MessageLog.NewMessages) -> None:
        self._status.has_unseen_messages = True

    def action_interrupt_or_clear(self) -> None:
        """Stop the running agent turn, or clear the prompt when the agent is idle."""
        if self._state.room is not None and self._state.room.busy:
            self._state.room.interrupt()
        else:
            self._prompt.clear()
            self._prompt.focus_input()

    @property
    def _busy(self) -> bool:
        return self._state.room is not None and self._state.room.busy

    # Slash commands

    async def _run_command(self, text: str) -> None:
        parts = text.split(maxsplit=1)
        name = parts[0].casefold()
        argument = parts[1].strip() if len(parts) > 1 else ""
        command = self._commands.get(name)
        if command is None:
            await self._message_log.add_message(MessageKind.ERROR, f"Unknown command: {parts[0]} · /help lists commands")
            return
        await command.run(argument)

    async def _help_command(self, _: str) -> None:
        width = max(len(name) for name in self._commands)
        lines = [f"{command.name:<{width}}  {command.description}" for command in self._commands.values()]
        lines += [
            "",
            "enter        send; while the agent works, queue a message it reads at its next step",
            "shift+enter  new line (ctrl+j in terminals without shift+enter)",
            "esc          interrupt the agent, or clear the prompt",
            "tab          complete a command · ctrl+c quit",
        ]
        await self._message_log.add_message(MessageKind.SYSTEM, "\n".join(lines))

    async def _model_command(self, argument: str) -> None:
        if not argument:
            await self._message_log.add_message(MessageKind.SYSTEM, f"Active model: {self._state.model_name}")
        else:
            try:
                validate_model_name(argument)
            except ModelNameError as error:
                await self._message_log.add_message(MessageKind.ERROR, str(error))
                return
            if self._state.room is not None:
                await self._state.room.set_model(argument)
            else:
                self._state.default_model_name = argument
                await self._show_model_changed(ModelChanged(model_name=argument))

    async def _review_model_command(self, argument: str) -> None:
        room = await self._require_room()
        if room is None:
            return
        if not argument:
            current = room.review_model_name
            label = current if current is not None else f"default ({room.model_name})"
            await self._message_log.add_message(MessageKind.SYSTEM, f"Reviewer model: {label}")
            return
        target = None if argument.casefold() in {"default", "reset", "none"} else argument
        if target is not None:
            try:
                validate_model_name(target)
            except ModelNameError as error:
                await self._message_log.add_message(MessageKind.ERROR, str(error))
                return
        await room.set_review_model(target)

    async def _models_command(self, argument: str) -> None:
        result = await self._model_catalog.list_models()
        if result.error and not result.models:
            await self._message_log.add_message(MessageKind.ERROR, result.error)
            return
        matched = filter_model_entries(result.models, argument)
        if not matched:
            query_note = f" matching {argument!r}" if argument else ""
            await self._message_log.add_message(MessageKind.SYSTEM, f"No models found{query_note} from {result.provider}.")
            return
        active = self._state.model_name
        shown = matched[:40]
        lines = [f"{'*' if entry.id == active else ' '} {entry.id}  {entry.label}" if entry.label != entry.id else f"{'*' if entry.id == active else ' '} {entry.id}" for entry in shown]
        footer = [f"… and {len(matched) - len(shown)} more · /models <query> filters them"] if len(matched) > len(shown) else []
        footer.append("/model <name> switches the active model")
        await self._message_log.add_message(MessageKind.SYSTEM, "\n".join([*lines, "", *footer]))

    async def _stories_command(self, _: str) -> None:
        await self._message_log.add_message(MessageKind.SYSTEM, await self._story_list())

    async def _story_command(self, argument: str) -> None:
        story = self._state.story
        if not argument:
            await self._message_log.add_message(
                MessageKind.SYSTEM,
                f"Active story: {story.name}" if story is not None else f"No story is open · {STORY_HINT}",
            )
            return
        if story is not None and story.name == argument:
            await self._message_log.add_message(MessageKind.SYSTEM, f"Already working on {argument}.")
            return
        if await self._refuse_while_busy():
            return
        try:
            opened = await self._config.library.switch(name=argument)
        except StorySelectionError as error:
            await self._message_log.add_message(MessageKind.ERROR, f"{error} · /stories lists stories")
            return
        if await self._activate(opened):
            await self._message_log.add_message(MessageKind.SYSTEM, f"Switched to {opened.name}.")

    async def _presets_command(self, _: str) -> None:
        lines = [f"{preset.id}{' (default)' if preset.id == DEFAULT_PRESET_ID else ''}  {preset.title} · {preset.description}" for preset in self._config.presets.summaries()]
        await self._message_log.add_message(MessageKind.SYSTEM, "\n".join([*lines, "", "/new <name> --as <preset id> creates a story of that kind"]))

    async def _new_command(self, argument: str) -> None:
        parsed = _parse_new_argument(argument)
        if parsed is None:
            await self._message_log.add_message(MessageKind.ERROR, NEW_USAGE)
            return
        name, preset_id = parsed
        try:
            setup = setup_for(self._config.presets.get(preset_id), MECHANICS)
        except PresetError as error:
            await self._message_log.add_message(MessageKind.ERROR, f"{error} · /presets lists the kinds")
            return
        if await self._refuse_while_busy():
            return
        try:
            created = await self._config.library.create(name=name, setup=setup)
        except StorySelectionError as error:
            await self._message_log.add_message(MessageKind.ERROR, str(error))
            return
        if await self._activate(created):
            await self._message_log.add_message(MessageKind.SYSTEM, f"Created {created.name}.")

    async def _script_command(self, _: str) -> None:
        room = await self._require_room()
        if room is None:
            return
        script = await room.read_script()
        body = f"script.md · {len(script)} characters\n\n{script}" if script else "script.md is empty."
        await self._message_log.add_message(MessageKind.SYSTEM, body)

    async def _lore_command(self, argument: str) -> None:
        room = await self._require_room()
        if room is None:
            return
        if argument:
            if _is_sealed_filename(argument):
                await self._message_log.add_message(MessageKind.SYSTEM, f"{argument} is sealed · /sealed {argument.removeprefix(f'{SEALED_DIRNAME}/')} peeks at it.")
                return
            try:
                text = await room.read_lore(argument)
            except WorkspaceEditError as error:
                await self._message_log.add_message(MessageKind.ERROR, str(error))
                return
            await self._message_log.add_message(MessageKind.SYSTEM, f"{argument} · {len(text)} characters\n\n{text}")
            return
        files = await room.list_lore()
        lines = [f"{lore.filename}  {lore.summary or '(missing summary)'}" for lore in files if not lore.sealed]
        sealed_count = sum(lore.sealed for lore in files)
        if sealed_count:
            lines += ["", f"{sealed_count} sealed lore {'file is' if sealed_count == 1 else 'files are'} hidden · /sealed peeks at them (spoilers)."]
        await self._message_log.add_message(MessageKind.SYSTEM, "\n".join(lines).strip("\n") or "No lore files.")

    async def _sealed_command(self, argument: str) -> None:
        room = await self._require_room()
        if room is None:
            return
        sealed = [lore for lore in await room.list_lore() if lore.sealed]
        if not sealed:
            await self._message_log.add_message(MessageKind.SYSTEM, "No sealed lore in this story.")
            return
        if not argument:
            lines = [f"{lore.filename}  {lore.summary or '(missing summary)'}" for lore in sealed]
            await self._message_log.add_message(MessageKind.SYSTEM, "\n".join([SEALED_WARNING, "", *lines]))
            return
        filename = _sealed_filename(argument)
        if filename not in {lore.filename for lore in sealed}:
            await self._message_log.add_message(MessageKind.ERROR, f"No sealed file named {argument!r} · /sealed lists them")
            return
        try:
            text = await room.read_lore(filename)
        except WorkspaceEditError as error:
            await self._message_log.add_message(MessageKind.ERROR, str(error))
            return
        await self._message_log.add_message(MessageKind.SYSTEM, f"{SEALED_WARNING}\n\n{filename} · {len(text)} characters\n\n{text}")

    async def _clear_command(self, _: str) -> None:
        room = await self._require_room()
        if room is None:
            return
        try:
            await room.clear_conversation()
        except RoomBusyError:
            await self._message_log.add_message(MessageKind.ERROR, BUSY_NOTICE)
            return
        await self._message_log.add_message(MessageKind.SYSTEM, "Started a new conversation. Story and lore are unchanged.")

    async def _undo_command(self, _: str) -> None:
        room = await self._require_room()
        if room is None:
            return
        try:
            undone = await room.undo_last_turn()
        except RoomBusyError:
            await self._message_log.add_message(MessageKind.ERROR, BUSY_NOTICE)
            return
        if undone:
            await self._message_log.add_message(MessageKind.SYSTEM, "Removed the last exchange; your message is back in the input. Story files are unchanged.")
        else:
            await self._message_log.add_message(MessageKind.SYSTEM, "Nothing to undo.")

    async def _react_command(self, argument: str) -> None:
        room = await self._require_room()
        if room is None:
            return
        reaction = REACTION_WORDS.get(argument.strip().lower())
        if reaction is None:
            await self._message_log.add_message(MessageKind.ERROR, "Use /react liked, or /react flat.")
            return
        await room.react(reaction)

    async def _quit_command(self, _: str) -> None:
        self.exit()

    async def _refuse_while_busy(self) -> bool:
        if self._busy:
            await self._message_log.add_message(MessageKind.ERROR, BUSY_NOTICE)
        return self._busy

    # Stories

    async def _open_initial_story(self) -> None:
        try:
            story = await self._config.library.open_initial(requested=self._config.requested_story)
        except StorySelectionError as error:
            await self._message_log.add_message(MessageKind.ERROR, str(error))
            story = None
        if story is None or not await self._activate(story):
            await self._message_log.add_message(MessageKind.SYSTEM, f"Choose a story to work on.\n\n{await self._story_list()}")

    async def _activate(self, story: Story) -> bool:
        """Make ``story`` the active one and show its own conversation; say why and return False when it cannot be opened."""
        try:
            room = await StoryRoom.open(
                story=story, agent=self._config.agent, default_model_name=self._state.model_name, spawn=self._run_as_worker, presets=self._config.presets
            )
        except StorySetupError as error:
            await self._message_log.add_message(MessageKind.ERROR, f"Cannot open {story.name}: {error}")
            return False
        if self._stop_listening is not None:
            self._stop_listening()
        self._stop_listening = room.add_listener(self._show_event)
        self._state.room = room
        self._prompt.placeholder = self._prompt_placeholder()
        await self._message_log.clear()
        self._replies.clear()
        snapshot = room.snapshot()
        archived = snapshot.archived_conversation
        if archived is not None:
            await self._message_log.add_message(MessageKind.ERROR, f"{archived.reason}\nMoved it to {archived.archive_name} and started a new conversation.")
        else:
            await self._message_log.show_transcript(snapshot.entries, hidden_count=snapshot.hidden_entries)
        await self._agenda_panel.show_items(snapshot.agenda)
        await self._agenda_panel.show_clocks(snapshot.clocks, snapshot.hidden_clocks)
        if snapshot.agenda_error is not None:
            await self._message_log.add_message(MessageKind.ERROR, snapshot.agenda_error)
        if snapshot.model_from_story:
            await self._message_log.add_message(MessageKind.SYSTEM, f"Using {snapshot.model_name}, the model last used with {snapshot.story}.")
        return True

    def _run_as_worker(self, turns: Coroutine[None, None, None]) -> Worker[None]:
        """Run the room's turns as a worker, which ties them to the app and lets tests wait for them."""
        return self.run_worker(turns, group="agent", exclusive=False)

    async def _require_room(self) -> StoryRoom | None:
        """Return the active story's room, or explain how to open a story."""
        if self._state.room is None:
            await self._message_log.add_message(MessageKind.ERROR, f"No story is open · {STORY_HINT}")
        return self._state.room

    async def _story_list(self) -> str:
        names = await self._config.library.list_stories()
        if not names:
            return "This workspace has no stories yet · /new <name> creates one"
        active = self._state.story.name if self._state.story is not None else None
        lines = [f"{'*' if name == active else ' '} {name}" for name in names]
        return "\n".join([*lines, "", STORY_HINT])

    # Room events

    async def _show_event(self, event: RoomEvent) -> None:
        await getattr(self, self.EVENT_HANDLERS[type(event)])(event)

    async def _show_user_message(self, event: UserMessageAdded) -> None:
        await self._message_log.add_message(MessageKind.USER, event.text)

    async def _show_reply_started(self, event: ReplyStarted) -> None:
        self._replies[event.reply_id] = await self._message_log.add_reply()

    async def _show_reply_delta(self, event: ReplyDelta) -> None:
        reply = self._replies.get(event.reply_id)
        if reply is not None:
            await self._message_log.append_to_reply(reply, event.text)

    async def _show_reply_finished(self, event: ReplyFinished) -> None:
        reply = self._replies.pop(event.reply_id, None)
        if reply is not None:
            await reply.finish()

    async def _show_tool_call_started(self, event: ToolCallStarted) -> None:
        await self._message_log.add_tool_call(tool_call_id=event.tool_call_id, tool_name=event.tool_name, arguments=event.arguments, sealed=event.sealed)

    async def _show_tool_call_finished(self, event: ToolCallFinished) -> None:
        self._message_log.complete_tool_call(tool_call_id=event.tool_call_id, result=event.result, outcome=event.outcome, sealed=event.sealed)

    async def _show_activity(self, event: ActivityChanged) -> None:
        match event.activity:
            case "thinking":
                self._set_activity(THINKING_STATUS)
            case "writing":
                self._set_activity(WRITING_STATUS)
            case "using_tool":
                self._set_activity(f"Using {event.tool_name}…")
            case "idle":
                self._set_activity("")

    async def _show_queue(self, event: QueueChanged) -> None:
        self._prompt.show_queued(event.prompts)

    async def _show_agenda(self, event: AgendaChanged) -> None:
        await self._agenda_panel.show_items(event.items)

    async def _show_clocks(self, event: ClocksChanged) -> None:
        await self._agenda_panel.show_clocks(event.clocks, event.hidden)

    async def _show_story_files_changed(self, _: StoryFilesChanged) -> None:
        """Do nothing: the terminal shows the script and lore only when asked with /script and /lore."""

    async def _show_turn_finished(self, event: TurnFinished) -> None:
        if event.outcome == "interrupted":
            await self._message_log.add_message(MessageKind.SYSTEM, INTERRUPTED_NOTICE)
        elif event.error is not None:
            await self._message_log.add_message(MessageKind.ERROR, event.error)

    async def _show_conversation_replaced(self, event: ConversationReplaced) -> None:
        await self._message_log.clear()
        self._replies.clear()
        await self._message_log.show_transcript(event.entries, hidden_count=event.hidden_entries)

    async def _show_draft(self, event: DraftRestored) -> None:
        self._prompt.value = "\n\n".join(part for part in (event.text, self._prompt.value) if part)
        self._prompt.focus_input()

    async def _show_model_changed(self, event: ModelChanged) -> None:
        self._prompt.placeholder = self._prompt_placeholder()
        note = " (from the next turn)" if self._busy else ""
        await self._message_log.add_message(MessageKind.SYSTEM, f"Model set to: {event.model_name}{note}")

    async def _show_review_model_changed(self, event: ReviewModelChanged) -> None:
        note = " (from the next turn)" if self._busy else ""
        if event.model_name is None:
            await self._message_log.add_message(MessageKind.SYSTEM, f"Reviewer model reset to story default ({self._state.model_name}){note}")
        else:
            await self._message_log.add_message(MessageKind.SYSTEM, f"Reviewer model set to: {event.model_name}{note}")

    async def _show_notice(self, event: Notice) -> None:
        await self._message_log.add_message(MessageKind.ERROR if event.level == "error" else MessageKind.SYSTEM, event.text)

    # Presentation helpers

    def _set_activity(self, activity: str) -> None:
        self._activity = activity
        self._message_log.show_activity(activity)
        self._refresh_status()

    def _refresh_status(self) -> None:
        if self._activity:
            self._status.text = f"{self._activity} · enter to queue a message · esc to interrupt"
        else:
            self._status.text = _key_hints(self._prompt.value)

    @property
    def _message_log(self) -> MessageLog:
        return self.query_one(MessageLog)

    @property
    def _agenda_panel(self) -> AgendaPanel:
        return self.query_one(AgendaPanel)

    @property
    def _prompt(self) -> PromptBlock:
        return self.query_one(PromptBlock)

    @property
    def _status(self) -> StatusLine:
        return self.query_one(StatusLine)

    def _prompt_placeholder(self) -> str:
        story_name = self._state.story.name if self._state.story is not None else "no story"
        room = self._state.room
        preset_id = room.snapshot().preset if room is not None else DEFAULT_PRESET_ID
        kind = "" if preset_id == DEFAULT_PRESET_ID else f" · {preset_id}"
        return f"> [{story_name}{kind} · {self._state.model_name}]"


def _parse_new_argument(argument: str) -> tuple[str, str] | None:
    """Parse ``<name> [--as <preset>]`` or ``--as <preset> <name>``; return None on malformed flags or empty name."""
    stripped = argument.strip()
    if not stripped:
        return None
    tokens = stripped.split()
    as_indices = [index for index, token in enumerate(tokens) if token == "--as"]
    if not as_indices:
        return stripped, DEFAULT_PRESET_ID
    if len(as_indices) > 1:
        return None
    flag = as_indices[0]
    if flag + 1 >= len(tokens):
        return None
    preset_id = tokens[flag + 1]
    if flag == 0:
        name = " ".join(tokens[2:]).strip()
    elif flag + 2 == len(tokens):
        name = " ".join(tokens[:flag]).strip()
    else:
        return None
    return (name, preset_id) if name else None


def _is_sealed_filename(argument: str) -> bool:
    return argument.replace("\\", "/").startswith(f"{SEALED_DIRNAME}/")


def _sealed_filename(argument: str) -> str:
    """Normalise ``vera``, ``vera.md`` and ``sealed/vera.md`` to ``sealed/vera.md``."""
    name = argument.replace("\\", "/").removeprefix(f"{SEALED_DIRNAME}/")
    return f"{SEALED_DIRNAME}/{name if name.endswith('.md') else f'{name}.md'}"


def _key_hints(prompt: str) -> str:
    if prompt.startswith("/"):
        return "tab to complete · enter to run · esc to clear"
    if prompt:
        return "enter to send · shift+enter for a new line · esc to clear"
    return "enter to send · /help for commands · ctrl+c to quit"


def run_interactive_session(*, workspace: Workspace, story_name: str | None = None, model_name: str = DEFAULT_MODEL_NAME) -> None:
    """Run the interactive terminal UI until the user quits."""
    config = TuiConfig(
        library=StoryLibrary(workspace),
        agent=create_writer_agent(model_name=model_name),
        initial_model_name=model_name,
        requested_story=story_name,
    )
    app = StorylineTui(config)
    if sys.platform == "win32":
        app.driver_class = ModifierAwareWindowsDriver
    app.run()
