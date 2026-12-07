"""Pure clock operations shared by the writer's tools and the storage adapter."""

from collections.abc import Sequence

from storyline.workspace.contracts import Clock, ClockError

EMPTY_CLOCKS_TEXT = "There are no clocks."
MIN_SEGMENTS = 2
MAX_SEGMENTS = 12
STALL_PARAGRAPHS = 30
"""A clock that has not moved while the script grew by this many paragraphs is stalled."""


def set_clock(
    clocks: Sequence[Clock],
    *,
    name: str,
    segments: int,
    visible: bool,
    when_full: str,
    planted: str = "",
    at_paragraph: int = 0,
    clock_id: str | None = None,
) -> tuple[Clock, ...]:
    """Return the clocks with one added (no ``clock_id``) or changed; a changed clock keeps what it has filled, within its new segments.

    ``at_paragraph`` is the script's paragraph count now; a new clock counts as moved there, a changed one keeps when it last moved.
    """
    if not name.strip():
        raise ClockError("A clock needs a name.")
    if not MIN_SEGMENTS <= segments <= MAX_SEGMENTS:
        raise ClockError(f"A clock has {MIN_SEGMENTS} to {MAX_SEGMENTS} segments, not {segments}.")
    if at_paragraph < 0:
        raise ClockError("Paragraph position must be non-negative.")
    if clock_id is None:
        return (
            *clocks,
            Clock(name=name.strip(), segments=segments, visible=visible, when_full=when_full.strip(), planted=planted.strip(), moved_at=at_paragraph),
        )
    current = _find(clocks, clock_id)
    changed = current.model_copy(update={"name": name.strip(), "segments": segments, "filled": min(current.filled, segments), "visible": visible, "when_full": when_full.strip(), "planted": planted.strip()})
    return tuple(changed if clock.id == clock_id else clock for clock in clocks)


def tick_clock(clocks: Sequence[Clock], clock_id: str, *, by: int, at_paragraph: int = 0) -> tuple[Clock, ...]:
    """Return the clocks with one moved by ``by`` segments (negative to roll back), kept within 0 and its segments, and marked moved at ``at_paragraph``."""
    if by == 0:
        raise ClockError("Tick by a number other than 0; use a negative number to roll a clock back.")
    if at_paragraph < 0:
        raise ClockError("Paragraph position must be non-negative.")
    current = _find(clocks, clock_id)
    new_filled = max(0, min(current.segments, current.filled + by))
    new_moved_at = at_paragraph if new_filled != current.filled else current.moved_at
    moved = current.model_copy(update={"filled": new_filled, "moved_at": new_moved_at})
    return tuple(moved if clock.id == clock_id else clock for clock in clocks)


def remove_clock(clocks: Sequence[Clock], clock_id: str) -> tuple[Clock, ...]:
    """Return the clocks without the one with this id."""
    _find(clocks, clock_id)
    return tuple(clock for clock in clocks if clock.id != clock_id)


def find_clock(clocks: Sequence[Clock], clock_id: str) -> Clock:
    """Return the clock with this id; raise ``ClockError`` naming the valid ids when there is none."""
    return _find(clocks, clock_id)


def render_clocks(clocks: Sequence[Clock], *, now: int | None = None) -> str:
    """Render every clock, hidden ones too, one per line with its id; ``now``, the script's paragraph count, marks stalled clocks."""
    if not clocks:
        return EMPTY_CLOCKS_TEXT
    return "\n".join(render_clock(clock, now=now) for clock in clocks)


def is_stalled(clock: Clock, now: int) -> bool:
    """Whether the script has grown by ``STALL_PARAGRAPHS`` or more since the clock last moved, while it waits to fill."""
    return not clock.full and now - clock.moved_at >= STALL_PARAGRAPHS


def render_clock(clock: Clock, *, now: int | None = None) -> str:
    """Render one clock such as ``3f2a9c1d Vera's patience: 3/6, hidden, last moved at ¶12. Planted: … When full: she leaves.``

    A clock one tick from full is marked DUE; with ``now``, one that has not moved for a while is marked STALLED.
    """
    line = f"{clock.id} {clock.name}: {clock.filled}/{clock.segments}, {'visible' if clock.visible else 'hidden'}, last moved at ¶{clock.moved_at}."
    if clock.full:
        line += " FULL."
    elif clock.filled == clock.segments - 1:
        line += " DUE."
    if now is not None and is_stalled(clock, now):
        line += f" STALLED: unmoved for {now - clock.moved_at} paragraphs."
    if clock.planted:
        line += f" Planted: {clock.planted}"
    return f"{line} When full: {clock.when_full}" if clock.when_full else line


def _find(clocks: Sequence[Clock], clock_id: str) -> Clock:
    current = next((clock for clock in clocks if clock.id == clock_id), None)
    if current is None:
        known = ", ".join(clock.id for clock in clocks) or "none, there are no clocks"
        raise ClockError(f"No clock has the id {clock_id!r}. Valid ids: {known}.")
    return current
