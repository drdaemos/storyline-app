"""Tests for the user's taste profile: shared by every story in a workspace, kept short, and shown to the writer each turn."""

import pytest

from storyline.agent import TurnOutcome, turn_prompt
from storyline.registry import MECHANICS
from storyline.workspace import TasteProfileError
from storyline.workspace.file_story import FileStory
from storyline.workspace.file_workspace import FileWorkspace
from storyline.workspace.taste import TASTE_CHARACTERS, TASTE_FILENAME
from tests.mechanics_support import run_turn, writer_calling

PROFILE = "## Pulls them in\n- Crews who owe each other money.\n\n## Loses them\n- Menus of options."


async def _snapshot(story: FileStory) -> str:
    return str((await turn_prompt(story, "Go.", registry=MECHANICS))[0])


@pytest.mark.asyncio
async def test_every_story_in_a_workspace_shares_one_profile(tmp_path) -> None:
    workspace = FileWorkspace(root=tmp_path)
    first = await workspace.create_story(name="harbor")
    await workspace.create_story(name="mill")

    await first.write_taste(content=PROFILE)

    assert await (await workspace.open_story(name="mill")).read_taste() == f"{PROFILE}\n"
    assert (tmp_path / TASTE_FILENAME).is_file()
    assert await workspace.list_stories() == ("harbor", "mill")


@pytest.mark.asyncio
async def test_a_profile_not_written_yet_is_empty(tmp_path) -> None:
    story = await FileWorkspace(root=tmp_path).create_story(name="harbor")

    assert await story.read_taste() == ""
    assert "taste.md" in await _snapshot(story) and "empty" in await _snapshot(story)


@pytest.mark.asyncio
async def test_the_snapshot_carries_the_profile_for_the_writer(tmp_path) -> None:
    story = await FileWorkspace(root=tmp_path).create_story(name="harbor")
    await story.write_taste(content=PROFILE)

    assert "Crews who owe each other money." in await _snapshot(story)


@pytest.mark.asyncio
async def test_a_story_outside_a_workspace_has_no_profile_and_cannot_write_one(tmp_path) -> None:
    story = FileStory(tmp_path)

    assert await story.read_taste() is None
    assert "taste.md" not in await _snapshot(story)
    with pytest.raises(TasteProfileError):
        await story.write_taste(content=PROFILE)


@pytest.mark.asyncio
async def test_a_profile_that_is_too_long_is_refused_and_the_old_one_kept(tmp_path) -> None:
    story = await FileWorkspace(root=tmp_path).create_story(name="harbor")
    await story.write_taste(content=PROFILE)

    with pytest.raises(TasteProfileError, match=str(TASTE_CHARACTERS)):
        await story.write_taste(content="x" * (TASTE_CHARACTERS + 1))

    assert await story.read_taste() == f"{PROFILE}\n"


@pytest.mark.asyncio
async def test_the_writer_updates_the_profile_with_write_taste(tmp_path) -> None:
    story = await FileWorkspace(root=tmp_path).create_story(name="harbor")

    _, outcome, [result] = await run_turn(story, writer_calling(("write_taste", {"content": PROFILE})))

    assert outcome is TurnOutcome.COMPLETED and result.outcome == "success"
    assert await story.read_taste() == f"{PROFILE}\n"


@pytest.mark.asyncio
async def test_write_taste_fails_the_tool_and_not_the_turn_outside_a_workspace(tmp_path) -> None:
    _, outcome, [result] = await run_turn(FileStory(tmp_path), writer_calling(("write_taste", {"content": PROFILE})))

    assert outcome is TurnOutcome.COMPLETED and result.outcome == "failed"
