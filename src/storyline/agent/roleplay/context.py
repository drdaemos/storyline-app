"""Lane-specific context snapshots and information-firewall extractors for the roleplay orchestrator.

Strict visibility rule:
- ``PLAY`` and ``INFLECTION`` NEVER receive ``taste.md``, ``sealed/director.md``, user reactions,
  the agenda, full ``collaboration.md`` craft essays, or genre wishlists from ``plan.md``.
- ``PLAY`` and ``INFLECTION`` DO receive the full bodies of active sealed cast sheets automatically
  so the model never relies on remembering to call ``read_lore``.
"""

import re
from collections.abc import Sequence
from pathlib import Path

from pydantic_ai.messages import UserContent

from storyline.agent.roleplay.contracts import SettledInflection
from storyline.agent.story_context import (
    COLLABORATION_FILENAME,
    PERSONA_FILENAME,
    PLAN_FILENAME,
    SNAPSHOT_CLOSE,
    SNAPSHOT_OPEN,
    STYLE_GUIDE_FILENAME,
    TABLE_SNAPSHOT_CLOSE,
    TABLE_SNAPSHOT_OPEN,
    _guide_section,
    _lore_section,
    _script_section,
    _taste_section,
)
from storyline.mechanics import Mechanic
from storyline.workspace import LoreEditError, LoreFile, Reaction, ReactionLogError, Story
from storyline.workspace.lore_format import lore_body
from storyline.workspace.reactions import render_reactions
from storyline.workspace.text_edit import paragraphs

DIRECTOR_FILENAME = "sealed/director.md"
PULSE_FILENAME = "sealed/pulse.md"
BANGS_FILENAME = "sealed/bangs.md"
NON_CAST_SEALED_FILENAMES = frozenset({DIRECTOR_FILENAME, PULSE_FILENAME, BANGS_FILENAME})
"""Sealed files that hold engine/director state rather than an individual NPC cast sheet."""

MAX_ACTIVE_CAST = 5
ACTIVE_CAST_CHARACTERS = 1600
CONTRAST_DIGEST_CHARACTERS = 4000
INFLECTION_SCRIPT_CHARACTERS = 1800
PROSE_JUDGE_SCRIPT_CHARACTERS = 2400
MAINTENANCE_SCRIPT_CHARACTERS = 4500
ROUTER_SCRIPT_CHARACTERS = 1000
DEFAULT_PLAY_BOUNDS = "Persona autonomy: small gestures (default).\nContent limits: none set (open by default)."

_KEYWORD_SPLIT = re.compile(r"[,;\n]+")
_SLUG_WORDS = re.compile(r"[a-z0-9]+")
_HEADING = re.compile(r"^#{1,6}\s+(?P<title>.+?)\s*$")
_BOUND_HEADING_TERMS = ("content bound", "content limit", "autonomy", "lines", "veils")
_BOUND_LINE_TERMS = ("persona autonomy", "content limit", "content bound", "lines:", "veils:")
_EXCLUDED_PLAN_HEADING_TERMS = ("direction", "user's request", "user request", "pitch", "taste", "style")
_PLAY_MECHANIC_IDS = frozenset({"clocks", "oracle"})


def is_cast_sheet(lore_file: LoreFile) -> bool:
    """Whether ``lore_file`` is an individual NPC's sealed cast sheet."""
    return lore_file.sealed and lore_file.filename not in NON_CAST_SEALED_FILENAMES


def match_active_cast(
    lore: Sequence[LoreFile],
    *,
    prompt_text: str,
    script: str,
    explicit_filenames: Sequence[str] = (),
    limit: int = MAX_ACTIVE_CAST,
) -> list[LoreFile]:
    """Select active sealed cast sheets: router-named ones first, then keyword/stem matches from prompt and recent script."""
    cast_by_name = {item.filename: item for item in lore if is_cast_sheet(item)}
    if not cast_by_name:
        return []
    selected: list[LoreFile] = []
    seen: set[str] = set()
    for filename in explicit_filenames:
        normalized = filename.strip()
        if normalized in cast_by_name and normalized not in seen:
            selected.append(cast_by_name[normalized])
            seen.add(normalized)
            if len(selected) >= limit:
                return selected

    haystack = f"{prompt_text}\n{script[-INFLECTION_SCRIPT_CHARACTERS:]}" if script else prompt_text
    if not haystack.strip():
        return selected

    for item in cast_by_name.values():
        if item.filename in seen:
            continue
        if _cast_matches_text(item, haystack):
            selected.append(item)
            seen.add(item.filename)
            if len(selected) >= limit:
                break
    return selected


def extract_play_bounds(collaboration_body: str | None) -> str:
    """Extract strictly persona autonomy and content limits from ``collaboration.md`` for PLAY."""
    if not collaboration_body or not collaboration_body.strip():
        return DEFAULT_PLAY_BOUNDS
    kept: list[str] = []
    in_bound_section = False
    for raw_line in collaboration_body.splitlines():
        heading_match = _HEADING.match(raw_line.strip())
        if heading_match:
            title = heading_match.group("title").casefold()
            in_bound_section = any(term in title for term in _BOUND_HEADING_TERMS)
            if in_bound_section:
                kept.append(raw_line.strip())
            continue
        stripped = raw_line.strip()
        if not stripped:
            continue
        lowered = stripped.casefold()
        if in_bound_section or any(term in lowered for term in _BOUND_LINE_TERMS):
            kept.append(stripped)
    return "\n".join(kept).strip() or DEFAULT_PLAY_BOUNDS


def extract_play_continuity(plan_body: str | None) -> str:
    """Extract strictly factual setting/continuity/commitments from ``plan.md``, stripping genre wishlists."""
    if not plan_body or not plan_body.strip():
        return ""
    kept: list[str] = []
    include_section = True
    for raw_line in plan_body.splitlines():
        heading_match = _HEADING.match(raw_line.strip())
        if heading_match:
            title = heading_match.group("title").casefold()
            include_section = not any(term in title for term in _EXCLUDED_PLAN_HEADING_TERMS)
            if include_section:
                kept.append(raw_line.strip())
            continue
        if include_section:
            kept.append(raw_line)
    return "\n".join(kept).strip()


def render_settled_inflection(settled: SettledInflection) -> str:
    """Format committed pre-prose NPC reactions and any code-rolled oracle result for PLAY."""
    lines = ["<actor-commitments>"]
    for reaction in settled.decision.reactions:
        lines.append(
            f"- {reaction.character} (proportionality: {reaction.proportionality}): "
            f"Read: {reaction.internal_read} | Status move: {reaction.status_move} | Move: {reaction.concrete_move}"
        )
    if settled.decision.bystander_presence.strip():
        lines.append(f"- Bystanders: {settled.decision.bystander_presence.strip()}")
    if settled.roll_result and settled.roll_question:
        lines.append(f"- Settled oracle roll: {settled.roll_question} -> {settled.roll_result}")
    lines.append("</actor-commitments>")
    return "\n".join(lines)


async def play_turn_prompt(
    story: Story,
    prompt: str,
    mechanics: Sequence[Mechanic],
    *,
    active_cast_filenames: Sequence[str] = (),
    settled_inflection: SettledInflection | None = None,
    pulse_text: str | None = None,
    scene_handoff: str | None = None,
    match_from_script: bool = True,
) -> list[UserContent]:
    """Build the Taste-Blind, Director-Blind, Cast-Rich snapshot for the cached PLAY lane."""
    script = await story.read_script()
    lore = await story.list_lore()
    handoff = scene_handoff.strip() if scene_handoff else ""
    match_text = f"{prompt}\n{handoff}" if handoff and handoff != prompt.strip() else prompt
    active_cast = match_active_cast(
        lore,
        prompt_text=match_text,
        script=script if match_from_script else "",
        explicit_filenames=active_cast_filenames,
    )
    active_names = {item.filename for item in active_cast}

    cast_bodies = await _read_lore_bodies(story, [item.filename for item in active_cast], char_limit=ACTIVE_CAST_CHARACTERS)
    persona_body = await _read_optional_body(story, PERSONA_FILENAME)
    style_body = await _read_optional_body(story, STYLE_GUIDE_FILENAME)
    collab_body = await _read_optional_body(story, COLLABORATION_FILENAME)
    plan_body = await _read_optional_body(story, PLAN_FILENAME)

    play_mechanics = [mechanic for mechanic in mechanics if mechanic.id in _PLAY_MECHANIC_IDS]
    mechanic_sections = [await mechanic.snapshot_section(story) for mechanic in play_mechanics]

    hidden_from_index = active_names | NON_CAST_SEALED_FILENAMES | {PERSONA_FILENAME, STYLE_GUIDE_FILENAME, COLLABORATION_FILENAME, PLAN_FILENAME}
    other_lore = [item for item in lore if item.filename not in hidden_from_index]

    lines = [SNAPSHOT_OPEN, *_script_section(script)]
    if cast_bodies:
        lines.append(
            "Active cast sheets (people available in this setting — bring them onto the page only when they naturally cross "
            "the persona's path; never force a roll-call or name strangers before they are introduced; play each from their own gravity, grain, and live read):"
        )
        for filename, body in cast_bodies:
            lines.append(f"### {filename}\n{body}")
    else:
        lines.append("Active cast sheets: none loaded for this room yet.")
    if other_lore:
        lines.extend(_lore_section(other_lore))
    if persona_body is not None:
        lines.extend(_guide_section(PERSONA_FILENAME, persona_body))
    if style_body is not None:
        lines.extend(_guide_section(STYLE_GUIDE_FILENAME, style_body))
    lines.append(f"Play bounds (autonomy and content limits):\n{extract_play_bounds(collab_body)}")
    continuity = extract_play_continuity(plan_body)
    if continuity:
        lines.append(f"Current continuity and commitments:\n{continuity}")
    for section in mechanic_sections:
        lines.extend(section)
    if settled_inflection is not None:
        lines.append(render_settled_inflection(settled_inflection))
    if pulse_text and pulse_text.strip():
        lines.append(f"<director-pulse>\n{pulse_text.strip()}\n</director-pulse>")
    if handoff and handoff != prompt.strip():
        lines.append(
            "<scene-handoff>\n"
            "Table setup is complete (do not reply to OOC notes in chat). Play this scene move:\n"
            f"{handoff}\n"
            "</scene-handoff>"
        )
    lines.append(SNAPSHOT_CLOSE)
    return ["\n".join(lines), prompt]


async def table_turn_prompt(
    story: Story,
    prompt: str,
    mechanics: Sequence[Mechanic],
    *,
    recent_table_exchanges: Sequence[str] = (),
) -> list[UserContent]:
    """Build the full table-alignment snapshot for Lane 1 (TABLE/ALIGN)."""
    script = await story.read_script()
    lore = await story.list_lore()
    present = {item.filename for item in lore}
    guides = {
        name: await _read_optional_body(story, name)
        for name in (COLLABORATION_FILENAME, PLAN_FILENAME, STYLE_GUIDE_FILENAME, PERSONA_FILENAME, DIRECTOR_FILENAME)
        if name in present
    }
    taste = await story.read_taste()
    reactions: Sequence[Reaction] | str = ()
    try:
        reactions = await story.read_reactions()
    except ReactionLogError as error:
        reactions = str(error)

    clock_mechanics = [mechanic for mechanic in mechanics if mechanic.id == "clocks"]
    clock_sections = [await mechanic.snapshot_section(story) for mechanic in clock_mechanics]

    lines = [TABLE_SNAPSHOT_OPEN, *_script_section(script), *_lore_section(lore)]
    for name in (COLLABORATION_FILENAME, PLAN_FILENAME, STYLE_GUIDE_FILENAME, PERSONA_FILENAME, DIRECTOR_FILENAME):
        lines.extend(_guide_section(name, guides.get(name)))
    lines.extend(_taste_section(taste))
    lines.extend([f"The user's reactions cannot be read: {reactions}"] if isinstance(reactions, str) else render_reactions(reactions, now=len(paragraphs(script))))
    for section in clock_sections:
        lines.extend(section)
    if recent_table_exchanges:
        lines.append("Recent table exchanges:\n" + "\n".join(recent_table_exchanges))
    lines.append(TABLE_SNAPSHOT_CLOSE)
    return ["\n".join(lines), prompt]


async def stage_prompt(
    story: Story,
    prompt: str,
    mechanics: Sequence[Mechanic],
) -> str:
    """Build the Showrunner context for Lane 2 (STAGE/TRANSITION), including the full Cast Contrast Digest."""
    script = await story.read_script()
    lore = await story.list_lore()
    cast_files = [item.filename for item in lore if is_cast_sheet(item)]
    cast_bodies = await _read_lore_bodies(story, cast_files, char_limit=ACTIVE_CAST_CHARACTERS)

    director = await _read_optional_body(story, DIRECTOR_FILENAME)
    persona = await _read_optional_body(story, PERSONA_FILENAME)
    plan = await _read_optional_body(story, PLAN_FILENAME)
    collab = await _read_optional_body(story, COLLABORATION_FILENAME)

    stage_mechanics = [mechanic for mechanic in mechanics if mechanic.id in _PLAY_MECHANIC_IDS]
    mechanic_sections = [await mechanic.snapshot_section(story) for mechanic in stage_mechanics]

    lines = [*_script_section(script)]
    if cast_bodies:
        rendered_cast = "\n\n".join(f"### {filename}\n{body}" for filename, body in cast_bodies)
        if len(rendered_cast) > CONTRAST_DIGEST_CHARACTERS:
            rendered_cast = f"{rendered_cast[:CONTRAST_DIGEST_CHARACTERS]}… (use read_lore for additional sheets)"
        lines.append(f"Cast Contrast Digest (existing characters — differentiate new people organically against these):\n{rendered_cast}")
    else:
        lines.append("Cast Contrast Digest: no existing cast sheets yet.")
    if director is not None:
        lines.extend(_guide_section(DIRECTOR_FILENAME, director))
    if persona is not None:
        lines.extend(_guide_section(PERSONA_FILENAME, persona))
    if plan is not None:
        lines.extend(_guide_section(PLAN_FILENAME, plan))
    lines.append(f"Play bounds:\n{extract_play_bounds(collab)}")
    for section in mechanic_sections:
        lines.extend(section)
    lines.append(f"Incoming transition / user move:\n{prompt}")
    return "\n\n".join(lines)


async def inflection_prompt(
    story: Story,
    prompt: str,
    mechanics: Sequence[Mechanic],
    *,
    active_cast_filenames: Sequence[str] = (),
    inflection_focus: str = "",
) -> str:
    """Build the strictly Taste-Blind Actor Mind prompt for Lane 3b (INFLECTION)."""
    script = await story.read_script()
    lore = await story.list_lore()
    active_cast = match_active_cast(lore, prompt_text=prompt, script=script, explicit_filenames=active_cast_filenames)
    cast_bodies = await _read_lore_bodies(story, [item.filename for item in active_cast], char_limit=ACTIVE_CAST_CHARACTERS)
    persona = await _read_optional_body(story, PERSONA_FILENAME)

    play_mechanics = [mechanic for mechanic in mechanics if mechanic.id in _PLAY_MECHANIC_IDS]
    mechanic_sections = [await mechanic.snapshot_section(story) for mechanic in play_mechanics]

    tail = script[-INFLECTION_SCRIPT_CHARACTERS:] if len(script) > INFLECTION_SCRIPT_CHARACTERS else script
    lines = [f"Recent scene text:\n{tail or '(scene just starting)'}"]
    if cast_bodies:
        lines.append("Active cast sheets:\n" + "\n\n".join(f"### {filename}\n{body}" for filename, body in cast_bodies))
    else:
        lines.append("Active cast sheets: none yet.")
    if persona is not None:
        lines.append(f"Persona:\n{persona}")
    for section in mechanic_sections:
        lines.extend(section)
    if inflection_focus.strip():
        lines.append(f"Contested moment to adjudicate:\n{inflection_focus.strip()}")
    lines.append(f"User's move (what the persona actually just said or did):\n{prompt}")
    return "\n\n".join(lines)


async def prose_judge_prompt(
    story: Story,
    *,
    draft: str,
    user_prompt: str,
    active_cast_filenames: Sequence[str] = (),
    replacing: str | None = None,
) -> str:
    """Build the Taste-Blind, Director-Blind context for the pre-commit Prose Judge."""
    script = await story.read_script()
    lore = await story.list_lore()
    active_cast = match_active_cast(
        lore,
        prompt_text=f"{user_prompt}\n{draft}",
        script=script,
        explicit_filenames=active_cast_filenames,
    )
    cast_bodies = await _read_lore_bodies(story, [item.filename for item in active_cast], char_limit=ACTIVE_CAST_CHARACTERS)
    persona = await _read_optional_body(story, PERSONA_FILENAME)
    style = await _read_optional_body(story, STYLE_GUIDE_FILENAME)
    collab = await _read_optional_body(story, COLLABORATION_FILENAME)
    plan = await _read_optional_body(story, PLAN_FILENAME)

    tail = script[-PROSE_JUDGE_SCRIPT_CHARACTERS:] if len(script) > PROSE_JUDGE_SCRIPT_CHARACTERS else script
    lines = [
        f"User's latest message (match this language unless the user explicitly requested another):\n{user_prompt}",
        f"Recent script.md (before this draft):\n{tail or '(empty — opening beat)'}",
    ]
    if cast_bodies:
        lines.append("Active cast sheets (check for voice cloning, out-of-character behavior, or secret-contradicting props — never quote sealed filenames or secrets in your critique):\n" + "\n\n".join(f"### {filename}\n{body}" for filename, body in cast_bodies))
    if persona is not None:
        lines.append(f"### {PERSONA_FILENAME}\n{persona}")
    if style is not None:
        lines.append(f"### {STYLE_GUIDE_FILENAME}\n{style}")
    lines.append(f"Play bounds (autonomy and content limits):\n{extract_play_bounds(collab)}")
    continuity = extract_play_continuity(plan)
    if continuity:
        lines.append(f"Current continuity and commitments:\n{continuity}")
    if replacing is not None:
        lines.append(f"Existing excerpt being replaced:\n{replacing}")
    lines.append(f"Candidate draft to inspect BEFORE committing to script.md:\n{draft}")
    return "\n\n".join(lines)


async def maintenance_prompt(
    story: Story,
    *,
    user_prompt: str,
    active_cast_filenames: Sequence[str] = (),
    mechanics: Sequence[Mechanic] = (),
) -> str:
    """Build the Silent Editor context for Lane 4 (ASYNC MAINTENANCE)."""
    script = await story.read_script()
    lore = await story.list_lore()
    active_cast = match_active_cast(lore, prompt_text=user_prompt, script=script, explicit_filenames=active_cast_filenames)
    cast_bodies = await _read_lore_bodies(story, [item.filename for item in active_cast], char_limit=2400)
    persona = await _read_optional_body(story, PERSONA_FILENAME)
    style = await _read_optional_body(story, STYLE_GUIDE_FILENAME)
    plan = await _read_optional_body(story, PLAN_FILENAME)
    director = await _read_optional_body(story, DIRECTOR_FILENAME)
    pulse = await _read_optional_body(story, PULSE_FILENAME)

    clock_mechanics = [mechanic for mechanic in mechanics if mechanic.id == "clocks"]
    clock_sections = [await mechanic.snapshot_section(story) for mechanic in clock_mechanics]

    tail = script[-MAINTENANCE_SCRIPT_CHARACTERS:] if len(script) > MAINTENANCE_SCRIPT_CHARACTERS else script
    lines = [f"Latest user move:\n{user_prompt}", f"Recent script.md (ending):\n{tail or '(empty)'}"]
    if cast_bodies:
        rendered = []
        for filename, body in cast_bodies:
            word_count = len(body.split())
            rendered.append(f"### {filename} ({word_count} words)\n{body}")
        lines.append("Active cast sheets:\n" + "\n\n".join(rendered))
    if persona is not None:
        lines.append(f"### {PERSONA_FILENAME}\n{persona}")
    if style is not None:
        lines.append(f"### {STYLE_GUIDE_FILENAME}\n{style}")
    if plan is not None:
        lines.append(f"### {PLAN_FILENAME}\n{plan}")
    if director is not None:
        lines.append(f"### {DIRECTOR_FILENAME}\n{director}")
    if pulse is not None:
        lines.append(f"### {PULSE_FILENAME} (current)\n{pulse}")
    for section in clock_sections:
        lines.extend(section)
    return "\n\n".join(lines)


async def router_prompt(story: Story, prompt: str, *, mechanics: Sequence[Mechanic] = ()) -> str:
    """Build the compact classification input for the proactive router."""
    script = await story.read_script()
    lore = await story.list_lore()
    tail = script[-ROUTER_SCRIPT_CHARACTERS:] if len(script) > ROUTER_SCRIPT_CHARACTERS else script
    cast_index = [
        f"- {item.filename}: {item.summary or 'no summary'}"
        for item in lore
        if is_cast_sheet(item)
    ]
    clock_mechanics = [mechanic for mechanic in mechanics if mechanic.id == "clocks"]
    clock_sections = [await mechanic.snapshot_section(story) for mechanic in clock_mechanics]
    lines = [
        f"Recent script ending:\n{tail or '(empty)'}",
        "Cast sheets available:\n" + ("\n".join(cast_index) if cast_index else "(none)"),
    ]
    for section in clock_sections:
        lines.extend(section)
    lines.append(f"Incoming user message:\n{prompt}")
    return "\n\n".join(lines)


async def _read_optional_body(story: Story, filename: str) -> str | None:
    try:
        return lore_body(await story.read_lore(filename=filename))
    except LoreEditError:
        return None


async def _read_lore_bodies(story: Story, filenames: Sequence[str], *, char_limit: int) -> list[tuple[str, str]]:
    loaded: list[tuple[str, str]] = []
    for filename in filenames:
        body = await _read_optional_body(story, filename)
        if body is None:
            continue
        if len(body) > char_limit:
            body = f"{body[:char_limit]}… (cut here; read_lore shows the rest)"
        loaded.append((filename, body))
    return loaded


def _cast_matches_text(item: LoreFile, haystack: str) -> bool:
    stem_tokens = [token for token in _SLUG_WORDS.findall(Path(item.filename).stem.casefold()) if len(token) >= 2]
    if any(re.search(rf"\b{re.escape(token)}\b", haystack, re.IGNORECASE) for token in stem_tokens):
        return True
    if not item.keywords:
        return False
    keywords = [token.strip() for token in _KEYWORD_SPLIT.split(item.keywords) if len(token.strip()) >= 2]
    return any(re.search(rf"\b{re.escape(keyword)}\b", haystack, re.IGNORECASE) for keyword in keywords)
