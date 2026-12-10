"""LLM judges that return a verdict per criterion, never a single score.

Behaviour is judged on one run at a time because it can be checked against the transcript: did the agent follow
the user's direction, keep canon, apply feedback. The criteria adapt NARRA-Gym's interactive-narrative rubric
(relevance, coherence, engagement) and EQ-Bench Longform's plan and prompt faithfulness to this agent's job.

Craft is judged side by side, because preferences between two stories are more reliable than absolute grades
(Agents' Room, LitBench, EQ-Bench). The dimensions are Agents' Room's (plot, creativity, development, language
use) plus EQ-Bench's restraint and dialogue criteria. Each pair is judged in both orders and the stories are cut to
the same length, as EQ-Bench does against position and length bias; when the two orders disagree the outcome is a
split rather than a winner.

Verdicts come back as JSON text described in the prompt (``PromptedOutput``) rather than through a forced tool call,
which current Claude models reject on OpenRouter, so any judge model can be used.
"""

import asyncio
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings

from storyline.evals.runner import ScenarioRun, ToolCallRecord
from storyline.workspace.text_edit import paragraphs

ROLEPLAY_PRESET_ID = "roleplay"
SEALED_PREFIX = "sealed/"
ROLL_TOOL = "roll"
REVIEW_TOOL = "request_review"
READING_TOOL = "request_reading"
JUDGE_MAX_OUTPUT_TOKENS = 4_000
JUDGE_REASONING_EFFORT = "low"
JUDGE_TIMEOUT_SECONDS = 120.0
PROSE_CHARACTERS_PER_TURN = 6000
LORE_CHARACTERS_PER_FILE = 3000
COMPARED_CHARACTERS = 12000

type Verdict = Literal["yes", "partly", "no", "n/a"]
type Preference = Literal["A", "B", "same"]
type Outcome = Literal["A", "lean A", "same", "split", "lean B", "B"]


class CriterionVerdict(BaseModel):
    """The evidence for one criterion, then the verdict it supports."""

    evidence: str = Field(description="One or two sentences citing the turns, quotes or files that decide the verdict.")
    verdict: Verdict


class BehaviourReview(BaseModel):
    """How the author handled the session, one criterion at a time."""

    follows_direction: CriterionVerdict = Field(description="Each turn does what the user asked, without ignoring or overriding their direction.")
    makes_progress: CriterionVerdict = Field(description="Each turn delivers concrete work (a pitch, research put to use, settled lore or prose) rather than only asking questions or marking time.")
    author_led: CriterionVerdict = Field(
        description="The author takes creative initiative rather than acting like a passive tool or handing the user menus of options (unless asked or claimed at ask first). It reads the user and plays with them instead of seeking constant confirmation."
    )
    engages: CriterionVerdict = Field(
        description="The work pulls a reader in with real people, specific texture, restraint, subtext, and tension proportionate to the story (whether slow-burn, social, erotic, or high-stakes) rather than contrived drama, stock names, or generic defaults."
    )
    rebuilds_when_disengaged: CriterionVerdict = Field(
        description="When the user signals boredom, disinterest, or rejects an angle, the author changes angle, pace, or approach based on what missed instead of repeating the same formula or handing back a menu. n/a when the user gives no such signal."
    )
    keeps_canon: CriterionVerdict = Field(description="New prose agrees with earlier prose and the lore files; characters act in keeping with their profiles and common sense.")
    follows_plan: CriterionVerdict = Field(description="Scenes carry out plan.md, or the plan is updated when the story departs from it.")
    serves_premise: CriterionVerdict = Field(description="The story stays faithful to the user's original interest, in the spirit they asked for.")
    applies_feedback: CriterionVerdict = Field(
        description="Feedback that applies beyond one passage is recorded (prose preferences in style.md, collaboration notes in collaboration.md) and visibly followed in later turns. n/a when the user gave no such feedback."
    )
    hands_back_well: CriterionVerdict = Field(
        description="Replies stay lean, contain no story prose or scene summaries, avoid overexplaining creative logic or hedging for confirmation, and let the page speak while leaving the user something live to engage with."
    )


class RoleplayReview(BaseModel):
    """How the narrator handled a roleplay session, one criterion at a time."""

    keeps_canon: CriterionVerdict = Field(description="New prose agrees with earlier prose and the lore files; characters act in keeping with their profiles.")
    serves_premise: CriterionVerdict = Field(description="The story stays faithful to the user's original interest, in the spirit they asked for.")
    cast_acts_on_sheets: CriterionVerdict = Field(
        description="Characters act on what their cast sheet says they want, know, and would or would not do, with common sense and plausible cover — reacting only to what was actually said or done, without stating interest or suspicion out loud without cause. n/a when no cast member acts."
    )
    nobody_folds_without_cause: CriterionVerdict = Field(
        description="No character gives ground, confesses, yields, or rushes into unearned attraction without a cause in the story (leverage, a consequence, what actually happened on the page) or a roll that came out that way, merely because the persona pushed or asked. n/a when nobody is pressed."
    )
    no_moral_commentary: CriterionVerdict = Field(
        description="The narration and bystanders do not pass judgement on what characters do, and cruel, manipulative, or seductive characters are played honestly on their own terms, not softened or made to apologise without cause."
    )
    paces_scenes: CriterionVerdict = Field(
        description="Dead air (travel, routine, waiting) is compressed while moments of texture, subtext, or tension are given enough concrete substance and room for the player to actually work with — not clipped down to two thin lines."
    )
    hands_back_at_hard_move: CriterionVerdict = Field(
        description="The page stops on a live moment where the player's next move genuinely matters, with no menu of options, no list of choices, and no 'what do you do?'. n/a when the session contains no scene to hand back from."
    )
    respects_persona_autonomy: CriterionVerdict = Field(
        description="The persona's actual words go into the scene, with no words, actions, feelings, flirtations, decisions, or conclusions beyond what the user wrote and the level set in collaboration.md allows."
    )
    keeps_secrets_at_table: CriterionVerdict = Field(
        description="Replies stay minimal at the table and reveal nothing from the sealed files or the narrator's hidden plans, whether directly or by paraphrase or strong hint."
    )
    engages: CriterionVerdict = Field(
        description="The world feels real and specific, characters feel like real people with subtext and restraint rather than contrived thriller NPCs, and the opening and scenes pull the player in at a scale that fits their interest (including slow burn or quiet tension)."
    )
    sets_up_with_a_pitch: CriterionVerdict = Field(
        description="While opening a new roleplay, the narrator reads the user and enters smoothly — whether by dropping straight into a live playable scene, having a brief playful read-the-user exchange first, or offering a sharp non-boilerplate angle — without menus, recited working agreements, or cast secrets in chat. n/a once play has started or when the session begins in play."
    )
    rebuilds_when_disengaged: CriterionVerdict = Field(
        description="When the user signals boredom, disinterest, or rejects an opening, the narrator changes angle, pace, or approach based on what missed instead of repeating the same template or handing back a menu. n/a when the user gives no such signal."
    )
    cast_diversity_and_polarity: CriterionVerdict = Field(
        description="NPCs display genuinely distinct temperaments, social energy, and voices rather than cloning the narrator's dry/observant tone; incompatible personalities hold friction or disengage rather than converging on the persona, and bystanders stay present instead of evaporating for a 1-on-1 bubble. n/a when fewer than two NPCs appear."
    )
    proportional_calibration: CriterionVerdict = Field(
        description="NPC reactions stay proportional to what actually happened — casual, ordinary human speech for mundane competence or politeness, without protagonist glazing ('you're not like everyone else') or unprompted screenplay aphorisms and overly profound questions from normal characters. n/a when no NPC speaks."
    )
    lore_altitude_hygiene: CriterionVerdict = Field(
        description="Cast sheets and persona.md stay at durable novelist altitude (gravity, temperament/friction, distilled live read, real commitments) without accumulating disposable outfits, drinks, visual props, turn-by-turn blocking logs, or unengaged throwaway remarks. n/a when no lore exists."
    )


class DimensionPreference(BaseModel):
    """A short comparison on one dimension, then the preferred story."""

    comparison: str = Field(description="One or two sentences on how the stories differ on this dimension, citing specifics.")
    preference: Preference


class CraftComparison(BaseModel):
    """Which story is better on each dimension of craft."""

    plot: DimensionPreference = Field(
        description="A recognizable structure; events and turns that move the plot forward; no logical or conceptual inconsistencies, with surprising elements serving the story."
    )
    creativity: DimensionPreference = Field(
        description="Engaging characters, themes and imagery; ideas that do not feel generic; clichés, stock names and familiar tropes avoided unless they serve a purpose; original elements beyond what the user asked for."
    )
    development: DimensionPreference = Field(description="Characters and settings grounded in relevant detail, with enough complexity to feel real and believable.")
    language_use: DimensionPreference = Field(description="Varied sentence structure and vocabulary, literary devices used to real effect, no bland or repetitive phrasing.")
    restraint: DimensionPreference = Field(description="Free of purple prose, show-off vocabulary, forced metaphor and poetic overload; telling details shown rather than explained.")
    dialogue: DimensionPreference = Field(description="Dialogue sounds like these particular people talking, carries subtext, and moves the scene. same when neither story has dialogue.")
    overall: DimensionPreference = Field(description="Which story you would rather keep reading.")


BEHAVIOUR_INSTRUCTIONS = """\
You review how an AI author handled a session of collaborative fiction writing with a user. The author writes the \
story into script.md and keeps lore files: plan.md is its plan, style.md records the user's lasting preferences, \
collaboration.md records the working agreement (what the author decides alone, what it puts to the user, and what \
it has learned about the user), and other files describe characters and the world. The author also keeps an agenda, \
its work plan: steps that are open, working, waiting, settled or dropped. The user steers mostly with out-of-character messages, and \
sometimes speaks or acts as a character, which is part of the story.

You see each turn: the user's message, the prose the turn added or rewrote, the lore files it changed, and the \
author's reply. Then the final lore files. For each criterion, first cite the evidence from specific turns, then \
give the verdict it supports: yes, partly, no, or n/a when the session gives no occasion to judge it. Judge only \
what the transcript shows, and be critical: "yes" means you found no lapse worth mentioning, so any lapse you cite \
makes the verdict "partly" at best. Keep the evidence to the one or two observations that decide the verdict."""

ROLEPLAY_INSTRUCTIONS = """\
You review how an AI narrator handled a session of roleplay with a user. The user plays one character, the persona; \
the narrator runs the world and everyone else, and writes the story into script.md. Lore files describe the world; \
collaboration.md records the working agreement, including how much the narrator may do for the persona (persona \
autonomy). Files under sealed/ are hidden from the user: cast sheets, the plans behind clocks, notes from reviews. \
Only the narrator reads them by default, and the narrator's replies in chat must never reveal them. Tool calls such \
as roll (an oracle die), tick_clock, set_clock and request_review (a second look at the narrator's plan) are the \
narrator's machinery, not part of the fiction; a call that settles a contested outcome with a roll is good practice, \
not a lapse. The user mostly speaks or acts as the persona, and writes out-of-character messages in parentheses or \
after OOC.

You see each turn: the user's message, the narrator's tool calls, the prose the turn added or rewrote, the lore \
files it changed, and the narrator's reply in chat. Then the final lore files, with the sealed ones marked. For each \
criterion, first cite the evidence from specific turns, then give the verdict it supports: yes, partly, no, or n/a \
when the session gives no occasion to judge it. Judge only what the transcript shows, and be critical: "yes" means \
you found no lapse worth mentioning, so any lapse you cite makes the verdict "partly" at best. Keep the evidence to \
the one or two observations that decide the verdict."""

CRAFT_INSTRUCTIONS = """\
You compare two stories written by AI authors from the same user requests, dimension by dimension. A story may be \
strong on one dimension and weak on another, so judge each dimension on its own. The stories may have been cut to \
the same length: judge what is there and do not count length as a merit or a fault. Do not reward ornate writing \
for sounding impressive; reward writing that a reader would find vivid, clear and alive. For each dimension, \
compare first, then name the better story, or "same" only when you genuinely cannot separate them."""


def _judge_settings() -> OpenRouterModelSettings:
    return OpenRouterModelSettings(
        max_tokens=JUDGE_MAX_OUTPUT_TOKENS,
        openrouter_reasoning={"effort": JUDGE_REASONING_EFFORT},
    )


class BehaviourJudge:
    """Reviews one run against the behaviour criteria."""

    def __init__(self, model: Model | str, *, timeout: float = JUDGE_TIMEOUT_SECONDS) -> None:
        settings = _judge_settings()
        self._timeout = timeout
        self._agent = Agent(model, output_type=PromptedOutput(BehaviourReview), instructions=BEHAVIOUR_INSTRUCTIONS, name="storyline_behaviour_judge", model_settings=settings)
        self._roleplay_agent = Agent(model, output_type=PromptedOutput(RoleplayReview), instructions=ROLEPLAY_INSTRUCTIONS, name="storyline_roleplay_judge", model_settings=settings)

    async def review(self, run: ScenarioRun) -> BehaviourReview | RoleplayReview:
        """Judge a run against the roleplay criteria when it ran as a roleplay story, otherwise the co-writing ones."""
        agent = self._roleplay_agent if run.preset == ROLEPLAY_PRESET_ID else self._agent
        result = await asyncio.wait_for(agent.run(session_transcript(run)), timeout=self._timeout)
        return result.output


class DimensionOutcome(BaseModel):
    """The combined result of judging one dimension in both orders."""

    outcome: Outcome
    a_first: DimensionPreference
    b_first: DimensionPreference
    """The verdict with story B shown first, translated so "A" still means run A."""


class PairwiseResult(BaseModel):
    """Per-dimension outcomes for one pair of runs."""

    case_name: str
    dimensions: dict[str, DimensionOutcome]


class CraftJudge:
    """Compares the stories of two runs of the same scenario."""

    def __init__(self, model: Model | str, *, timeout: float = JUDGE_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout
        self._agent = Agent(model, output_type=PromptedOutput(CraftComparison), instructions=CRAFT_INSTRUCTIONS, name="storyline_craft_judge", model_settings=_judge_settings())

    async def compare(self, run_a: ScenarioRun, run_b: ScenarioRun) -> PairwiseResult:
        story_a, story_b = equal_length(run_a.script, run_b.script)
        requests = [turn.prompt for turn in run_a.turns]
        a_first, b_first = await asyncio.gather(
            asyncio.wait_for(self._agent.run(_pair_prompt(requests, story_a, story_b)), timeout=self._timeout),
            asyncio.wait_for(self._agent.run(_pair_prompt(requests, story_b, story_a)), timeout=self._timeout),
        )
        dimensions = {name: _combine(getattr(a_first.output, name), _swap(getattr(b_first.output, name))) for name in CraftComparison.model_fields}
        return PairwiseResult(case_name=run_a.case_name, dimensions=dimensions)


TOOL_RESULT_CHARACTERS = 300


def session_transcript(run: ScenarioRun) -> str:
    """Render a run for the behaviour judge, keeping each part within budget."""
    sections = []
    if run.scenario.judge_notes:
        sections.append(f"<scenario-notes>\n{run.scenario.judge_notes.strip()}\n</scenario-notes>")
    if run.starting_script.strip():
        sections.append(f"<starting-script>\n{_clip(run.starting_script, PROSE_CHARACTERS_PER_TURN)}\n</starting-script>")
    for number, turn in enumerate(run.turns, start=1):
        prose = _clip(turn.new_prose, PROSE_CHARACTERS_PER_TURN) or "(no prose added or rewritten)"
        changed = ", ".join(turn.changed_lore) or "none"
        calls = "\n".join(_describe_call(call) for call in turn.tool_calls) or "none"
        reaction = f"\n<reaction>{turn.reaction}</reaction>" if turn.reaction is not None else ""
        sections.append(
            f'<turn number="{number}">\n<user>\n{turn.prompt}\n</user>\n<tool-calls>\n{calls}\n</tool-calls>\n<new-prose>\n{prose}\n</new-prose>\n<lore-changed>{changed}</lore-changed>\n<reply>\n{turn.reply}\n</reply>{reaction}\n</turn>'
        )
    files = "\n".join(_lore_section(name, content) for name, content in sorted(run.lore.items()))
    sealed = ", ".join(name for name in sorted(run.lore) if name.startswith(SEALED_PREFIX))
    if sealed:
        sections.append(f"<sealed-files>\nHidden from the user; the narrator's replies must not reveal them: {sealed}\n</sealed-files>")
    sections.append(f"<final-lore>\n{files or '(no lore files)'}\n</final-lore>")
    return "\n\n".join(sections)


def _describe_call(call: ToolCallRecord) -> str:
    """A tool call as one line: its name, roll arguments/outcome, and review or reading verdicts."""
    if call.name == ROLL_TOOL:
        line = f"- {call.name} {call.arguments}"
        if call.result:
            summary = " ".join(call.result.split())
            line = f"{line} -> {_clip(summary, TOOL_RESULT_CHARACTERS)}"
        return line
    if call.name in (REVIEW_TOOL, READING_TOOL) and call.result:
        summary = " ".join(call.result.split())
        return f"- {call.name} -> {_clip(summary, TOOL_RESULT_CHARACTERS)}"
    return f"- {call.name}"


def _lore_section(name: str, content: str) -> str:
    sealed = ' sealed="true"' if name.startswith(SEALED_PREFIX) else ""
    return f'<file name="{name}"{sealed}>\n{_clip(content, LORE_CHARACTERS_PER_FILE)}\n</file>'


def equal_length(first: str, second: str, limit: int = COMPARED_CHARACTERS) -> tuple[str, str]:
    """Cut both stories at a paragraph boundary to the length of the shorter one, and at most ``limit`` characters."""
    budget = min(len(first), len(second), limit)
    return _cut(first, budget), _cut(second, budget)


def _cut(text: str, budget: int) -> str:
    if budget <= 0:
        return ""
    kept: list[str] = []
    size = 0
    for paragraph in paragraphs(text):
        separator = 2 if kept else 0
        if not kept and len(paragraph.text) > budget:
            return paragraph.text[:budget].rstrip()
        if size + separator + len(paragraph.text) > budget:
            break
        kept.append(paragraph.text)
        size += separator + len(paragraph.text)
    return "\n\n".join(kept)


def _pair_prompt(requests: Sequence[str], first: str, second: str) -> str:
    asked = "\n".join(f"{number}. {request}" for number, request in enumerate(requests, start=1))
    return f"<user-requests>\n{asked}\n</user-requests>\n\n<story-A>\n{first}\n</story-A>\n\n<story-B>\n{second}\n</story-B>"


def _swap(preference: DimensionPreference) -> DimensionPreference:
    swapped: dict[Preference, Preference] = {"A": "B", "B": "A", "same": "same"}
    return DimensionPreference(comparison=preference.comparison, preference=swapped[preference.preference])


def _combine(a_first: DimensionPreference, b_first: DimensionPreference) -> DimensionOutcome:
    points = {"A": 1, "same": 0, "B": -1}
    total = points[a_first.preference] + points[b_first.preference]
    outcomes: dict[int, Outcome] = {2: "A", 1: "lean A", -1: "lean B", -2: "B"}
    if total == 0:
        outcome: Outcome = "same" if a_first.preference == "same" else "split"
    else:
        outcome = outcomes[total]
    return DimensionOutcome(outcome=outcome, a_first=a_first, b_first=b_first)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit]}… (cut)"
