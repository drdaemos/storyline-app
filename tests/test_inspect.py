"""Tests for read-only, storage-agnostic domain inspection of users, stories, state and turns."""

from datetime import UTC, datetime

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from storyline.inspect import StoryInspectionService, parse_turns
from storyline.web.user_workspaces import DirectoryUserWorkspaces, LocalUserWorkspaces
from storyline.workspace import AgendaItem, Clock, Reaction, Roll, StorySetup
from storyline.workspace.file_workspace import FileWorkspace


def _sample_history() -> list[ModelMessage]:
    return [
        ModelRequest(parts=[UserPromptPart(content="Start the harbor scene.")]),
        ModelResponse(
            parts=[
                ToolCallPart(tool_name="append_script", args={"text": "Fog sat low over the quay.\n\nA lantern swung."}, tool_call_id="c1"),
                ToolCallPart(tool_name="write_lore", args={"filename": "sealed/vera.md", "content": "Vera hides the key."}, tool_call_id="c2"),
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(tool_name="append_script", content="Added 42 chars.", tool_call_id="c1"),
                ToolReturnPart(tool_name="write_lore", content="Wrote sealed/vera.md.", tool_call_id="c2"),
            ]
        ),
        ModelResponse(parts=[TextPart(content="I opened on the foggy quay and set up the lantern.")]),
        ModelRequest(parts=[UserPromptPart(content="Bring in Captain Vane.")]),
        ModelResponse(parts=[ToolCallPart(tool_name="read_lore", args={"filename": "missing.md"}, tool_call_id="c3")]),
        ModelRequest(parts=[RetryPromptPart(tool_name="read_lore", content="File not found.", tool_call_id="c3")]),
        ModelResponse(parts=[TextPart(content="Vane stepped out of the mist.")]),
    ]


def test_parse_turns_groups_tool_loops_and_marks_sealed_and_errors() -> None:
    turns = parse_turns(
        _sample_history(),
        is_sealed=lambda name, args: name == "write_lore" and str(args.get("filename", "")).startswith("sealed/"),
    )

    assert len(turns) == 2

    first, second = turns
    assert first.turn_index == 1
    assert first.user_prompt == "Start the harbor scene."
    assert first.writer_reply == "I opened on the foggy quay and set up the lantern."
    assert [call.tool_name for call in first.tool_calls] == ["append_script", "write_lore"]
    assert first.tool_calls[0].sealed is False
    assert first.tool_calls[1].sealed is True
    assert first.sealed_touched is True
    assert first.has_errors is False
    assert len(first.dump_raw_messages()) == 4

    assert second.turn_index == 2
    assert second.user_prompt == "Bring in Captain Vane."
    assert second.tool_calls[0].outcome == "retry"
    assert second.has_errors is True
    assert second.sealed_touched is False


@pytest.mark.asyncio
async def test_service_inspects_multi_user_workspaces_and_story_artifacts(tmp_path) -> None:
    workspaces = DirectoryUserWorkspaces(tmp_path / "data")
    alice = workspaces.workspace_for("alice")
    bob = workspaces.workspace_for("bob")

    harbor = await alice.create_story(name="harbor", setup=StorySetup(preset="co-writing", mechanics=("sealed", "clocks")))
    await alice.write_active_story(name="harbor")
    await harbor.write_model_name(model_name="openrouter:test/writer")
    await harbor.write_taste(content="Prefer crisp nautical prose.")
    await harbor.append_script(text="Paragraph one.\n\nParagraph two.\n\nParagraph three.")
    await harbor.write_lore(filename="quay.md", content="---\nsummary: The stone quay.\nkeywords: harbor, dock\n---\n\nSlippery stones.")
    await harbor.write_lore(filename="sealed/vera.md", content="---\nsummary: Vera's secret.\nkeywords: vera, ledger\n---\n\nShe took the ledger.")
    await harbor.write_agenda(items=(AgendaItem(id="a1", title="Introduce Vane", status="open"),))
    await harbor.change_clocks(change=lambda _: (Clock(id="k1", name="The tide", segments=4, filled=1, visible=True, moved_at=2),))
    await harbor.change_rolls(change=lambda _: (Roll(question="Does Vane notice?", odds="even", die=74, answer="yes", at=datetime(2026, 1, 2, tzinfo=UTC)),))
    await harbor.record_reaction(reaction=Reaction(reaction="liked", at_paragraph=3, at=datetime(2026, 1, 2, tzinfo=UTC)))
    await harbor.write_message_history(message_history=_sample_history())

    await bob.create_story(name="desert")

    service = StoryInspectionService(workspaces)

    users = await service.list_users()
    assert [(u.user_id, u.story_count, u.active_story, u.has_taste) for u in users] == [
        ("alice", 1, "harbor", True),
        ("bob", 1, None, False),
    ]

    stories = await service.list_stories("alice")
    assert len(stories) == 1
    assert stories[0].name == "harbor"
    assert stories[0].turn_count == 2
    assert stories[0].script_paragraphs == 3
    assert stories[0].lore_count == 2
    assert stories[0].sealed_lore_count == 1
    assert stories[0].agenda_count == 1
    assert stories[0].clock_count == 1
    assert stories[0].roll_count == 1
    assert stories[0].reaction_count == 1
    assert stories[0].warnings == []

    overview = await service.get_story_overview("alice", "harbor")
    assert overview.model == "openrouter:test/writer"
    assert overview.tool_error_count == 1
    assert [entry.filename for entry in overview.lore] == ["quay.md", "sealed/vera.md"]
    assert overview.lore[1].sealed is True
    assert overview.agenda[0].title == "Introduce Vane"
    assert overview.clocks[0].name == "The tide"
    assert overview.rolls[0].answer == "yes"
    assert overview.reactions[0].reaction == "liked"

    turn_list = await service.list_turns("alice", "harbor", offset=0, limit=1)
    assert turn_list.total_turns == 2
    assert len(turn_list.turns) == 1
    assert turn_list.turns[0].turn_index == 1
    assert turn_list.turns[0].sealed_touched is True

    details = await service.get_turns("alice", "harbor", start=1, end=2, include_raw=True)
    assert len(details) == 2
    assert details[0].raw_messages is not None and len(details[0].raw_messages) == 4
    assert details[1].has_errors is True

    without_raw = await service.get_turns("alice", "harbor", start=2)
    assert len(without_raw) == 1
    assert without_raw[0].raw_messages is None

    hits = await service.search_chat("alice", "harbor", query="vera", role="tool", tool_name="write_lore")
    assert len(hits) == 2  # arguments and result
    assert all(hit.turn_index == 1 and hit.tool_name == "write_lore" for hit in hits)

    sliced = await service.read_script("alice", "harbor", start_paragraph=2, end_paragraph=3)
    assert sliced.total_paragraphs == 3
    assert sliced.start_paragraph == 2
    assert sliced.end_paragraph == 3
    assert sliced.text == "Paragraph two.\n\nParagraph three."

    sealed_lore = await service.read_lore("alice", "harbor", filename="sealed/vera.md")
    assert sealed_lore.sealed is True
    assert "ledger" in sealed_lore.text

    assert "nautical" in await service.read_taste("alice")
    assert await service.read_taste("bob") == ""


@pytest.mark.asyncio
async def test_service_reports_corrupted_files_as_warnings_instead_of_crashing(tmp_path) -> None:
    workspace = FileWorkspace(root=tmp_path / "workspace")
    story = await workspace.create_story(name="broken")
    story.agenda_path.write_text("{not json", encoding="utf-8")
    story.conversation_history_path.write_text("corrupt", encoding="utf-8")
    await story.append_script(text="Still readable.")

    service = StoryInspectionService(LocalUserWorkspaces(workspace))
    overview = await service.get_story_overview("local", "broken")

    assert overview.script_paragraphs == 1
    assert overview.turn_count == 0
    assert any(warning.startswith("agenda:") for warning in overview.warnings)
    assert any(warning.startswith("history:") for warning in overview.warnings)


@pytest.mark.asyncio
async def test_service_rejects_unknown_users(tmp_path) -> None:
    service = StoryInspectionService(DirectoryUserWorkspaces(tmp_path / "data"))

    with pytest.raises(LookupError, match="ghost"):
        await service.list_stories("ghost")


@pytest.mark.asyncio
async def test_service_supports_admin_writes_and_blocks_while_room_is_open(tmp_path) -> None:
    workspaces = DirectoryUserWorkspaces(tmp_path / "data")
    alice = workspaces.workspace_for("alice")
    await alice.create_story(name="harbor")
    open_rooms: set[tuple[str, str]] = set()
    service = StoryInspectionService(workspaces, is_room_open=lambda user_id, story: (user_id, story) in open_rooms)

    created = await service.create_story("alice", "outpost", preset="roleplay")
    assert created == "outpost"

    await service.append_script("alice", "outpost", text="Cold wind across the ridge.")
    await service.replace_in_script("alice", "outpost", find="Cold wind", replace="Biting sleet")
    assert (await service.read_script("alice", "outpost")).text == "Biting sleet across the ridge."

    await service.write_lore("alice", "outpost", filename="sealed/watch.md", content="---\nsummary: Watch tower.\nkeywords: watch\n---\n\nEmpty post.")
    assert (await service.read_lore("alice", "outpost", filename="sealed/watch.md")).sealed is True
    await service.delete_lore("alice", "outpost", filename="sealed/watch.md")
    assert (await service.get_story_overview("alice", "outpost")).lore == []

    agenda = await service.write_agenda("alice", "outpost", items=[AgendaItem(id="a1", title="Cross the pass", status="open")])
    assert [item.title for item in agenda] == ["Cross the pass"]

    clocks = await service.write_clocks("alice", "outpost", clocks=[Clock(id="c1", name="Blizzard", segments=4, filled=1, visible=False)])
    assert [clock.name for clock in clocks] == ["Blizzard"]

    setup = await service.write_setup("alice", "outpost", preset="co-writing", mechanics=["sealed", "clocks"])
    assert setup.preset == "co-writing"
    assert setup.mechanics == ("sealed", "clocks")

    model = await service.write_model("alice", "outpost", model_name="openrouter:test/admin")
    assert model == "openrouter:test/admin"

    await service.write_taste("alice", content="Spare, wintry sentences.")
    assert (await service.read_taste("alice")).strip() == "Spare, wintry sentences."

    story = await alice.open_story(name="outpost")
    await story.write_message_history(message_history=_sample_history())
    truncated = await service.truncate_turns("alice", "outpost", keep_turns=1)
    assert truncated.previous_turns == 2
    assert truncated.kept_turns == 1
    assert (await service.list_turns("alice", "outpost")).total_turns == 1

    archived_to = await service.archive_history("alice", "outpost")
    assert archived_to
    assert (await service.list_turns("alice", "outpost")).total_turns == 0

    open_rooms.add(("alice", "outpost"))
    with pytest.raises(RuntimeError, match="active room open"):
        await service.append_script("alice", "outpost", text="Should not race.")

