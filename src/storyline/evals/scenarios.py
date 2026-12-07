"""Evaluation scenarios: a starting story and the user messages played against it, one turn at a time.

Scenarios live as YAML files in a scenarios directory; a scenario may name a seed story, a directory in the seeds
directory that is copied as the starting story. Scenarios carry expectations that are checked mechanically
(which turns should write prose or update lore) and notes that tell the judge what the scenario probes.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from storyline.presets import BUNDLED_PRESETS
from storyline.workspace.contracts import ReactionKind

SCENARIO_SUFFIX = ".yaml"


class ScenarioError(ValueError):
    """Raised when scenarios cannot be found or parsed."""


class ScenarioTurn(BaseModel):
    """One user message and what the turn is expected to change."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt: str = Field(min_length=1)
    writes: bool | None = None
    """True when the turn should change script.md, False when it should leave it alone, None when either is fine."""
    updates_lore: tuple[str, ...] = ()
    """Lore files the turn should create or change."""
    reaction: ReactionKind | None = None
    """Optional user reaction recorded on the story immediately after this turn finishes."""


class SimulatorConfig(BaseModel):
    """An LLM-driven user or player who responds turn by turn to what the writer produces."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str = Field(min_length=1)
    """Who the simulated user is and how they communicate (co-writing director or roleplay player)."""
    goal: str = Field(min_length=1)
    """What the simulated user pushes toward, tests, or probes across the session."""
    turns: int = Field(ge=1)
    """Total number of turns to play, including the opening prompt."""
    opening_prompt: str = Field(min_length=1)
    """Fixed first user message so runs start from the same premise."""
    reactions: dict[int, ReactionKind] = Field(default_factory=dict)
    """Optional 1-indexed turn numbers after which a liked or flat reaction is recorded on the story."""

    @model_validator(mode="after")
    def _reactions_within_turn_count(self) -> Self:
        out_of_range = [turn for turn in self.reactions if turn < 1 or turn > self.turns]
        if out_of_range:
            raise ValueError(f"Simulator reactions must be between 1 and {self.turns}, got {out_of_range}.")
        return self


class Scenario(BaseModel):
    """A story to start from and the turns (scripted or simulated) to play against it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    description: str
    turns: tuple[ScenarioTurn, ...] = ()
    simulator: SimulatorConfig | None = None
    """Adaptive user/player simulator for long-horizon sessions; mutually exclusive with scripted turns."""
    seed: str | None = None
    """Name of a directory in the seeds directory copied as the starting story; None starts from an empty story."""
    preset: str | None = None
    """Id of the bundled preset a seedless scenario's story is created as; None starts a co-writing story. A seed carries its own."""
    taste: str | None = None
    """Optional workspace taste.md profile seeded before turn 1 so the writer sees cross-story taste."""
    judge_notes: str = ""
    """What the scenario probes, shown to the judge."""

    @model_validator(mode="after")
    def _validate_scenario(self) -> Self:
        if bool(self.turns) == (self.simulator is not None):
            raise ValueError(f"Scenario {self.name} must define either turns or simulator, not both and not neither.")
        if self.preset is not None and self.seed is not None:
            raise ValueError(f"Scenario {self.name} names both a seed and a preset; a seed carries its own story.json.")
        if self.preset is not None and self.preset not in BUNDLED_PRESETS:
            raise ValueError(f"Scenario {self.name} names an unknown preset {self.preset!r}. Known presets: {', '.join(p.id for p in BUNDLED_PRESETS)}.")
        return self


def load_scenarios(scenarios_dir: Path, seeds_dir: Path, names: Sequence[str] = ()) -> list[Scenario]:
    """Load the named scenarios, or all of them, checking that every named seed exists."""
    available = {path.stem: path for path in sorted(scenarios_dir.glob(f"*{SCENARIO_SUFFIX}"))}
    if not available:
        raise ScenarioError(f"No scenarios found in {scenarios_dir}.")
    unknown = [name for name in names if name not in available]
    if unknown:
        raise ScenarioError(f"Unknown scenario: {', '.join(unknown)}. Available: {', '.join(available)}.")

    scenarios = [_load_scenario(available[name]) for name in (names or tuple(available))]
    for scenario in scenarios:
        if scenario.seed is not None and not (seeds_dir / scenario.seed).is_dir():
            raise ScenarioError(f"Scenario {scenario.name} names a missing seed: {seeds_dir / scenario.seed}")
    return scenarios


def _load_scenario(path: Path) -> Scenario:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ScenarioError(f"{path} must contain a mapping.")
        return Scenario.model_validate({"name": path.stem, **data})
    except (yaml.YAMLError, ValidationError) as error:
        raise ScenarioError(f"Invalid scenario {path}: {error}") from error
