"""Tests for high-threshold runtime prose advisories and sealed list_lore labelling."""

import pytest
from pydantic_ai import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel

from storyline.agent import create_writer_agent
from storyline.agent import prose_advisory as advisory_module
from storyline.agent.prose_advisory import prose_advisory
from storyline.workspace.file_story import FileStory
from tests.mechanics_support import tool_returns


def _long_clean_prose() -> str:
    return (
        "Tomasz dragged the diesel jerrycan across the gravel yard while sleet rattled against the tin awning. "
        "His left boot leaked along the welt, soaking his wool sock cold before he reached the pump house door. "
        "Inside, the generator coughed twice and settled into an uneven knock that rattled the glass oil gauge. "
        "He wiped grease off his knuckles with a shop rag, checked the brass pressure dial, and marked the reading "
        "in pencil on the wall beside three older dates from November. Nobody from the supply barge had answered "
        "the noon radio check, and the harbor ice had already closed the inner slip by half a cable length. "
        "If the bearing gave out before Thursday, the freezers would thaw and take six weeks of rations with them. "
        "He pocketed the spanner, latched the iron bar behind him, and walked back uphill through the sleet "
        "toward the lit window where Ines sat waiting with the ledger spread flat across the kitchen table."
    )


def test_prose_advisory_is_silent_on_short_or_clean_text() -> None:
    assert prose_advisory("Not a test, but a short line about Elias the lighthouse keeper.") is None
    assert prose_advisory(_long_clean_prose()) is None


def test_prose_advisory_flags_repeated_ngrams_antithesis_and_stock_clusters() -> None:
    earlier = "He watched the rusted iron gate swing open slowly in the wind along the quay."
    repeated = (
        _long_clean_prose()
        + " He watched the rusted iron gate swing open slowly in the wind while checking the padlock twice."
    )
    note = prose_advisory(repeated, earlier_script=earlier)
    assert note is not None and "repeated" in note.lower()

    antithesis = (
        _long_clean_prose()
        + " It was not courage, but fear that kept him upright. It was not loyalty, but habit that held his hand. "
        + "It was not mercy, but exhaustion that ended the fight."
    )
    note = prose_advisory(antithesis)
    assert note is not None and "not x" in note.lower()

    stock = _long_clean_prose() + " Elias met Mara beside the old lighthouse where the clockmaker waited."
    note = prose_advisory(stock)
    assert note is not None and "stock" in note.lower()


def test_prose_advisory_respects_enabled_toggle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(advisory_module, "PROSE_ADVISORY_ENABLED", False)
    stock = _long_clean_prose() + " Elias met Mara beside the old lighthouse where the clockmaker waited."
    assert prose_advisory(stock) is None


@pytest.mark.asyncio
async def test_append_to_script_surfaces_advisory_without_blocking_and_list_lore_tags_sealed(tmp_path) -> None:
    story = FileStory(tmp_path)
    await story.write_lore(filename="city.md", content="---\nsummary: City.\nkeywords: k\n---\nHarbour.")
    await story.write_lore(filename="sealed/vera.md", content="---\nsummary: Vera.\nkeywords: vera\n---\nSecret.")
    flagged = _long_clean_prose() + " Elias met Mara beside the old lighthouse where the clockmaker waited."

    step = 0

    def respond(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="list_lore", args={}, tool_call_id="c1")])
        if step == 2:
            return ModelResponse(parts=[ToolCallPart(tool_name="append_to_script", args={"text": flagged}, tool_call_id="c2")])
        return ModelResponse(parts=[TextPart(content="Done.")])

    result = await create_writer_agent().run("Write.", deps=story, model=FunctionModel(respond))
    returns = {part.tool_call_id: str(part.content) for part in tool_returns(result.new_messages())}

    assert "(sealed, hidden from the user)" in returns["c1"]
    assert "city.md" in returns["c1"]
    assert "Advisory" in returns["c2"] and "stock" in returns["c2"].lower()
    assert await story.read_script() == flagged
