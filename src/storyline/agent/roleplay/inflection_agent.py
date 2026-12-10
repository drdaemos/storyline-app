"""Lane 3b: INFLECTION Taste-Blind Actor Mind.

Runs synchronously before PLAY ONLY on contested turning points (~15-20% of turns). Evaluates proportionality,
honest biased reads, Johnstone status moves, bystander presence, and executes any requested oracle roll in code
so PLAY renders the settled outcome without sycophantic folding.
"""

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from storyline.agent.roleplay.context import inflection_prompt
from storyline.agent.roleplay.contracts import InflectionDecision, PendingRoll, SettledInflection
from storyline.mechanics import Mechanic, OracleMechanic
from storyline.mechanics.oracle import LOG_LIMIT, ODDS_CHANCE, answer_for, describe_roll, roll_d100
from storyline.workspace import Roll, Story, WorkspaceEditError

logger = logging.getLogger(__name__)

INFLECTION_PROMPT_PATH = Path(__file__).with_name("prompts") / "inflection.md"
INFLECTION_MAX_OUTPUT_TOKENS = 1_500
INFLECTION_REASONING_EFFORT = "low"
INFLECTION_REQUEST_LIMIT = 2
INFLECTION_TIMEOUT_SECONDS = 45.0


@cache
def inflection_instructions() -> str:
    return INFLECTION_PROMPT_PATH.read_text(encoding="utf-8").strip()


class InflectionAgent:
    """1-shot Taste-Blind Actor Mind for contested social turning points."""

    def __init__(self, *, timeout: float = INFLECTION_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout

    async def adjudicate(
        self,
        story: Story,
        prompt: str,
        *,
        mechanics: Sequence[Mechanic],
        active_cast_filenames: Sequence[str],
        inflection_focus: str,
        model: Model | str,
        usage: RunUsage | None = None,
    ) -> SettledInflection | None:
        """Decide NPC reactions and execute any requested oracle roll; returns None on fallback."""
        agent = Agent(
            model,
            name="storyline_roleplay_inflection",
            output_type=PromptedOutput(InflectionDecision),
            instructions=inflection_instructions(),
            model_settings=OpenRouterModelSettings(
                max_tokens=INFLECTION_MAX_OUTPUT_TOKENS,
                openrouter_reasoning={"effort": INFLECTION_REASONING_EFFORT},
            ),
        )
        request = await inflection_prompt(
            story,
            prompt,
            mechanics,
            active_cast_filenames=active_cast_filenames,
            inflection_focus=inflection_focus,
        )
        sub_usage = RunUsage()
        try:
            async with asyncio.timeout(self._timeout):
                result = await agent.run(
                    request,
                    usage=sub_usage,
                    usage_limits=UsageLimits(request_limit=INFLECTION_REQUEST_LIMIT),
                )
        except Exception as error:
            logger.warning("Roleplay inflection pass skipped after error (%s: %s)", type(error).__name__, error)
            return None
        finally:
            if usage is not None:
                usage.incr(sub_usage)

        decision = result.output
        roll_result: str | None = None
        roll_question: str | None = None
        roll_odds = None
        if decision.roll is not None:
            roll_question = decision.roll.question.strip()
            roll_odds = decision.roll.odds
            roll_result = await _execute_oracle_roll(story, decision.roll, mechanics)
        return SettledInflection(
            decision=decision,
            roll_question=roll_question,
            roll_odds=roll_odds,
            roll_result=roll_result,
        )


async def _execute_oracle_roll(story: Story, pending: PendingRoll, mechanics: Sequence[Mechanic]) -> str:
    """Execute a fair d100 roll via the story's OracleMechanic (if registered) and persist it to rolls.json."""
    oracle = next((mechanic for mechanic in mechanics if isinstance(mechanic, OracleMechanic)), None)
    die = oracle.roll_die() if oracle is not None else roll_d100()
    answer, strong = answer_for(die, ODDS_CHANCE[pending.odds])
    rolled = Roll(question=pending.question.strip(), odds=pending.odds, die=die, answer=answer, strong=strong, at=datetime.now(UTC))
    try:
        await story.change_rolls(change=lambda rolls: (rolled, *rolls)[:LOG_LIMIT])
    except WorkspaceEditError as error:
        logger.warning("Inflection roll could not be persisted: %s", error)
    return describe_roll(rolled)
