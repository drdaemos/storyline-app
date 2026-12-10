"""Per-turn story context for the writer agent.

The story is not part of the agent instructions: instructions sit at the top of every request, so changing them
after each edit would invalidate the provider's prompt cache for the whole conversation. Instead each user turn
starts with a bounded snapshot, and the agent reads anything else it needs with ``read_script`` and ``read_lore``.
The plan, the style guide and the collaboration agreement steer every turn, so their text travels in the snapshot
instead of costing a tool call each turn. So does the agenda, which is the agent's working list for the story.
"""

import re
from collections.abc import Mapping, Sequence

from pydantic_ai.messages import UserContent

from storyline.mechanics import Mechanic
from storyline.workspace import AgendaError, AgendaItem, LoreFile, Reaction, ReactionLogError, Story, render_agenda
from storyline.workspace.lore_format import lore_body
from storyline.workspace.reactions import render_reactions
from storyline.workspace.taste import TASTE_CHARACTERS, TASTE_FILENAME
from storyline.workspace.text_edit import Paragraph, paragraphs

SNAPSHOT_OPEN = "<story-snapshot>"
SNAPSHOT_CLOSE = "</story-snapshot>"
TABLE_SNAPSHOT_OPEN = "<table-snapshot>"
TABLE_SNAPSHOT_CLOSE = "</table-snapshot>"
TAIL_CHARACTERS = 4000
HEADING_LIMIT = 40
PLAN_FILENAME = "plan.md"
STYLE_GUIDE_FILENAME = "style.md"
COLLABORATION_FILENAME = "collaboration.md"
PERSONA_FILENAME = "persona.md"
GUIDE_FILENAMES = (COLLABORATION_FILENAME, PLAN_FILENAME, STYLE_GUIDE_FILENAME)
_INJECTED_FILENAMES = frozenset((*GUIDE_FILENAMES, PERSONA_FILENAME))
_SEALED_MARK = " (sealed, hidden from the user)"
GUIDE_CHARACTERS = 4000
AGENDA_CHARACTERS = 3000
LORE_INDEX_CHARACTERS = 6000
RELEVANT_TAIL_CHARACTERS = 1500
MAX_RELEVANT_LORE = 8
_KEYWORD_SPLIT = re.compile(r"[,;\n]+")


async def turn_prompt(
    story: Story,
    prompt: str,
    mechanics: Sequence[Mechanic] = (),
    *,
    registry: Mapping[str, Mechanic],
    include_taste: bool = True,
    include_reactions: bool = True,
    include_agenda: bool = True,
    include_available_mechanics: bool = True,
) -> list[UserContent]:
    """Return the user content for one turn: a story snapshot followed by the user's prompt.

    ``mechanics`` are the story's, in order; each adds its own section to the snapshot, and ``registry`` supplies the ones that could be enabled.
    """
    lore = await story.list_lore()
    present = {lore_file.filename for lore_file in lore}
    guides = {filename: lore_body(await story.read_lore(filename=filename)) for filename in GUIDE_FILENAMES if filename in present}
    mechanic_sections = [await mechanic.snapshot_section(story) for mechanic in mechanics]
    reactions: Sequence[Reaction] | str = ()
    if include_reactions:
        try:
            reactions = await story.read_reactions()
        except ReactionLogError as error:
            reactions = str(error)
    agenda: Sequence[AgendaItem] | str = ()
    if include_agenda:
        try:
            agenda = await story.read_agenda()
        except AgendaError as error:
            agenda = str(error)
    taste = await story.read_taste() if include_taste else None
    snapshot = story_snapshot(
        await story.read_script(),
        reactions=reactions,
        lore=lore,
        guides=guides,
        taste=taste,
        agenda=agenda,
        mechanics=mechanics,
        registry=registry,
        mechanic_sections=mechanic_sections,
        prompt_text=prompt,
        include_reactions=include_reactions,
        include_agenda=include_agenda,
        include_available_mechanics=include_available_mechanics,
    )
    return [snapshot, prompt]


def story_snapshot(
    script: str,
    *,
    lore: Sequence[LoreFile] = (),
    guides: Mapping[str, str] | None = None,
    taste: str | None = None,
    reactions: Sequence[Reaction] | str = (),
    agenda: Sequence[AgendaItem] | str = (),
    mechanics: Sequence[Mechanic] = (),
    registry: Mapping[str, Mechanic],
    mechanic_sections: Sequence[Sequence[str]] = (),
    prompt_text: str = "",
    include_reactions: bool = True,
    include_agenda: bool = True,
    include_available_mechanics: bool = True,
) -> str:
    """Describe the story's size, headings, ending, lore, mechanics, guiding files, the user's taste, mechanic sections and agenda within a fixed budget.

    ``taste`` is the user's taste profile, None for a story outside a workspace (or omitted), which then has no taste section.
    ``reactions`` and ``agenda`` carry the saved items or the reason they could not be read.
    """
    lines = [
        SNAPSHOT_OPEN,
        *_script_section(script),
        *_lore_section(lore),
        *_relevant_lore_section(lore, prompt_text=prompt_text, script=script),
        *_mechanics_section(mechanics, registry, include_available=include_available_mechanics),
    ]
    for filename in GUIDE_FILENAMES:
        lines.extend(_guide_section(filename, (guides or {}).get(filename)))
    lines.extend(_taste_section(taste))
    if include_reactions:
        lines.extend([f"The user's reactions cannot be read: {reactions}"] if isinstance(reactions, str) else render_reactions(reactions, now=len(paragraphs(script))))
    for section in mechanic_sections:
        lines.extend(section)
    if include_agenda:
        lines.extend(_agenda_section(agenda))
    lines.append(SNAPSHOT_CLOSE)
    return "\n".join(lines)


def is_snapshot_item(item: UserContent) -> bool:
    """Whether one part of a user prompt is a generated snapshot block (story or table)."""
    if not isinstance(item, str):
        return False
    stripped = item.rstrip()
    return (item.startswith(SNAPSHOT_OPEN) and stripped.endswith(SNAPSHOT_CLOSE)) or (
        item.startswith(TABLE_SNAPSHOT_OPEN) and stripped.endswith(TABLE_SNAPSHOT_CLOSE)
    )


def is_table_snapshot_item(item: UserContent) -> bool:
    """Whether one part of a user prompt is a table-lane ``<table-snapshot>…</table-snapshot>`` block."""
    return isinstance(item, str) and item.startswith(TABLE_SNAPSHOT_OPEN) and item.rstrip().endswith(TABLE_SNAPSHOT_CLOSE)


def visible_prompt_text(content: str | Sequence[UserContent]) -> str | None:
    """Return what the user typed, without the story snapshot added for the model."""
    if isinstance(content, str):
        return content
    items = content[1:] if content and is_snapshot_item(content[0]) else content
    texts = [item for item in items if isinstance(item, str)]
    return "\n\n".join(texts) or None


def _script_section(script: str) -> list[str]:
    story = paragraphs(script)
    if not story:
        return ["The story is empty."]

    lines = [f"script.md: {len(script)} characters in {len(story)} paragraphs."]
    headings = [paragraph for paragraph in story if paragraph.text.lstrip().startswith("#")][-HEADING_LIMIT:]
    if headings:
        lines.append("Headings:")
        lines.extend(f"¶{heading.number} {heading.text.splitlines()[0].strip()}" for heading in headings)

    tail = _tail(story)
    lines.append(f"Ending (paragraphs {tail[0].number}-{tail[-1].number}):")
    lines.append("\n\n".join(paragraph.text for paragraph in tail))
    return lines


def _lore_section(lore: Sequence[LoreFile]) -> list[str]:
    if not lore:
        return ["No lore files yet."]
    rendered = "\n".join(f"- {lore_file.filename}{_SEALED_MARK if lore_file.sealed else ''}: {lore_file.summary or 'missing summary'}" for lore_file in lore)
    if len(rendered) > LORE_INDEX_CHARACTERS:
        rendered = f"{rendered[:LORE_INDEX_CHARACTERS]}… (cut here; list_lore shows the rest)"
    return ["Lore files:", rendered]


def _relevant_lore_section(lore: Sequence[LoreFile], *, prompt_text: str, script: str) -> list[str]:
    """Highlight non-guide lore files whose frontmatter keywords appear in the user's prompt or recent script."""
    haystack = f"{prompt_text}\n{script[-RELEVANT_TAIL_CHARACTERS:]}" if script else prompt_text
    if not haystack.strip() or not lore:
        return []
    matched: list[LoreFile] = []
    for lore_file in lore:
        if lore_file.filename in _INJECTED_FILENAMES or not lore_file.keywords:
            continue
        keywords = [token.strip() for token in _KEYWORD_SPLIT.split(lore_file.keywords) if len(token.strip()) >= 2]
        if any(re.search(rf"\b{re.escape(keyword)}\b", haystack, re.IGNORECASE) for keyword in keywords):
            matched.append(lore_file)
            if len(matched) >= MAX_RELEVANT_LORE:
                break
    if not matched:
        return []
    lines = ["Relevant lore for this turn (keyword match — read before writing if needed):"]
    lines.extend(f"- {f.filename}{_SEALED_MARK if f.sealed else ''}: {f.summary or 'missing summary'}" for f in matched)
    return lines


def _mechanics_section(mechanics: Sequence[Mechanic], registry: Mapping[str, Mechanic], *, include_available: bool = True) -> list[str]:
    used = {mechanic.id for mechanic in mechanics}
    lines = [f"Mechanics in use: {', '.join(mechanic.id for mechanic in mechanics) or 'none'}."]
    if include_available:
        available = [mechanic for mechanic in registry.values() if mechanic.id not in used]
        if available:
            lines.append("Available to enable:")
            lines.extend(f"- {mechanic.id}: {mechanic.description}" for mechanic in available)
    return lines


def _guide_section(filename: str, body: str | None) -> list[str]:
    if body is None:
        return [f"{filename} does not exist yet."]
    if len(body) > GUIDE_CHARACTERS:
        body = f"{body[:GUIDE_CHARACTERS]}… (cut here; read_lore shows the rest)"
    return [f"{filename}:", body or "(empty)"]


def _taste_section(taste: str | None) -> list[str]:
    if taste is None:
        return []
    body = taste.strip()
    if not body:
        return [f"{TASTE_FILENAME} (the user's taste, across all their stories) is empty so far."]
    if len(body) > TASTE_CHARACTERS:
        body = f"{body[:TASTE_CHARACTERS]}… (cut here; taste.md is longer)"
    return [f"{TASTE_FILENAME} (the user's taste, across all their stories):", body]


def _agenda_section(agenda: Sequence[AgendaItem] | str) -> list[str]:
    if isinstance(agenda, str):
        return ["Agenda:", f"The agenda cannot be read: {agenda}"]
    rendered = render_agenda(agenda)
    if len(rendered) > AGENDA_CHARACTERS:
        rendered = f"{rendered[:AGENDA_CHARACTERS]}… (cut here; the agenda is longer)"
    return ["Agenda:", rendered]


def _tail(story: list[Paragraph]) -> list[Paragraph]:
    """Return the last paragraphs that fit the budget; a single oversized paragraph is cut from the front."""
    tail: list[Paragraph] = []
    size = 0
    for paragraph in reversed(story):
        if tail and size + len(paragraph.text) > TAIL_CHARACTERS:
            break
        tail.insert(0, paragraph)
        size += len(paragraph.text)
    if size > TAIL_CHARACTERS:
        last = tail[-1]
        tail = [Paragraph(number=last.number, text=f"…{last.text[-TAIL_CHARACTERS:]}")]
    return tail
