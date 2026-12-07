"""The reader mechanic: a cold read of a pitch or a scene, as the user would meet it, before the user sees it.

The reader itself, an agent of its own, lives in ``storyline.agent.reader``; the registry hands it to the mechanic.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import FunctionToolset, RunContext, ToolFailed

from storyline.mechanics.base import Mechanic
from storyline.workspace import Story


class Reading(BaseModel):
    """What a cold reader made of the text: where it held them, where it lost them, and whether they want more."""

    pull: str = Field(description="What made you want to read on, quoting the words that did it; 'nothing' when nothing did.")
    drag: str = Field(description="Where your interest dropped and why, quoting the place; 'nothing' when it never did.")
    generic: list[str] = Field(default=[], description="Elements you have met many times in other stories, each in a few words.")
    question: str = Field(description="The question you most want answered next; empty when the text leaves you none.")
    verdict: Literal["hooked", "mild", "flat"] = Field(description="hooked: you want the next page now; mild: you might go on; flat: you would stop here.")


class ReadingFailedError(RuntimeError):
    """Raised when the reading could not be done: its model is unusable or the reader failed."""


type TextReader = Callable[[RunContext[Story], str], Awaitable[Reading]]
"""Runs the reader on a text and returns its reading; raises ``ReadingFailedError`` when the reading could not be done."""


def format_reading(reading: Reading) -> str:
    """Render a reading as the text of the tool result."""
    lines = [
        f"Verdict: {reading.verdict}.",
        f"Pulled in by: {reading.pull}",
        f"Lost interest at: {reading.drag}",
        f"Seen before: {'; '.join(reading.generic) if reading.generic else 'nothing'}",
        f"Wants to know: {reading.question or 'nothing'}",
    ]
    return "\n".join(lines)


class ReaderMechanic(Mechanic):
    """Gives the writer a cold reader who reads a pitch or a scene as the user would and says whether it holds."""

    id = "reader"
    description = "A second agent reads a pitch or an opening cold, as the user would, and reports where it pulls, where it drags and what reads as generic."
    prompt_path = Path(__file__).with_name("reader.md")

    def __init__(self, reader: TextReader) -> None:
        self.reader = reader
        """The reader agent's run; ``storyline.registry`` supplies it from the agent layer."""
        self.toolset = FunctionToolset[Story](id="reader")
        self.toolset.add_function(self.request_reading, name="request_reading")

    async def request_reading(self, ctx: RunContext[Story], text: str) -> str:
        """Have a pitch or a scene read cold by a reader who knows only what the user has said. Returns where it pulled, dragged or read as generic, and a verdict.

        Args:
            text: Exactly what the user would see: the pitch as you would send it, or the scene's prose. Nothing the user would not see.
        """
        if not text.strip():
            raise ToolFailed("Give the text for the reader to read.")
        try:
            return format_reading(await self.reader(ctx, text))
        except ReadingFailedError as error:
            raise ToolFailed(str(error)) from error
