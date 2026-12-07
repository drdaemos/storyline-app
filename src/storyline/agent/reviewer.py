"""The reviewer: a separate agent that checks the narrator's plan against the story's record before a beat is written."""

import asyncio
from collections.abc import Callable, Mapping
from functools import cache
from pathlib import Path

from pydantic_ai import Agent, FunctionToolset, PromptedOutput, RunContext
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from storyline.agent.history import current_turn_user_texts
from storyline.agent.models import REVIEW_MODEL_ENV_VAR, ModelNameError, resolve_review_model
from storyline.agent.story_context import turn_prompt
from storyline.agent.writer_tools import WRITER_TOOLSET
from storyline.mechanics import Mechanic, resolve_mechanics
from storyline.mechanics.review import BeatPlan, ReviewFailedError, Verdict
from storyline.presets import BUNDLED_PRESETS, PresetCatalog
from storyline.workspace import Story

REVIEWER_PROMPT_PATH = Path(__file__).parent.parent / "mechanics" / "reviewer.md"
REVIEWER_MAX_OUTPUT_TOKENS = 4_000
REVIEWER_REQUEST_LIMIT = 10
REVIEWER_TIMEOUT_SECONDS = 120.0
READ_ONLY_TOOL_NAMES = ("list_lore", "read_lore", "read_script")
"""The writer's tools that only read; the reviewer never gets one that writes."""
FALLBACK_CHECKLIST = """- Does each character act as their cast sheet or the lore says they would, with no one giving ground without a cause in the story?
- Does something happen to the persona that nothing in the story set up?
- Does the plan contradict the lore, the sealed files or what has already happened in the script?
- Is the plan inside the content bounds in collaboration.md?"""
NO_USER_MESSAGE = "There is no message from the user in this conversation yet."


@cache
def _base_reviewer_prompt() -> str:
    return REVIEWER_PROMPT_PATH.read_text(encoding="utf-8").rstrip()


def reviewer_toolset() -> FunctionToolset[Story]:
    """The tools the reviewer reads the story with."""
    toolset = FunctionToolset[Story](id="reviewer_workspace")
    for name in READ_ONLY_TOOL_NAMES:
        toolset.add_tool(WRITER_TOOLSET.tools[name])
    return toolset


def reviewer_instructions(checklist: str | None) -> str:
    """The reviewer's instructions with the checklist of the story's preset after them."""
    return f"{_base_reviewer_prompt()}\n\n{(checklist or FALLBACK_CHECKLIST).strip()}"


def create_reviewer_agent(model: Model | str, *, checklist: str | None) -> Agent[Story, Verdict]:
    """Create the reviewer: it reads the story through read-only tools and answers with a verdict.

    The verdict comes back as JSON text described in the prompt rather than through a forced output tool call, which
    some providers refuse (they accept only ``tool_choice: "auto"``), so any model can review.
    """
    return Agent(
        model,
        name="storyline_reviewer",
        deps_type=Story,
        output_type=PromptedOutput(Verdict),
        instructions=reviewer_instructions(checklist),
        toolsets=[reviewer_toolset()],
        model_settings=ModelSettings(max_tokens=REVIEWER_MAX_OUTPUT_TOKENS),
    )


def latest_user_message(ctx: RunContext[Story]) -> str | None:
    """What the user wrote in the current turn (including mid-turn steering), without the story snapshot."""
    texts = current_turn_user_texts(ctx.messages)
    return "\n\n".join(texts) if texts else None


def review_model(ctx: RunContext[Story], resolver: Callable[[str], Model | str] | None = None) -> Model | str:
    """The model that reviews: the one ``STORYLINE_REVIEW_MODEL`` names, otherwise the narrator's own."""
    try:
        return resolve_review_model(ctx.model, resolver=resolver, env_var=REVIEW_MODEL_ENV_VAR)
    except ModelNameError as error:
        raise ReviewFailedError(f"{REVIEW_MODEL_ENV_VAR} is not a usable model, so the review could not run: {error}") from error


class StoryReviewer:
    """Runs the reviewer on the narrator's plan: the ``PlanReviewer`` the review mechanic is given."""

    def __init__(
        self,
        registry: Mapping[str, Mechanic],
        model_resolver: Callable[[str], Model | str] | None = None,
        presets: PresetCatalog = BUNDLED_PRESETS,
    ) -> None:
        self.registry = registry
        """The mechanics a story's setup is resolved against, to snapshot the story as the narrator sees it."""
        self.model_resolver = model_resolver
        """Turns the model name in ``STORYLINE_REVIEW_MODEL`` into a model; None resolves it as the writer's models are. Replaced in tests."""
        self.presets = presets
        """The presets looked up for the story's review checklist."""

    async def __call__(self, ctx: RunContext[Story], plan: BeatPlan) -> Verdict:
        """Run the reviewer on a plan and return its verdict; its cost is counted in the narrator's turn."""
        try:
            model = review_model(ctx, self.model_resolver)
            setup = await ctx.deps.read_setup()
            checklist = self.presets.get(setup.preset).review_checklist if setup.preset in self.presets else None
            mechanics = resolve_mechanics(setup.mechanics, self.registry)
            user_message = latest_user_message(ctx)
            request = f"The user's latest message:\n{user_message or NO_USER_MESSAGE}\n\nThe narrator's plan:\n{plan.model_dump_json(indent=2)}"
            prompt = await turn_prompt(ctx.deps, request, mechanics, registry=self.registry)
            sub_usage = RunUsage()
            try:
                async with asyncio.timeout(REVIEWER_TIMEOUT_SECONDS):
                    result = await create_reviewer_agent(model, checklist=checklist).run(
                        prompt,
                        deps=ctx.deps,
                        usage=sub_usage,
                        usage_limits=UsageLimits(request_limit=REVIEWER_REQUEST_LIMIT),
                    )
            finally:
                ctx.usage.incr(sub_usage)
        except ReviewFailedError:
            raise
        except Exception as error:
            raise ReviewFailedError(f"The reviewer could not be reached ({type(error).__name__}: {str(error)[:200]}); write the beat on your own judgement.") from error
        return result.output
