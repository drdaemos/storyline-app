"""Proactive turn router for roleplay stories.

Uses zero-latency deterministic fast-paths for unambiguous signals (empty script, fresh unhandled ``flat`` reaction,
pure OOC notes) and a small, fast structured classifier for everything else — falling back safely to ``play`` on
any classification failure so a turn never stalls or crashes.
"""

import asyncio
import logging
import re
from collections.abc import Sequence
from datetime import datetime
from functools import cache
from pathlib import Path

from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from storyline.agent.roleplay.context import is_cast_sheet, match_active_cast, router_prompt
from storyline.agent.roleplay.contracts import RouteDecision
from storyline.mechanics import Mechanic
from storyline.workspace import ReactionLogError, Story

logger = logging.getLogger(__name__)

ROUTER_PROMPT_PATH = Path(__file__).with_name("prompts") / "router.md"
ROUTER_MAX_OUTPUT_TOKENS = 800
ROUTER_REASONING_EFFORT = "low"
ROUTER_TIMEOUT_SECONDS = 30.0
ROUTER_REQUEST_LIMIT = 2

_PURE_OOC_PREFIX = re.compile(r"^\s*(?:\[ooc\]|ooc\s*:)", re.IGNORECASE)
_PURE_PAREN = re.compile(r"^\s*\([^()]+\)\s*$", re.DOTALL)
_INLINE_OOC = re.compile(r"(?:\booc\s*:|\(\s*ooc\b)", re.IGNORECASE)


@cache
def router_instructions() -> str:
    return ROUTER_PROMPT_PATH.read_text(encoding="utf-8").strip()


def _latest_response_timestamp(history: Sequence[ModelMessage]) -> datetime | None:
    for message in reversed(history):
        if isinstance(message, ModelResponse) and message.timestamp is not None:
            return message.timestamp
    return None


async def _has_unhandled_flat_reaction(story: Story, history: Sequence[ModelMessage]) -> bool:
    try:
        reactions = await story.read_reactions()
    except ReactionLogError:
        return False
    if not reactions:
        return False
    latest = reactions[0]
    if latest.reaction != "flat":
        return False
    last_response_at = _latest_response_timestamp(history)
    if last_response_at is None:
        return True
    return latest.at > last_response_at


def _is_pure_ooc(prompt: str) -> bool:
    stripped = prompt.strip()
    if not stripped:
        return False
    if _PURE_PAREN.match(stripped):
        return True
    return bool(_PURE_OOC_PREFIX.match(stripped)) and "\n" not in stripped


def _has_inline_ooc(prompt: str) -> bool:
    return bool(_INLINE_OOC.search(prompt)) and not _is_pure_ooc(prompt)


class RoleplayRouter:
    """Proactively classifies incoming roleplay messages into the right lane and active cast."""

    def __init__(self, *, timeout: float = ROUTER_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout

    async def route(
        self,
        story: Story,
        prompt: str,
        *,
        history: Sequence[ModelMessage],
        mechanics: Sequence[Mechanic],
        model: Model | str,
        usage: RunUsage | None = None,
    ) -> RouteDecision:
        """Decide which lane handles ``prompt`` and which cast sheets should be pre-loaded."""
        script = await story.read_script()
        lore = await story.list_lore()
        matched_cast = [item.filename for item in match_active_cast(lore, prompt_text=prompt, script=script)]

        if not script.strip():
            return RouteDecision(lane="table", active_cast=matched_cast, reason="empty script kickoff")
        if await _has_unhandled_flat_reaction(story, history):
            return RouteDecision(lane="table", active_cast=matched_cast, reason="unhandled flat reaction")
        if _is_pure_ooc(prompt):
            return RouteDecision(lane="table", active_cast=matched_cast, reason="pure OOC message")
        if _has_inline_ooc(prompt):
            return RouteDecision(lane="mixed_table_then_play", active_cast=matched_cast, reason="mixed IC and OOC message")

        try:
            agent = Agent(
                model,
                name="storyline_roleplay_router",
                output_type=PromptedOutput(RouteDecision),
                instructions=router_instructions(),
                model_settings=OpenRouterModelSettings(
                    max_tokens=ROUTER_MAX_OUTPUT_TOKENS,
                    openrouter_reasoning={"effort": ROUTER_REASONING_EFFORT},
                ),
            )
            sub_usage = RunUsage()
            request = await router_prompt(story, prompt, mechanics=mechanics)
            try:
                async with asyncio.timeout(self._timeout):
                    result = await agent.run(
                        request,
                        usage=sub_usage,
                        usage_limits=UsageLimits(request_limit=ROUTER_REQUEST_LIMIT),
                    )
            finally:
                if usage is not None:
                    usage.incr(sub_usage)
            decision = result.output
            valid_cast = {item.filename for item in lore if is_cast_sheet(item)}
            filtered_cast = [name for name in decision.active_cast if name in valid_cast]
            if not filtered_cast:
                filtered_cast = matched_cast
            return decision.model_copy(update={"active_cast": filtered_cast})
        except Exception as error:
            logger.warning("Roleplay router fell back to play (%s: %s)", type(error).__name__, error)
            return RouteDecision(lane="play", active_cast=matched_cast, reason="router fallback")
