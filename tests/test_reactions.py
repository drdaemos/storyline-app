"""Tests for reactions: the user's quick verdict on the writer's latest turn, kept in the story and shown to the writer."""

from datetime import UTC, datetime

import pytest

from storyline.agent import create_writer_agent, turn_prompt
from storyline.registry import MECHANICS
from storyline.room import Notice, RoomEvent, StoryRoom
from storyline.tui.models import MessageKind
from storyline.tui.session import StorylineTui
from storyline.workspace import Reaction
from storyline.workspace.file_story import REACTIONS_FILENAME, FileStory
from storyline.workspace.reactions import REACTION_LOG_LIMIT, SNAPSHOT_REACTIONS
from tests.test_tui import STORY_NAME, _bodies, _build_app, _submit
from tests.web_support import http_client, local_app

DEFAULT_MODEL = "openrouter:example/model"


def _reaction(kind: str = "liked", at_paragraph: int = 3) -> Reaction:
    return Reaction.model_validate({"reaction": kind, "at_paragraph": at_paragraph, "at": datetime(2026, 12, 7, 12, 0, tzinfo=UTC)})


async def _room(story: FileStory) -> tuple[StoryRoom, list[RoomEvent]]:
    events: list[RoomEvent] = []
    room = await StoryRoom.open(story=story, agent=create_writer_agent(), default_model_name=DEFAULT_MODEL)

    async def listen(event: RoomEvent) -> None:
        events.append(event)

    room.add_listener(listen)
    return room, events


async def _snapshot(story: FileStory) -> str:
    return str((await turn_prompt(story, "Go.", registry=MECHANICS))[0])


# The room


@pytest.mark.asyncio
async def test_a_reaction_is_kept_with_where_the_story_stood_and_acknowledged(tmp_path) -> None:
    story = FileStory(tmp_path)
    await story.append_script(text="One.\n\nTwo.")
    room, events = await _room(story)

    await room.react("flat")

    [reaction] = await story.read_reactions()
    assert (reaction.reaction, reaction.at_paragraph) == ("flat", 2)
    [notice] = [event for event in events if isinstance(event, Notice)]
    assert notice.level == "info" and "flat" in notice.text


@pytest.mark.asyncio
async def test_reactions_are_kept_newest_first_up_to_the_limit(tmp_path) -> None:
    story = FileStory(tmp_path)
    for paragraph in range(REACTION_LOG_LIMIT + 3):
        await story.record_reaction(reaction=_reaction(at_paragraph=paragraph))

    log = await story.read_reactions()

    assert len(log) == REACTION_LOG_LIMIT
    assert log[0].at_paragraph == REACTION_LOG_LIMIT + 2


@pytest.mark.asyncio
async def test_an_unreadable_reaction_log_gives_an_error_notice_and_is_left_alone(tmp_path) -> None:
    (tmp_path / REACTIONS_FILENAME).write_text("not json", encoding="utf-8")
    room, events = await _room(FileStory(tmp_path))

    await room.react("liked")

    [notice] = [event for event in events if isinstance(event, Notice)]
    assert notice.level == "error" and REACTIONS_FILENAME in notice.text
    assert (tmp_path / REACTIONS_FILENAME).read_text(encoding="utf-8") == "not json"


# What the writer sees


@pytest.mark.asyncio
async def test_the_writer_sees_the_newest_reactions_and_where_the_story_stood(tmp_path) -> None:
    story = FileStory(tmp_path)
    await story.append_script(text="One.\n\nTwo.\n\nThree.")
    for paragraph in range(SNAPSHOT_REACTIONS + 2):
        await story.record_reaction(reaction=_reaction("flat" if paragraph == 0 else "liked", at_paragraph=paragraph))

    snapshot = await _snapshot(story)

    lines = [line for line in snapshot.splitlines() if "your turn that left the script" in line]
    assert len(lines) == SNAPSHOT_REACTIONS
    assert "liked" in lines[0] and f"¶{SNAPSHOT_REACTIONS + 1}" in lines[0]
    assert "now has 3 paragraphs" in snapshot


@pytest.mark.asyncio
async def test_a_story_without_reactions_shows_none_and_an_unreadable_log_is_named(tmp_path) -> None:
    story = FileStory(tmp_path)

    assert "Reactions from the user" not in await _snapshot(story)

    (tmp_path / REACTIONS_FILENAME).write_text("not json", encoding="utf-8")
    assert REACTIONS_FILENAME in await _snapshot(story)


# The interfaces


@pytest.mark.asyncio
async def test_the_web_takes_a_reaction_and_refuses_an_unknown_one(tmp_path) -> None:
    async with http_client(local_app(tmp_path)) as client:
        await client.post("/api/stories", json={"name": "harbor"})
        taken = await client.post("/api/stories/harbor/reactions", json={"reaction": "liked"})
        refused = await client.post("/api/stories/harbor/reactions", json={"reaction": "great"})

    assert taken.status_code == 202
    assert refused.status_code in {400, 422}
    [reaction] = await FileStory(tmp_path / "workspace" / "harbor").read_reactions()
    assert reaction.reaction == "liked"


@pytest.mark.asyncio
async def test_the_terminal_reacts_with_a_command_and_explains_a_word_it_does_not_know(tmp_path) -> None:
    app: StorylineTui = _build_app(tmp_path)

    async with app.run_test() as pilot:
        await _submit(pilot, app, "/react liked")
        await _submit(pilot, app, "/react great")

        assert any("landed" in body for body in _bodies(app, MessageKind.SYSTEM))
        assert "/react liked" in _bodies(app, MessageKind.ERROR)[-1]

    [reaction] = await FileStory(tmp_path / STORY_NAME).read_reactions()
    assert reaction.reaction == "liked"
