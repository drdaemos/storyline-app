"""The user's quick reactions to the writer's turns: kept as a short log, newest first, and shown to the writer."""

from collections.abc import Sequence

from storyline.workspace.contracts import Reaction

REACTION_LOG_LIMIT = 20
"""How many reactions the log keeps."""
SNAPSHOT_REACTIONS = 5
"""How many of the newest reactions the writer sees each turn."""
REACTION_WORDS = {"liked": "liked", "flat": "found flat"}


def with_reaction(log: Sequence[Reaction], reaction: Reaction) -> tuple[Reaction, ...]:
    """Return the log with ``reaction`` first, cut to ``REACTION_LOG_LIMIT``."""
    return (reaction, *log)[:REACTION_LOG_LIMIT]


def render_reactions(log: Sequence[Reaction], *, now: int) -> list[str]:
    """Describe the newest reactions for the writer; ``now`` is the script's paragraph count, so it can tell which are about the latest turn."""
    if not log:
        return []
    lines = [f"Reactions from the user, newest first (the script now has {now} paragraphs):"]
    for reaction in log[:SNAPSHOT_REACTIONS]:
        lines.append(f"- {REACTION_WORDS[reaction.reaction]} your turn that left the script at ¶{reaction.at_paragraph} ({reaction.at:%Y-%m-%d %H:%M} UTC)")
    return lines
