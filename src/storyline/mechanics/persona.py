"""The persona mechanic: the user plays one character, whose sheet is persona.md."""

from pathlib import Path

from storyline.mechanics.base import Mechanic
from storyline.workspace import LoreEditError, Story
from storyline.workspace.lore_format import lore_body

PERSONA_FILENAME = "persona.md"
PERSONA_CHARACTERS = 2500


class PersonaMechanic(Mechanic):
    """Tells the writer to keep the sheet of the character the user plays, and injects it into every snapshot."""

    id = "persona"
    description = "The user plays one character, kept on a sheet (persona.md) that the writer updates after every scene."
    prompt_path = Path(__file__).with_name("persona.md")

    async def snapshot_section(self, story: Story) -> list[str]:
        try:
            body = lore_body(await story.read_lore(filename=PERSONA_FILENAME))
        except LoreEditError:
            return []
        if len(body) > PERSONA_CHARACTERS:
            body = f"{body[:PERSONA_CHARACTERS]}… (cut here; read_lore shows the rest)"
        return [f"{PERSONA_FILENAME} (the user's character):", body or "(empty)"]
