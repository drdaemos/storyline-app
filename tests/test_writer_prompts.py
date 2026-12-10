"""Tests for the writer's core prompt, its skills and how they are wired into the agent."""

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from pydantic_ai import ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel

from storyline.agent import WRITER_INSTRUCTIONS, assemble, create_writer_agent
from storyline.agent.story_context import TASTE_CHARACTERS, story_snapshot
from storyline.agent.writer import ROLEPLAY_PROMPTS_PATH, WRITER_MAX_OUTPUT_TOKENS, WRITER_PROMPT_PATH, WRITER_REASONING_EFFORT, WRITER_SKILLS_PATH
from storyline.presets import BUNDLED_PRESETS, DEFAULT_PRESET_ID, PRESETS_PATH
from storyline.registry import MECHANICS
from storyline.workspace import AgendaItem, LoreFile
from storyline.workspace.file_story import FileStory
from storyline.workspace.taste import TASTE_CHARACTERS as WORKSPACE_TASTE_CHARACTERS

REPOSITORY_ROOT = Path(__file__).parent.parent
SKILL_NAMES = ("assess-request", "research", "develop-element", "outline", "write-scene", "revise")


MECHANICS_PATH = Path(MECHANICS["sealed"].prompt_path or "").parent
GUIDANCE_FILES = [
    WRITER_PROMPT_PATH,
    *sorted(WRITER_SKILLS_PATH.glob("*/SKILL.md")),
    *sorted(PRESETS_PATH.glob("*/preset.md")),
    *sorted(PRESETS_PATH.glob("*/skills/*/SKILL.md")),
    *sorted(MECHANICS_PATH.glob("*.md")),
    *sorted(MECHANICS_PATH.glob("*/skills/*/SKILL.md")),
    *sorted(ROLEPLAY_PROMPTS_PATH.glob("*.md")),
]


def _skill_files() -> list[Path]:
    return sorted(WRITER_SKILLS_PATH.glob("*/SKILL.md"))


def _frontmatter(path: Path) -> tuple[dict[str, object], str]:
    _, header, body = path.read_text(encoding="utf-8").split("---\n", 2)
    parsed = yaml.safe_load(header)
    assert isinstance(parsed, dict)
    return parsed, body


def test_every_expected_skill_exists_with_matching_frontmatter() -> None:
    assert [path.parent.name for path in _skill_files()] == sorted(SKILL_NAMES)
    for path in _skill_files():
        header, body = _frontmatter(path)
        assert header["name"] == path.parent.name
        assert isinstance(header["description"], str) and header["description"].strip()
        assert body.strip()


def test_core_prompt_names_the_fixed_role_files_and_agenda_tools() -> None:
    for expected in ("script.md", "plan.md", "style.md", "collaboration.md", "set_agenda", "update_agenda_item", "load_capability"):
        assert expected in WRITER_INSTRUCTIONS


def test_core_prompt_points_at_every_skill() -> None:
    for name in SKILL_NAMES:
        assert name in WRITER_INSTRUCTIONS


def test_reply_guidance_keeps_prose_on_the_page_and_avoids_overexplaining() -> None:
    reply_guidance = WRITER_INSTRUCTIONS.split("## Replies\n", 1)[1].split("\n## ", 1)[0].lower()

    assert "script.md" in reply_guidance
    assert "overexplain" in reply_guidance
    assert "summarize" in reply_guidance


@pytest.mark.parametrize("path", GUIDANCE_FILES, ids=lambda path: f"{path.parent.name}/{path.name}")
def test_writer_guidance_avoids_request_recaps(path: Path) -> None:
    guidance = path.read_text(encoding="utf-8")
    recap_request = re.compile(
        r"\b(?:restate|paraphrase|recap)\b"
        r"|\b(?:state|say|explain)\b[^.\n]*\b(?:how|what)\b[^.\n]*\b(?:understood|heard)\b"
        r"|\bwhat (?:i|you)(?:'ve| have)? heard\b",
        re.IGNORECASE,
    )

    assert recap_request.search(guidance) is None, f"{path} asks for a request recap"


@pytest.mark.parametrize("path", [WRITER_PROMPT_PATH, *sorted(WRITER_SKILLS_PATH.glob("*/SKILL.md"))])
def test_writer_guidance_avoids_requests_to_expose_thinking(path: Path) -> None:
    guidance = path.read_text(encoding="utf-8")
    exposure_request = re.compile(
        r"\b(?:show|see|follow|bring|carry|reproduce|reveal|expose|print|write out|include)\b[^.\n]*\b(?:reasoning|thinking|thought process|chain[- ]of[- ]thought|scratchpad)\b"
        r"|\b(?:reasoning|thinking|thought process)\b[^.\n]*\bvisible\b",
        re.IGNORECASE,
    )

    assert exposure_request.search(guidance) is None, f"{path.name} asks for a thinking transcript"


async def _run_with_default_assembly(tmp_path: Path, respond: Callable[[list[ModelMessage], AgentInfo], ModelResponse]) -> None:
    assembly = assemble(BUNDLED_PRESETS.get(DEFAULT_PRESET_ID))
    await create_writer_agent().run("Hi.", deps=FileStory(tmp_path), model=FunctionModel(respond), capabilities=list(assembly.capabilities))


@pytest.mark.asyncio
async def test_writer_offers_load_capability_with_each_skill_in_the_catalog(tmp_path: Path) -> None:
    tool_names: list[str] = []
    catalog: list[str] = []

    def respond(_: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        tool_names[:] = [tool.name for tool in info.function_tools]
        catalog[:] = [str(info.instructions)]
        return ModelResponse(parts=[TextPart(content="Ready.")])

    await _run_with_default_assembly(tmp_path, respond)

    assert "load_capability" in tool_names
    for name in SKILL_NAMES:
        header, _ = _frontmatter(WRITER_SKILLS_PATH / name / "SKILL.md")
        assert str(header["description"]) in catalog[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", SKILL_NAMES)
async def test_loading_a_skill_returns_its_instructions(tmp_path: Path, name: str) -> None:
    returned: list[str] = []

    def respond(messages: list[ModelMessage], _: AgentInfo) -> ModelResponse:
        returned[:] = [str(part.content) for message in messages if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, ToolReturnPart)]
        if not returned:
            return ModelResponse(parts=[ToolCallPart(tool_name="load_capability", args={"id": name})])
        return ModelResponse(parts=[TextPart(content="Loaded.")])

    await _run_with_default_assembly(tmp_path, respond)

    _, body = _frontmatter(WRITER_SKILLS_PATH / name / "SKILL.md")
    assert returned
    assert body.strip().splitlines()[0] in returned[0]


@pytest.mark.asyncio
async def test_writer_asks_for_a_reasoning_effort_that_leaves_room_for_the_answer(tmp_path: Path) -> None:
    observed: list[object] = []

    def respond(_: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        observed.append((info.model_settings or {}).get("openrouter_reasoning"))
        return ModelResponse(parts=[TextPart(content="Ready.")])

    await create_writer_agent().run("Hi.", deps=FileStory(tmp_path), model=FunctionModel(respond))

    assert observed == [{"effort": WRITER_REASONING_EFFORT}]


@pytest.mark.asyncio
async def test_writer_caps_output_tokens(tmp_path: Path) -> None:
    observed: list[int | None] = []

    def respond(_: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        observed.append(info.model_settings.get("max_tokens") if info.model_settings else None)
        return ModelResponse(parts=[TextPart(content="Ready.")])

    await create_writer_agent().run("Hi.", deps=FileStory(tmp_path), model=FunctionModel(respond))

    assert observed == [WRITER_MAX_OUTPUT_TOKENS]


@pytest.mark.asyncio
async def test_custom_instructions_still_replace_the_core_prompt(tmp_path: Path) -> None:
    seen: list[str] = []

    def respond(_: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(str(info.instructions))
        return ModelResponse(parts=[TextPart(content="Ready.")])

    await create_writer_agent(instructions="Variant prompt.").run("Hi.", deps=FileStory(tmp_path), model=FunctionModel(respond))

    assert "Variant prompt." in seen[0]
    assert WRITER_INSTRUCTIONS not in seen[0]


# Author-led work: the writer owns engagement and brings committed work rather than menus.

SETUP_SKILLS = [WRITER_SKILLS_PATH / "assess-request" / "SKILL.md", PRESETS_PATH / "roleplay" / "skills" / "assess-request" / "SKILL.md"]


def _section(heading: str) -> str:
    return WRITER_INSTRUCTIONS.split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]


def test_core_prompt_frames_freeform_play_partner_stance_and_craft_instincts() -> None:
    how = _section("How this works").lower()
    ways = _section("Ways into a story").lower()
    grip = _section("What makes a story grip").lower()

    assert "tool" in how and "play" in how and "menu" in how
    assert "flat" in ways and "template" in ways
    assert len(re.findall(r"(?m)^- \*\*", grip)) >= 4
    assert "subtext" in grip and "common sense" in grip


def test_trust_has_no_options_level_and_keeps_asking_for_kinds_the_user_claims() -> None:
    levels = re.findall(r"(?m)^- ([a-z ]+):", _section("Working together"))

    assert levels == ["decide quietly", "decide and tell", "propose", "ask first"]


@pytest.mark.parametrize("preset_id", sorted(preset.id for preset in BUNDLED_PRESETS))
def test_no_preset_starts_a_kind_of_decision_at_options(preset_id: str) -> None:
    starting = next(sentence for sentence in BUNDLED_PRESETS.get(preset_id).layer.split("\n") if sentence.startswith("The starting kinds of decision"))

    assert not re.search(r"\boptions\b", starting)


@pytest.mark.parametrize("path", SETUP_SKILLS, ids=lambda path: path.parent.parent.parent.name)
def test_setup_skills_offer_freeform_opening_moves_and_mention_research_and_reader(path: Path) -> None:
    _, body = _frontmatter(path)

    assert "research" in body.lower()
    assert "request_reading" in body
    assert "menu" in body.lower()


@pytest.mark.skipif(shutil.which("git") is None or not (REPOSITORY_ROOT / ".git").exists(), reason="needs a git checkout")
@pytest.mark.parametrize("path", [*sorted(WRITER_SKILLS_PATH.glob("*/SKILL.md")), *sorted(PRESETS_PATH.glob("*/skills/*/SKILL.md"))], ids=lambda path: path.parent.name)
def test_no_skill_is_ignored_by_git_so_every_one_ships(path: Path) -> None:
    ignored = subprocess.run(["git", "check-ignore", "--quiet", str(path)], cwd=REPOSITORY_ROOT, check=False)

    assert ignored.returncode == 1, f"{path} is ignored by git and would not be deployed"


# Taste, reactions, subtext, plausibility and open content


def test_core_prompt_explains_the_taste_profile_and_reactions() -> None:
    files = _section("The story's files")
    reactions = _section("Reactions")

    assert "taste.md" in files and "write_taste" in files
    assert "flat" in reactions and "liked" in reactions


def test_the_craft_lens_covers_subtext_relationships_and_earned_movement() -> None:
    grip = _section("What makes a story grip").lower()

    assert "restraint" in grip and "subtext" in grip
    assert "relationship" in grip
    assert "contrived" in grip


@pytest.mark.parametrize("path", [WRITER_SKILLS_PATH / "write-scene" / "SKILL.md", PRESETS_PATH / "roleplay" / "skills" / "write-scene" / "SKILL.md"], ids=lambda path: path.parent.parent.parent.name)
def test_scene_skills_emphasize_subtext_and_grounded_character_behaviour(path: Path) -> None:
    _, body = _frontmatter(path)

    assert "subtext" in body.lower() and ("restraint" in body.lower() or "common sense" in body.lower())


def test_the_roleplay_reviewer_checks_for_plausibility_and_repeated_beats() -> None:
    checklist = (PRESETS_PATH / "roleplay" / "review.md").read_text(encoding="utf-8")

    assert re.search(r"(?m)^- .*\b(?:repeat|replay)", checklist)
    assert re.search(r"(?m)^- .*\bcommon sense", checklist)


def test_the_cold_reader_flags_contrivance_without_penalizing_slow_burn() -> None:
    reader_prompt = (MECHANICS_PATH / "reader_agent.md").read_text(encoding="utf-8").lower()

    assert "contrived" in reader_prompt
    assert "slow" in reader_prompt


def test_the_craft_lens_defaults_to_bold_and_open_content() -> None:
    grip = _section("What makes a story grip")

    assert "open by default" in grip and "Bold" in grip


def test_the_agenda_is_a_work_plan_of_short_steps() -> None:
    files = _section("The story's files")
    steps = _section("Short steps and the agenda").lower()

    assert "work plan" in files and "plan.md" in files
    assert "reasoning" in steps and "budget" in steps
    assert "split" in steps


def test_story_snapshot_highlights_keyword_matched_lore_and_respects_lean_flags() -> None:
    assert TASTE_CHARACTERS == WORKSPACE_TASTE_CHARACTERS
    lore = (
        LoreFile("plan.md", "Plan.", "harbour, plan"),
        LoreFile("harbour.md", "The fog-bound north quay.", "harbour, quay"),
        LoreFile("sealed/vera.md", "Vera's double game.", "vera, guild", sealed=True),
        LoreFile("mountain.md", "Distant peaks.", "alpine, snow"),
    )
    snapshot = story_snapshot(
        "The boat bumped the quay in the fog.",
        lore=lore,
        prompt_text="What is Vera hiding?",
        taste="Grounded prose.",
        agenda=(AgendaItem(title="Draft scene"),),
        registry=MECHANICS,
    )
    assert "Relevant lore" in snapshot
    lines = snapshot.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Relevant lore"))
    relevant_lines: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("- "):
            break
        relevant_lines.append(line)
    relevant_section = "\n".join(relevant_lines)
    assert "harbour.md" in relevant_section
    assert "sealed/vera.md" in relevant_section
    assert "plan.md" not in relevant_section
    assert "mountain.md" not in relevant_section

    lean = story_snapshot(
        "The boat bumped the quay.",
        lore=lore,
        taste=None,
        agenda=(AgendaItem(title="Draft scene"),),
        registry=MECHANICS,
        include_reactions=False,
        include_agenda=False,
        include_available_mechanics=False,
    )
    assert "taste.md" not in lean
    assert "Agenda:" not in lean
    assert "Available mechanics" not in lean
