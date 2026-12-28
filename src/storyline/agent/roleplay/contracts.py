"""Structured contracts shared across the roleplay orchestrator's router and side-agents."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from storyline.mechanics.oracle import Odds

type RouteLane = Literal["table", "mixed_table_then_play", "transition", "play_inflection", "play"]
type ProportionalityLevel = Literal["ordinary", "notable", "loaded"]
type SlopCategory = Literal[
    "tone_labeling",
    "attention_seeking_npc",
    "unrequested_language",
    "continuity_or_logic",
    "mystery_box_or_hook",
    "pov_or_roll_call",
    "stock_ai_prose",
    "autonomy_or_freeze",
]


class RouteDecision(BaseModel):
    """Proactive routing decision for one incoming roleplay turn."""

    model_config = ConfigDict(frozen=True)

    lane: RouteLane = Field(description="Which lane handles this message.")
    active_cast: list[str] = Field(
        default_factory=list,
        description="Sealed cast-sheet filenames (e.g. 'sealed/val.md') present in or directly bearing on this turn, at most 5.",
    )
    inflection_focus: str = Field(
        default="",
        description="When lane is play_inflection, one short line naming what social tension, boundary, bluff, or status move is contested.",
    )
    reason: str = Field(default="", description="Brief classification rationale.")


class NpcReaction(BaseModel):
    """One present NPC's honest, taste-blind internal read and committed move on an inflection turn."""

    model_config = ConfigDict(frozen=True)

    character: str = Field(description="The NPC's name.")
    proportionality: ProportionalityLevel = Field(
        description="How ordinary vs. notable the persona's actual action was: ordinary (table stakes/casual), notable (stands out), or loaded (real heat/stakes/breach)."
    )
    internal_read: str = Field(
        description="How the persona's move landed through this character's own worldview, mood, and blind spots (1-2 sentences; misreads allowed)."
    )
    status_move: str = Field(
        description="Their social/status response: e.g. hold ground, challenge, deflect, cool off, disengage, brush past, or open slightly (and why)."
    )
    concrete_move: str = Field(
        description="What they concretely say, refuse, keep doing, or initiate in this beat — at grounded human temperature."
    )


class PendingRoll(BaseModel):
    """An oracle roll requested by the Actor Mind when a contested outcome is genuinely undecided by the cast sheets."""

    model_config = ConfigDict(frozen=True)

    question: str = Field(min_length=1, description="Yes/no question phrased so both answers move the scene somewhere real.")
    odds: Odds = Field(description="Honest odds from the fiction: almost certain, likely, even, unlikely, or small chance.")


class InflectionDecision(BaseModel):
    """Committed pre-prose actor decisions for a contested roleplay beat."""

    model_config = ConfigDict(frozen=True)

    reactions: list[NpcReaction] = Field(
        default_factory=list,
        description="Honest reactions for each NPC actively involved in this beat.",
    )
    bystander_presence: str = Field(
        default="",
        description="What other people in the room/scene are doing so they remain real rather than conveniently evaporating.",
    )
    roll: PendingRoll | None = Field(
        default=None,
        description="Optional single oracle roll when an outcome is genuinely contested and not settled by cast sheets.",
    )


class SettledInflection(BaseModel):
    """An inflection decision together with its code-rolled oracle outcome, ready to constrain PLAY."""

    model_config = ConfigDict(frozen=True)

    decision: InflectionDecision
    roll_question: str | None = None
    roll_odds: Odds | None = None
    roll_result: str | None = None


class ProseIssue(BaseModel):
    """One concrete, verbatim-quoted slop or continuity defect caught in a candidate draft beat."""

    model_config = ConfigDict(frozen=True)

    category: SlopCategory = Field(description="Which concrete defect class this excerpt exhibits.")
    quote: str = Field(min_length=1, description="Exact verbatim excerpt copied from the candidate draft.")
    why: str = Field(min_length=1, description="One plain sentence explaining what makes this excerpt slop or inconsistent.")
    fix: str = Field(min_length=1, description="Concrete surgical fix: cut the line, remove the tone label, stay in the user's language, or fix the contradiction.")


class ProseVerdict(BaseModel):
    """Pre-commit prose judge verdict on a candidate PLAY draft."""

    model_config = ConfigDict(frozen=True)

    verdict: Literal["pass", "revise"] = Field(description="Default to 'pass'; return 'revise' only for concrete, quotable slop or continuity defects.")
    issues: list[ProseIssue] = Field(
        default_factory=list,
        max_length=4,
        description="Required when verdict is 'revise'; at most 4 concrete, quoted issues ordered worst first.",
    )

    @model_validator(mode="after")
    def _revise_requires_issues(self) -> Self:
        if self.verdict == "revise" and not self.issues:
            raise ValueError("A 'revise' verdict must list at least one concrete quoted issue.")
        return self


class TableHandoff(BaseModel):
    """Signal from TABLE/ALIGN that the table setup or OOC update is complete and the turn should enter play immediately."""

    model_config = ConfigDict(frozen=True)

    stage_needed: bool = Field(
        default=True,
        description="True when Stage should prepare the scene/cast before Play writes; False to go straight to Play.",
    )
    ic_prompt: str = Field(
        default="",
        description="The in-character move or opening prompt to execute in the scene.",
    )


class MaintenanceOutcome(BaseModel):
    """Summary of what the out-of-band Silent Editor changed after a play turn."""

    model_config = ConfigDict(frozen=True)

    lore_changed: bool = False
    clocks_changed: bool = False
    pulse_written: bool = False


class SideToolRecord(BaseModel):
    """A sealed tool or judge call executed by a roleplay side-agent (e.g. code-rolled oracle or prose judge) for evals/observability."""

    model_config = ConfigDict(frozen=True)

    name: str
    arguments: str
    result: str | None = None
