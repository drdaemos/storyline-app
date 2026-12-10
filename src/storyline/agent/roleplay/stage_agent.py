"""Lane 2: STAGE / TRANSITION Showrunner side-agent.

Runs synchronously before PLAY only on openings, jump-cuts, time skips, or moving to a new social setting:
advances offscreen cast/clocks, mints contrasting room cast from world logic before spotlight, and prunes
stale scene minutiae from durable files.
"""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from pydantic_ai import Agent, FunctionToolset
from pydantic_ai.capabilities import WebSearch
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from storyline.agent.roleplay.context import is_cast_sheet, stage_prompt
from storyline.agent.writer_tools import WRITER_TOOLSET
from storyline.mechanics import Mechanic
from storyline.workspace import Story

logger = logging.getLogger(__name__)

STAGE_PROMPT_PATH = Path(__file__).with_name("prompts") / "stage.md"
STAGE_TOOL_NAMES = ("list_lore", "read_lore", "write_lore", "append_lore", "edit_lore", "delete_lore", "read_script")
STAGE_MAX_OUTPUT_TOKENS = 4_000
STAGE_REASONING_EFFORT = "medium"
STAGE_RETRY_REASONING_EFFORT = "low"
STAGE_REQUEST_LIMIT = 14
STAGE_TIMEOUT_SECONDS = 90.0
_STAGE_MECHANIC_IDS = frozenset({"clocks", "oracle"})
_REASONING_CUT_OFF = "Model token limit"


@cache
def stage_instructions() -> str:
    return STAGE_PROMPT_PATH.read_text(encoding="utf-8").strip()


@dataclass(frozen=True)
class StageOutcome:
    """What the Showrunner created or updated before PLAY runs."""

    new_cast: tuple[str, ...] = ()
    updated_cast: tuple[str, ...] = ()
    lore_changed: bool = False
    clocks_changed: bool = False
    messages: tuple[ModelMessage, ...] = ()


def _stage_toolset() -> FunctionToolset[Story]:
    toolset = FunctionToolset[Story](id="roleplay_stage_workspace")
    for name in STAGE_TOOL_NAMES:
        toolset.add_tool(WRITER_TOOLSET.tools[name])
    return toolset


class StageAgent:
    """Prepares new scenes, offscreen updates, contrasting cast sheets, and boundary pruning."""

    def __init__(self, *, timeout: float = STAGE_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout

    async def prepare(
        self,
        story: Story,
        prompt: str,
        *,
        mechanics: Sequence[Mechanic],
        model: Model | str,
        usage: RunUsage | None = None,
    ) -> StageOutcome:
        """Run the Showrunner pass; falls back gracefully on error so play can still proceed."""
        before_lore = {item.filename: await story.read_lore(filename=item.filename) for item in await story.list_lore()}
        before_clocks = await _safe_clocks(story)

        mechanic_toolsets = [mechanic.toolset for mechanic in mechanics if mechanic.id in _STAGE_MECHANIC_IDS and mechanic.toolset is not None]
        agent = Agent(
            model,
            name="storyline_roleplay_stage",
            deps_type=Story,
            instructions=stage_instructions(),
            toolsets=[_stage_toolset(), *mechanic_toolsets],
            capabilities=[WebSearch()],
            model_settings=OpenRouterModelSettings(
                max_tokens=STAGE_MAX_OUTPUT_TOKENS,
                openrouter_reasoning={"effort": STAGE_REASONING_EFFORT},
            ),
        )
        request = await stage_prompt(story, prompt, mechanics)
        sub_usage = RunUsage()
        messages: list[ModelMessage] = []
        try:
            async with asyncio.timeout(self._timeout):
                try:
                    result = await agent.run(
                        request,
                        deps=story,
                        usage=sub_usage,
                        usage_limits=UsageLimits(request_limit=STAGE_REQUEST_LIMIT),
                    )
                except UnexpectedModelBehavior as error:
                    if not error.message.startswith(_REASONING_CUT_OFF):
                        raise
                    result = await agent.run(
                        request,
                        deps=story,
                        usage=sub_usage,
                        usage_limits=UsageLimits(request_limit=STAGE_REQUEST_LIMIT),
                        model_settings=OpenRouterModelSettings(
                            max_tokens=STAGE_MAX_OUTPUT_TOKENS,
                            openrouter_reasoning={"effort": STAGE_RETRY_REASONING_EFFORT},
                        ),
                    )
            messages = list(result.new_messages())
        except Exception as error:
            logger.warning("Roleplay stage pass skipped after error (%s: %s)", type(error).__name__, error)
        finally:
            if usage is not None:
                usage.incr(sub_usage)

        after_items = await story.list_lore()
        after_lore = {item.filename: await story.read_lore(filename=item.filename) for item in after_items}
        after_clocks = await _safe_clocks(story)
        new_cast = tuple(item.filename for item in after_items if is_cast_sheet(item) and item.filename not in before_lore)
        updated_cast = tuple(
            item.filename
            for item in after_items
            if is_cast_sheet(item) and item.filename in before_lore and before_lore[item.filename] != after_lore[item.filename]
        )
        return StageOutcome(
            new_cast=new_cast,
            updated_cast=updated_cast,
            lore_changed=before_lore != after_lore,
            clocks_changed=before_clocks != after_clocks,
            messages=tuple(messages),
        )


async def _safe_clocks(story: Story) -> tuple[object, ...]:
    try:
        return tuple(await story.read_clocks())
    except Exception:
        return ()
