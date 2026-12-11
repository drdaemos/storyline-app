"""Pre-commit Prose Judge for the live roleplay PLAY lane.

Inspects candidate prose drafts BEFORE they are written to ``script.md`` so concrete AI slop
(self-labeling tone tags, attention-seeking NPC chatter, unrequested foreign language, POV breaks,
continuity contradictions) triggers an in-context rewrite instead of flashing onto the page.
"""

import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from functools import cache
from pathlib import Path

from pydantic_ai import Agent, FunctionToolset, ModelRetry, PromptedOutput, RunContext, ToolFailed
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from storyline.agent.models import REVIEW_MODEL_ENV_VAR, ModelNameError, resolve_review_model
from storyline.agent.prose_advisory import prose_advisory
from storyline.agent.roleplay.context import prose_judge_prompt
from storyline.agent.roleplay.contracts import ProseVerdict, SideToolRecord
from storyline.agent.writer_tools import WRITER_TOOLSET, _describe
from storyline.workspace import Story, WorkspaceEditError

logger = logging.getLogger(__name__)

PROSE_JUDGE_PROMPT_PATH = Path(__file__).with_name("prompts") / "prose_judge.md"
PROSE_JUDGE_MAX_OUTPUT_TOKENS = 1_500
PROSE_JUDGE_REASONING_EFFORT = "low"
PROSE_JUDGE_REQUEST_LIMIT = 2
PROSE_JUDGE_TIMEOUT_SECONDS = 45.0
EDIT_JUDGE_MIN_CHARS = 150
"""Minimum replacement length before ``edit_script`` invokes the LLM prose judge (tiny typo fixes skip it)."""
DEFAULT_MAX_PROSE_REVISIONS = 1
"""Hard cap on pre-commit rewrite requests per PLAY turn so latency and cost stay bounded."""
_PLAY_READ_TOOL_NAMES = ("read_script", "list_lore", "read_lore")
_ADVISORY_CHAR_PREFILTER = 600


@cache
def prose_judge_instructions() -> str:
    return PROSE_JUDGE_PROMPT_PATH.read_text(encoding="utf-8").strip()


def format_prose_critique(verdict: ProseVerdict, *, tool_name: str) -> str:
    """Render a concrete, verbatim-quoted critique telling PLAY what to fix before committing."""
    lines = ["Draft NOT written to script.md yet — prose judge flagged concrete issues to fix before committing:"]
    for issue in verdict.issues:
        lines.append(f'- [{issue.category}] Quote: "{issue.quote}" — Why: {issue.why} -> Fix: {issue.fix}')
    lines.append(f"Revise the passage fixing these specific issues (keep the rest of the beat intact) and call {tool_name} again.")
    return "\n".join(lines)


class ProseJudgeAgent:
    """Taste-Blind pre-commit critic that checks candidate PLAY drafts for concrete slop."""

    def __init__(
        self,
        *,
        timeout: float = PROSE_JUDGE_TIMEOUT_SECONDS,
        model_resolver: Callable[[str], Model | str] | None = None,
    ) -> None:
        self._timeout = timeout
        self._model_resolver = model_resolver

    async def judge(
        self,
        story: Story,
        *,
        draft: str,
        user_prompt: str,
        active_cast_filenames: Sequence[str] = (),
        replacing: str | None = None,
        model: Model | str,
        usage: RunUsage | None = None,
    ) -> ProseVerdict | None:
        """Inspect ``draft`` before commit; returns ``None`` (fail-open) on any error or timeout."""
        preferred = await story.read_review_model_name()
        judge_model = self._resolve_model(model, preferred=preferred)
        agent = Agent(
            judge_model,
            name="storyline_roleplay_prose_judge",
            output_type=PromptedOutput(ProseVerdict),
            instructions=prose_judge_instructions(),
            model_settings=OpenRouterModelSettings(
                max_tokens=PROSE_JUDGE_MAX_OUTPUT_TOKENS,
                openrouter_reasoning={"effort": PROSE_JUDGE_REASONING_EFFORT},
            ),
        )
        request = await prose_judge_prompt(
            story,
            draft=draft,
            user_prompt=user_prompt,
            active_cast_filenames=active_cast_filenames,
            replacing=replacing,
        )
        sub_usage = RunUsage()
        try:
            async with asyncio.timeout(self._timeout):
                result = await agent.run(
                    request,
                    usage=sub_usage,
                    usage_limits=UsageLimits(request_limit=PROSE_JUDGE_REQUEST_LIMIT),
                )
        except Exception as error:
            logger.warning("Roleplay prose judge skipped after error (%s: %s)", type(error).__name__, error)
            return None
        finally:
            if usage is not None:
                usage.incr(sub_usage)
        return result.output

    def _resolve_model(self, fallback: Model | str, *, preferred: str | None = None) -> Model | str:
        try:
            return resolve_review_model(fallback, preferred=preferred, resolver=self._model_resolver, env_var=REVIEW_MODEL_ENV_VAR)
        except ModelNameError as error:
            logger.warning("Invalid review model (%s); falling back to primary model for prose judge", error)
            return fallback


class ProseGate:
    """Per-turn pre-commit gate wrapping PLAY script writes with bounded ProseJudgeAgent checks."""

    def __init__(
        self,
        judge: ProseJudgeAgent,
        *,
        user_prompt: str,
        active_cast_filenames: Sequence[str],
        model: Model | str,
        usage: RunUsage | None = None,
        max_revisions: int = DEFAULT_MAX_PROSE_REVISIONS,
    ) -> None:
        self._judge = judge
        self._user_prompt = user_prompt
        self._active_cast_filenames = tuple(active_cast_filenames)
        self._model = model
        self._usage = usage
        self._max_revisions = max(0, max_revisions)
        self._revisions_used = 0
        self._judge_ran = False
        self.records: list[SideToolRecord] = []

    @property
    def judge_ran(self) -> bool:
        """Whether the LLM prose judge actually returned a verdict during this turn."""
        return self._judge_ran

    @property
    def max_revisions(self) -> int:
        return self._max_revisions

    async def check(
        self,
        story: Story,
        *,
        draft: str,
        tool_name: str,
        replacing: str | None = None,
    ) -> str | None:
        """Return a formatted critique if ``draft`` should be revised before commit, or ``None`` to commit now."""
        if self._revisions_used >= self._max_revisions:
            return None
        verdict = await self._judge.judge(
            story,
            draft=draft,
            user_prompt=self._user_prompt,
            active_cast_filenames=self._active_cast_filenames,
            replacing=replacing,
            model=self._model,
            usage=self._usage,
        )
        if verdict is None:
            return None
        self._judge_ran = True
        self.records.append(
            SideToolRecord(
                name="prose_judge",
                arguments=json.dumps({"tool": tool_name, "draft_chars": len(draft), "attempt": self._revisions_used + 1}),
                result=verdict.model_dump_json(),
            )
        )
        if verdict.verdict == "pass":
            return None
        self._revisions_used += 1
        return format_prose_critique(verdict, tool_name=tool_name)


def gated_play_toolset(gate: ProseGate) -> FunctionToolset[Story]:
    """Build the PLAY workspace toolset with a pre-commit prose judge gate on script writes."""
    toolset = FunctionToolset[Story](id="roleplay_play_workspace")
    for name in _PLAY_READ_TOOL_NAMES:
        toolset.add_tool(WRITER_TOOLSET.tools[name])

    @toolset.tool
    async def append_to_script(ctx: RunContext[Story], text: str) -> str:
        """Add new prose to the end of the story. This is the normal way to continue writing.

        Args:
            text: The new text only. Start it with a blank line to begin a new paragraph.
        """
        if text.strip():
            critique = await gate.check(ctx.deps, draft=text, tool_name="append_to_script")
            if critique is not None:
                raise ModelRetry(critique)
        try:
            earlier = await ctx.deps.read_script() if not gate.judge_ran and len(text) >= _ADVISORY_CHAR_PREFILTER else ""
            description = _describe("Appended to", await ctx.deps.append_script(text=text))
        except WorkspaceEditError as error:
            raise ToolFailed(str(error)) from error
        advisory = prose_advisory(text, earlier_script=earlier) if not gate.judge_ran else None
        return f"{description}\n\n{advisory}" if advisory else description

    @toolset.tool
    async def edit_script(ctx: RunContext[Story], find: str, replace: str) -> str:
        """Revise one passage of the story without resending unchanged text.

        To delete, use an empty replace. To insert, find a short nearby excerpt and repeat it in replace together with the new text.

        Args:
            find: A short excerpt copied exactly from the story that occurs only once. Keep it as small as possible while unique.
            replace: The text that takes its place.
        """
        if len(replace.strip()) >= EDIT_JUDGE_MIN_CHARS and find:
            current_script = await ctx.deps.read_script()
            if current_script.count(find) == 1:
                critique = await gate.check(ctx.deps, draft=replace, tool_name="edit_script", replacing=find)
                if critique is not None:
                    raise ModelRetry(critique)
        try:
            earlier = await ctx.deps.read_script() if not gate.judge_ran and len(replace) >= _ADVISORY_CHAR_PREFILTER else ""
            description = _describe("Edited", await ctx.deps.replace_in_script(find=find, replace=replace))
        except WorkspaceEditError as error:
            raise ToolFailed(str(error)) from error
        advisory = prose_advisory(replace, earlier_script=earlier.replace(find, "", 1)) if earlier and not gate.judge_ran else None
        return f"{description}\n\n{advisory}" if advisory else description

    return toolset
