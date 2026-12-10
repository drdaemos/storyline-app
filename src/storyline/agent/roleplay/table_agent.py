"""Lane 1: TABLE / ALIGN side-agent.

Handles opening a fresh roleplay, out-of-character steering, mixed IC+OOC turns, and recalibrating after
a ``flat`` reaction. Keeps the information firewall intact: ``TableAlignAgent`` never writes story prose
into ``script.md``; to drop into play it updates table files and calls ``enter_scene``.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from pydantic_ai import Agent, AgentRun, FunctionToolset
from pydantic_ai.capabilities import WebSearch
from pydantic_ai.messages import AgentStreamEvent, HandleResponseEvent, ModelMessage, ModelRequest, UserPromptPart
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from storyline.agent.roleplay.context import table_turn_prompt
from storyline.agent.roleplay.contracts import TableHandoff
from storyline.agent.writer import WRITER_MAX_OUTPUT_TOKENS, WRITER_REASONING_EFFORT
from storyline.agent.writer_tools import WRITER_TOOLSET
from storyline.mechanics import Mechanic
from storyline.workspace import Story

TABLE_PROMPT_PATH = Path(__file__).with_name("prompts") / "table.md"
TABLE_TOOL_NAMES = ("list_lore", "read_lore", "write_lore", "append_lore", "edit_lore", "delete_lore", "read_script", "write_taste")
TABLE_REQUEST_LIMIT = 15
TABLE_TIMEOUT_SECONDS = 120.0
MIXED_TABLE_NOTE = (
    "This message contains BOTH an out-of-character instruction and an in-character action or scene move. "
    "Handle the out-of-character part silently in the relevant table files (collaboration.md, taste.md, style.md, "
    "plan.md, or sealed/director.md), then call enter_scene with the in-character portion so Play can execute it immediately."
)


@cache
def table_instructions() -> str:
    return TABLE_PROMPT_PATH.read_text(encoding="utf-8").strip()


@dataclass
class TableRunResult:
    """Outcome of running the TABLE/ALIGN lane."""

    reply: str
    new_messages: list[ModelMessage]
    handoff: TableHandoff | None
    usage: RunUsage


def _table_toolset(
    handoffs: list[TableHandoff],
    *,
    on_handoff_queued: Callable[[], None] | None = None,
) -> FunctionToolset[Story]:
    toolset = FunctionToolset[Story](id="roleplay_table_workspace")
    for name in TABLE_TOOL_NAMES:
        toolset.add_tool(WRITER_TOOLSET.tools[name])

    @toolset.tool_plain
    async def enter_scene(stage_needed: bool = True, ic_prompt: str = "") -> str:
        """Hand off immediately from the table into live play on this same turn.

        Call this once you have quietly written or updated the table files (collaboration.md, plan.md, persona.md,
        style.md, sealed/director.md) and the scene is ready to run on the page.

        Args:
            stage_needed: True when opening a new scene or transitioning to a new setting/cast; False to resume the current scene directly.
            ic_prompt: The in-character opening prompt or player move to run in play.
        """
        handoffs.append(TableHandoff(stage_needed=stage_needed, ic_prompt=ic_prompt.strip()))
        if on_handoff_queued is not None:
            on_handoff_queued()
        return "Handoff queued. Keep your table reply empty or minimal so the scene takes over."

    return toolset


class TableAlignAgent:
    """Runs the TABLE / ALIGN lane for out-of-character alignment and kickoff."""

    def __init__(self, *, timeout: float = TABLE_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout

    async def stream_turn(
        self,
        story: Story,
        prompt: str,
        *,
        mechanics: Sequence[Mechanic],
        model: Model | str,
        recent_table_exchanges: Sequence[str] = (),
        mixed_mode: bool = False,
        stream: bool = True,
        on_start_save: Callable[[ModelRequest], Awaitable[None]] | None = None,
        on_run_changed: Callable[[AgentRun[Story, str] | None], None] | None = None,
        on_handoff_queued: Callable[[], None] | None = None,
    ) -> AsyncIterator[AgentStreamEvent | HandleResponseEvent | TableRunResult]:
        """Run the table agent, yielding stream events and finishing with a ``TableRunResult``."""
        handoffs: list[TableHandoff] = []
        extra_toolsets = [mechanic.toolset for mechanic in mechanics if mechanic.id in {"reader", "clocks"} and mechanic.toolset is not None]
        agent = Agent(
            model,
            name="storyline_roleplay_table",
            deps_type=Story,
            instructions=table_instructions(),
            toolsets=[_table_toolset(handoffs, on_handoff_queued=on_handoff_queued), *extra_toolsets],
            capabilities=[WebSearch()],
            model_settings=OpenRouterModelSettings(
                max_tokens=WRITER_MAX_OUTPUT_TOKENS,
                openrouter_reasoning={"effort": WRITER_REASONING_EFFORT},
            ),
        )
        effective_prompt = f"{MIXED_TABLE_NOTE}\n\nUser message:\n{prompt}" if mixed_mode else prompt
        user_content = await table_turn_prompt(story, effective_prompt, mechanics, recent_table_exchanges=recent_table_exchanges)
        if on_start_save is not None:
            await on_start_save(ModelRequest(parts=[UserPromptPart(content=user_content)]))

        usage = RunUsage()
        async with asyncio.timeout(self._timeout):
            async with agent.iter(
                user_content,
                deps=story,
                usage=usage,
                usage_limits=UsageLimits(request_limit=TABLE_REQUEST_LIMIT),
            ) as run:
                if on_run_changed is not None:
                    on_run_changed(run)
                try:
                    async for node in run:
                        if stream and not mixed_mode and (Agent.is_model_request_node(node) or Agent.is_call_tools_node(node)):
                            async with node.stream(run.ctx) as events:
                                async for event in events:
                                    if handoffs:
                                        continue
                                    yield event
                finally:
                    if on_run_changed is not None:
                        on_run_changed(None)
        handoff = handoffs[-1] if handoffs else None
        if mixed_mode and handoff is None:
            handoff = TableHandoff(stage_needed=False, ic_prompt=prompt)
        yield TableRunResult(
            reply="" if handoff is not None else (run.result.output if run.result is not None else ""),
            new_messages=list(run.new_messages()),
            handoff=handoff,
            usage=usage,
        )
