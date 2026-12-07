"""The clocks mechanic: promises the story has made that have to land, counted one tick at a time, visible to the user or hidden.

A clock is a threat or plan building, a setup waiting for its payoff, or a relationship turning. Each remembers where in
the script it last moved, so the snapshot can mark the ones the story has left standing.
"""

from collections.abc import Mapping
from functools import partial
from pathlib import Path

from pydantic_ai import FunctionToolset, RunContext, ToolFailed

from storyline.mechanics.base import Mechanic
from storyline.workspace import Clock, Story, WorkspaceEditError, render_clocks
from storyline.workspace import remove_clock as drop_clock
from storyline.workspace import set_clock as put_clock
from storyline.workspace import tick_clock as move_clock
from storyline.workspace.clocks import find_clock, render_clock
from storyline.workspace.text_edit import paragraphs

CLOCK_TOOL_NAMES = frozenset({"set_clock", "tick_clock", "remove_clock"})
"""The clock tools, so an interface knows to show the clocks again after one runs."""

CLOCKS_TOOLSET = FunctionToolset[Story](id="clocks")


async def _paragraph_count(story: Story) -> int:
    """Story time for clocks: how many paragraphs the script has now."""
    return len(paragraphs(await story.read_script()))


@CLOCKS_TOOLSET.tool
async def set_clock(ctx: RunContext[Story], name: str, segments: int, visible: bool, when_full: str, planted: str = "", clock_id: str | None = None) -> str:
    """Create a clock, or change one. Returns every clock with its id.

    Args:
        name: What is building, in a few words, e.g. "The guard's suspicion" or "The locked case under Ansel's bunk".
        segments: How many ticks fill it, 2 to 12: 4 for something close, 6 for something steady, 8 for something slow.
        visible: True when the user would see it coming, so they see the clock too; false for a secret plan or a payoff meant to surprise, which only the number of hidden clocks reveals.
        when_full: What happens when it fills, as you mean it to land.
        planted: What the reader has already seen that this clock pays off, if anything: a hint, an object, a threat, a promise someone made.
        clock_id: The id of an existing clock to change; omit to create a new one. A changed clock keeps what it has filled, within its new segments.
    """
    now = await _paragraph_count(ctx.deps)
    change = partial(put_clock, name=name, segments=segments, visible=visible, when_full=when_full, planted=planted, at_paragraph=now, clock_id=clock_id)
    try:
        clocks = await ctx.deps.change_clocks(change=change)
    except WorkspaceEditError as error:
        raise ToolFailed(str(error)) from error
    return f"{'Changed' if clock_id else 'Created'} {name.strip()}.\n{render_clocks(clocks, now=now)}"


@CLOCKS_TOOLSET.tool
async def tick_clock(ctx: RunContext[Story], clock_id: str, reason: str, by: int = 1) -> str:
    """Move a clock forward, or back with a negative number. Returns the clock's new state and every clock with its id.

    Args:
        clock_id: The id shown in the clock list, e.g. '3f2a9c1d'.
        reason: Why it moved: time passing offscreen, what a character did or did not do, the story touching a setup again, a roll.
        by: How many segments to add; negative to roll back. The clock stays between empty and full.
    """
    if not reason.strip():
        raise ToolFailed("Give the reason the clock moved.")
    before: list[int] = []
    now = await _paragraph_count(ctx.deps)

    def change(clocks: tuple[Clock, ...]) -> tuple[Clock, ...]:
        before.append(find_clock(clocks, clock_id).filled)
        return move_clock(clocks, clock_id, by=by, at_paragraph=now)

    try:
        clocks = await ctx.deps.change_clocks(change=change)
    except WorkspaceEditError as error:
        raise ToolFailed(str(error)) from error
    clock = find_clock(clocks, clock_id)
    state = f"{clock.name} is now {clock.filled}/{clock.segments} (was {before[0]}; {reason.strip()})."
    if clock.full and before[0] < clock.segments:
        state += f" It is full. When full: {clock.when_full or 'nothing was set; decide what it brings.'}"
    elif clock.full:
        state += " It was already full."
    return f"{state}\n{render_clocks(clocks, now=now)}"


@CLOCKS_TOOLSET.tool
async def remove_clock(ctx: RunContext[Story], clock_id: str, outcome: str) -> str:
    """Remove a clock once its promise has landed on the page, or once the story has made it impossible. Returns the clocks that remain with their ids.

    Args:
        clock_id: The id shown in the clock list.
        outcome: How it ended: how the promise landed, or what in the story closed it off.
    """
    if not outcome.strip():
        raise ToolFailed("Say how the clock ended: how its promise landed, or what in the story closed it off.")
    try:
        clocks = await ctx.deps.change_clocks(change=partial(drop_clock, clock_id=clock_id))
    except WorkspaceEditError as error:
        raise ToolFailed(str(error)) from error
    return f"Removed the clock ({outcome.strip()}).\n{render_clocks(clocks, now=await _paragraph_count(ctx.deps))}"


CLOCKS_CHARACTERS = 4000


class ClocksMechanic(Mechanic):
    """Gives the writer clocks that build toward events, some of them hidden from the user."""

    id = "clocks"
    description = "Clocks that count the story's promises (threats, plans, setups waiting for a payoff, relationships turning) one tick at a time toward when they land, shown to the user or kept hidden."
    requires = ("sealed",)
    prompt_path = Path(__file__).with_name("clocks.md")
    toolset = CLOCKS_TOOLSET

    async def snapshot_section(self, story: Story) -> list[str]:
        """Every clock, hidden ones included, with its id, what it pays off and what happens when it fills; due and stalled ones marked."""
        try:
            clocks = await story.read_clocks()
        except WorkspaceEditError as error:
            return ["Clocks:", f"The clocks cannot be read: {error}"]
        if not clocks:
            return ["Clocks: none yet."]
        now = await _paragraph_count(story)
        rendered = "\n".join(render_clock(clock, now=now) for clock in clocks)
        if len(rendered) > CLOCKS_CHARACTERS:
            rendered = f"{rendered[:CLOCKS_CHARACTERS]}… (cut here; clocks are longer)"
        return [f"Clocks (the script has {now} paragraphs):", rendered]

    def seals(self, tool_name: str, arguments: Mapping[str, object]) -> bool:
        """Hidden clocks would leak in the call; visible ones are shown in the panel anyway."""
        return tool_name in CLOCK_TOOL_NAMES
