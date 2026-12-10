"""Lane 4: ASYNC MAINTENANCE (Silent Editor).

Runs out of band immediately after a PLAY turn streams its reply (zero added user-facing latency):
- Updates durable state (Live Read, persona.md, plan.md) using the Jump-Cut Survival Test
- Prunes transient outfits, drinks, props, and unengaged throwaway remarks
- Audits recent turns for RLHF folding, bystander evaporation, voice cloning, or glazing/aphorisms
  and writes a single-use ``sealed/pulse.md`` nudge when drift is detected.
"""

import asyncio
import logging
from collections.abc import Sequence
from functools import cache
from pathlib import Path

from pydantic_ai import Agent, FunctionToolset
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from storyline.agent.roleplay.context import PULSE_FILENAME, maintenance_prompt
from storyline.agent.roleplay.contracts import MaintenanceOutcome
from storyline.agent.writer_tools import WRITER_TOOLSET
from storyline.mechanics import Mechanic
from storyline.workspace import Story

logger = logging.getLogger(__name__)

MAINTENANCE_PROMPT_PATH = Path(__file__).with_name("prompts") / "maintenance.md"
MAINTENANCE_TOOL_NAMES = ("list_lore", "read_lore", "write_lore", "append_lore", "edit_lore", "delete_lore", "read_script")
MAINTENANCE_MAX_OUTPUT_TOKENS = 3_000
MAINTENANCE_REASONING_EFFORT = "low"
MAINTENANCE_REQUEST_LIMIT = 10
MAINTENANCE_TIMEOUT_SECONDS = 60.0


@cache
def maintenance_instructions() -> str:
    return MAINTENANCE_PROMPT_PATH.read_text(encoding="utf-8").strip()


def _maintenance_toolset() -> FunctionToolset[Story]:
    toolset = FunctionToolset[Story](id="roleplay_maintenance_workspace")
    for name in MAINTENANCE_TOOL_NAMES:
        toolset.add_tool(WRITER_TOOLSET.tools[name])
    return toolset


class MaintenanceAgent:
    """Out-of-band Silent Editor for altitude pruning, Live Read distillation, and drift audits."""

    def __init__(self, *, timeout: float = MAINTENANCE_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout

    async def run(
        self,
        story: Story,
        *,
        user_prompt: str,
        active_cast_filenames: Sequence[str],
        mechanics: Sequence[Mechanic],
        model: Model | str,
    ) -> MaintenanceOutcome:
        """Run one out-of-band maintenance pass; never raises on model/tool errors."""
        before_lore = await _safe_lore_map(story)
        before_clocks = await _safe_clocks(story)
        clock_toolsets = [mechanic.toolset for mechanic in mechanics if mechanic.id == "clocks" and mechanic.toolset is not None]
        agent = Agent(
            model,
            name="storyline_roleplay_maintenance",
            deps_type=Story,
            instructions=maintenance_instructions(),
            toolsets=[_maintenance_toolset(), *clock_toolsets],
            model_settings=OpenRouterModelSettings(
                max_tokens=MAINTENANCE_MAX_OUTPUT_TOKENS,
                openrouter_reasoning={"effort": MAINTENANCE_REASONING_EFFORT},
            ),
        )
        request = await maintenance_prompt(
            story,
            user_prompt=user_prompt,
            active_cast_filenames=active_cast_filenames,
            mechanics=mechanics,
        )
        try:
            async with asyncio.timeout(self._timeout):
                await agent.run(
                    request,
                    deps=story,
                    usage=RunUsage(),
                    usage_limits=UsageLimits(request_limit=MAINTENANCE_REQUEST_LIMIT),
                )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("Roleplay maintenance pass skipped after error (%s: %s)", type(error).__name__, error)
            return MaintenanceOutcome()

        after_lore = await _safe_lore_map(story)
        after_clocks = await _safe_clocks(story)
        return MaintenanceOutcome(
            lore_changed=before_lore != after_lore,
            clocks_changed=before_clocks != after_clocks,
            pulse_written=PULSE_FILENAME in after_lore and after_lore.get(PULSE_FILENAME) != before_lore.get(PULSE_FILENAME),
        )


async def _safe_lore_map(story: Story) -> dict[str, str]:
    try:
        items = await story.list_lore()
        return {item.filename: await story.read_lore(filename=item.filename) for item in items}
    except Exception:
        return {}


async def _safe_clocks(story: Story) -> tuple[object, ...]:
    try:
        return tuple(await story.read_clocks())
    except Exception:
        return ()
