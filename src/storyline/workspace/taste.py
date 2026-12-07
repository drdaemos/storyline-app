"""The user's taste profile: what pulls them into a story and what loses them, shared by every story in their workspace."""

from storyline.workspace.contracts import TasteProfileError

TASTE_FILENAME = "taste.md"
"""Kept at the top of the workspace, beside the story directories."""
TASTE_CHARACTERS = 3000
"""The profile travels in every turn's snapshot, so it holds patterns, not a diary."""


def checked_taste(content: str) -> str:
    """Return the profile text ready to store; raise ``TasteProfileError`` when it is too long."""
    text = content.strip()
    if len(text) > TASTE_CHARACTERS:
        raise TasteProfileError(f"The taste profile is {len(text)} characters; keep it under {TASTE_CHARACTERS} by merging and cutting what matters least.")
    return f"{text}\n" if text else ""
