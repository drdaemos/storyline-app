"""Pydantic AI writer agent."""

import hashlib
from collections.abc import Mapping
from pathlib import Path

from pydantic_ai import Agent
from pydantic_ai.capabilities import WebSearch
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings

from storyline.agent.models import resolve_model
from storyline.agent.writer_tools import WRITER_TOOLSET
from storyline.mechanics import Mechanic
from storyline.presets import Preset, PresetCatalog
from storyline.workspace import Story

DEFAULT_MODEL_NAME = "openrouter:meta/muse-spark-1.3"
WRITER_PROMPT_PATH = Path(__file__).with_name("prompts") / "writer.md"
WRITER_INSTRUCTIONS = WRITER_PROMPT_PATH.read_text(encoding="utf-8")
WRITER_SKILLS_PATH = Path(__file__).with_name("skills")
ROLEPLAY_PROMPTS_PATH = Path(__file__).with_name("roleplay") / "prompts"
SUBAGENT_PROMPT_PATHS = (
    Path(__file__).parent.parent / "mechanics" / "reviewer.md",
    Path(__file__).parent.parent / "mechanics" / "reader_agent.md",
)
WRITER_MAX_OUTPUT_TOKENS = 16_000
"""Output cap per model response, explicit so a large tool call is not cut off mid-JSON by a provider default."""
WRITER_REASONING_EFFORT = "medium"
"""Reasoning effort asked of OpenRouter models. Reasoning counts toward the output cap; on routes that budget reasoning
as a share of the cap, medium keeps it to about half, so the answer still fits."""


def prompt_version(instructions: str) -> str:
    """Return a short stable identifier for a set of instructions, to tell prompt variants apart."""
    return hashlib.sha256(instructions.encode("utf-8")).hexdigest()[:10]


def writer_prompt_version(instructions: str, preset: Preset) -> str:
    """Return a short stable identifier for the core instructions together with a preset's layer."""
    return prompt_version("\n\n".join((instructions, preset.layer)))


def _directory_parts(directory: Path) -> list[str]:
    return [f"{path.relative_to(directory).as_posix()}\n{path.read_text(encoding='utf-8')}" for path in sorted(directory.rglob("*")) if path.is_file()]


def catalog_prompt_version(
    instructions: str,
    presets: PresetCatalog,
    mechanics: Mapping[str, Mechanic],
    *,
    core_skills: Path = WRITER_SKILLS_PATH,
) -> str:
    """Return a short stable identifier for everything a run of any bundled story kind is prompted with.

    Includes core instructions, core skills, every preset's layer/review checklist/skills, every registered mechanic's
    prompt and skills, and sub-agent prompts (reviewer and cold reader).
    """
    parts = [instructions, *_directory_parts(core_skills)]
    for preset in sorted(presets, key=lambda item: item.id):
        parts += [preset.id, preset.layer, preset.review_checklist or ""]
        if preset.skills_dir is not None:
            parts += _directory_parts(preset.skills_dir)
    for mechanic_id in sorted(mechanics):
        mechanic = mechanics[mechanic_id]
        parts.append(f"{mechanic_id}\n{mechanic.prompt}")
        if mechanic.skills_dir is not None:
            parts += _directory_parts(mechanic.skills_dir)
    for path in SUBAGENT_PROMPT_PATHS:
        if path.is_file():
            parts.append(f"{path.name}\n{path.read_text(encoding='utf-8')}")
    if ROLEPLAY_PROMPTS_PATH.is_dir():
        parts += _directory_parts(ROLEPLAY_PROMPTS_PATH)
    return prompt_version("\n\n".join(parts))


def create_writer_agent(
    *,
    model_name: str = DEFAULT_MODEL_NAME,
    model: Model | str | None = None,
    instructions: str = WRITER_INSTRUCTIONS,
) -> Agent[Story, str]:
    """Create an agent that can edit one story through the story boundary."""
    resolved = model if model is not None else resolve_model(model_name)
    return Agent(
        resolved,
        name="storyline_writer",
        deps_type=Story,
        instructions=instructions,
        toolsets=[WRITER_TOOLSET],
        capabilities=[WebSearch()],
        model_settings=OpenRouterModelSettings(max_tokens=WRITER_MAX_OUTPUT_TOKENS, openrouter_reasoning={"effort": WRITER_REASONING_EFFORT}),
    )
