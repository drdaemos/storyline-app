"""The cold reader: a separate agent that reads a pitch or a scene as the user would, knowing only what the user has said."""

import asyncio
from collections.abc import Callable
from functools import cache
from pathlib import Path

from pydantic_ai import Agent, PromptedOutput, RunContext
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from storyline.agent.models import REVIEW_MODEL_ENV_VAR, ModelNameError, resolve_review_model
from storyline.agent.story_context import visible_prompt_text
from storyline.mechanics.reader import Reading, ReadingFailedError
from storyline.workspace import Story
from storyline.workspace.taste import TASTE_CHARACTERS

READER_PROMPT_PATH = Path(__file__).parent.parent / "mechanics" / "reader_agent.md"
READER_MAX_OUTPUT_TOKENS = 4_000
READER_REASONING_EFFORT = "low"
READER_RETRY_REASONING_EFFORT = "minimal"
READER_REQUEST_LIMIT = 5
READER_TIMEOUT_SECONDS = 120.0
USER_WORDS_CHARACTERS = 6000
"""How much of what the user said the reader is given, newest kept first."""
NO_USER_WORDS = "The person has not said anything yet."
_REASONING_CUT_OFF = "Model token limit"


@cache
def _reader_instructions() -> str:
    return READER_PROMPT_PATH.read_text(encoding="utf-8")


def create_reader_agent(model: Model | str) -> Agent[None, Reading]:
    """Create the reader: no tools and no story files, only what the user said (plus their taste profile) and the text."""
    return Agent(
        model,
        name="storyline_reader",
        output_type=PromptedOutput(Reading),
        instructions=_reader_instructions(),
        model_settings=OpenRouterModelSettings(
            max_tokens=READER_MAX_OUTPUT_TOKENS,
            openrouter_reasoning={"effort": READER_REASONING_EFFORT},
        ),
    )


def user_words(ctx: RunContext[Story], limit: int = USER_WORDS_CHARACTERS) -> list[str]:
    """What the user has written in the conversation, oldest first, without the story snapshots, cut to the newest ``limit`` characters."""
    if limit <= 0:
        return []
    said: list[str] = []
    for message in ctx.messages:
        if isinstance(message, ModelRequest):
            said.extend(text for part in message.parts if isinstance(part, UserPromptPart) and (text := visible_prompt_text(part.content)))
    kept: list[str] = []
    size = 0
    for text in reversed(said):
        if kept and size + len(text) > limit:
            break
        kept.insert(0, text[-limit:])
        size += len(text)
    return kept


def reading_request(said: list[str], text: str, *, taste: str | None = None) -> str:
    """The reader's prompt: what the person said, their lasting taste profile if present, then the text to read."""
    words = "\n\n".join(f"- {line}" for line in said) or NO_USER_WORDS
    sections = [f"What this person has said, oldest first:\n{words}"]
    if taste and (trimmed := taste.strip()):
        if len(trimmed) > TASTE_CHARACTERS:
            trimmed = f"{trimmed[:TASTE_CHARACTERS]}…"
        sections.append(f"What this person is known to enjoy or dislike across stories:\n{trimmed}")
    sections.append(f"The text to read:\n{text}")
    return "\n\n".join(sections)


class StoryReader:
    """Runs the reader on a text: the ``TextReader`` the reader mechanic is given."""

    def __init__(self, model_resolver: Callable[[str], Model | str] | None = None) -> None:
        self.model_resolver = model_resolver
        """Turns the model name in ``STORYLINE_REVIEW_MODEL`` into a model; None resolves it as the writer's models are. Replaced in tests."""

    async def __call__(self, ctx: RunContext[Story], text: str) -> Reading:
        """Run the reader on a text and return its reading; its cost is counted in the writer's turn."""
        preferred = await ctx.deps.read_review_model_name()
        try:
            model = resolve_review_model(ctx.model, preferred=preferred, resolver=self.model_resolver, env_var=REVIEW_MODEL_ENV_VAR)
        except ModelNameError as error:
            source = "the story's review model" if (preferred or "").strip() else REVIEW_MODEL_ENV_VAR
            raise ReadingFailedError(f"{source} is not a usable model, so the reading could not run: {error}") from error
        sub_usage = RunUsage()
        try:
            taste = await ctx.deps.read_taste()
            prompt = reading_request(user_words(ctx), text, taste=taste)
            agent = create_reader_agent(model)
            async with asyncio.timeout(READER_TIMEOUT_SECONDS):
                try:
                    result = await agent.run(
                        prompt,
                        usage=sub_usage,
                        usage_limits=UsageLimits(request_limit=READER_REQUEST_LIMIT),
                    )
                except UnexpectedModelBehavior as error:
                    if not error.message.startswith(_REASONING_CUT_OFF):
                        raise
                    result = await agent.run(
                        prompt,
                        usage=sub_usage,
                        usage_limits=UsageLimits(request_limit=READER_REQUEST_LIMIT),
                        model_settings=OpenRouterModelSettings(
                            max_tokens=READER_MAX_OUTPUT_TOKENS,
                            openrouter_reasoning={"effort": READER_RETRY_REASONING_EFFORT},
                        ),
                    )
        except Exception as error:
            raise ReadingFailedError(f"The reader could not be reached ({type(error).__name__}: {str(error)[:200]}); judge the work on your own.") from error
        finally:
            ctx.usage.incr(sub_usage)
        return result.output
