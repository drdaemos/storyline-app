"""Operator MCP endpoint (Streamable HTTP) mounted at ``/mcp`` when enabled."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from storyline.inspect import (
    ChatHit,
    LoreDocument,
    ScriptSlice,
    StoryInspectionService,
    StoryOverview,
    StorySummary,
    TruncateResult,
    TurnDetail,
    TurnList,
    UserSummary,
)
from storyline.web.errors import AuthenticationError
from storyline.web.operator_auth import OperatorAuthenticator
from storyline.workspace import AgendaItem, Clock, StorySetup, TextEdit

MCP_PATH = "/mcp"
MCP_PREFIX = "mcp"
_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
_MUTATING = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OperatorMcp:
    """Mounted route and lifespan manager for the operator MCP endpoint."""

    route: Route
    session_manager: StreamableHTTPSessionManager

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        async with self.session_manager.run():
            yield


class _AuthenticatedMcpApp:
    """ASGI gate requiring a valid operator Bearer token before handing off to Streamable HTTP MCP."""

    def __init__(self, *, authenticator: OperatorAuthenticator, session_manager: StreamableHTTPSessionManager) -> None:
        self._authenticator = authenticator
        self._session_manager = session_manager

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = {name.decode("latin-1").lower(): value.decode("latin-1") for name, value in scope.get("headers", ())}
        method = str(scope.get("method", ""))
        try:
            self._authenticator.authenticate(headers)
        except AuthenticationError as error:
            logger.warning("Operator MCP auth rejected (%s %s): %s", method, MCP_PATH, error)
            response = JSONResponse({"detail": str(error)}, status_code=401, headers={"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        await self._session_manager.handle_request(scope, receive, send)


def create_operator_mcp(*, authenticator: OperatorAuthenticator, service: StoryInspectionService) -> OperatorMcp:
    """Build the stateless Streamable HTTP operator MCP endpoint backed by ``StoryInspectionService``."""
    server = FastMCP(
        name="storyline-operator",
        instructions="Operator access to Storyline user workspaces, stories, state and conversation turns for debugging and administration.",
        stateless_http=True,
        json_response=True,
        streamable_http_path=MCP_PATH,
        # Bearer token authentication gates every request; host headers vary behind Railway's edge proxy.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @server.tool(annotations=_READ_ONLY)
    async def list_users() -> list[UserSummary]:
        """List every known user workspace with story count, active story, and whether a taste profile exists."""
        logger.info("operator_mcp tool=list_users")
        return await service.list_users()

    @server.tool(annotations=_READ_ONLY)
    async def list_stories(user_id: str) -> list[StorySummary]:
        """List every story belonging to a user with preset, model, turn/paragraph/lore/state counts."""
        logger.info("operator_mcp tool=list_stories user_id=%s", user_id)
        return await service.list_stories(user_id)

    @server.tool(annotations=_READ_ONLY)
    async def get_story_overview(user_id: str, story: str) -> StoryOverview:
        """Return a story's structured state (setup, model, lore index, agenda, clocks, rolls, reactions, stats)."""
        logger.info("operator_mcp tool=get_story_overview user_id=%s story=%s", user_id, story)
        return await service.get_story_overview(user_id, story)

    @server.tool(annotations=_READ_ONLY)
    async def list_turns(user_id: str, story: str, offset: int = 0, limit: int = 20) -> TurnList:
        """List conversation turns with prompt/reply previews, tools invoked, error and sealed flags."""
        logger.info("operator_mcp tool=list_turns user_id=%s story=%s offset=%d limit=%d", user_id, story, offset, limit)
        return await service.list_turns(user_id, story, offset=offset, limit=limit)

    @server.tool(annotations=_READ_ONLY)
    async def get_turns(
        user_id: str,
        story: str,
        start: int = 1,
        end: int | None = None,
        include_raw: bool = False,
    ) -> list[TurnDetail]:
        """Fetch full details for 1-indexed turns [start, end] (inclusive; defaults to one turn). Set include_raw=True for raw Pydantic AI messages."""
        logger.info("operator_mcp tool=get_turns user_id=%s story=%s start=%d end=%s include_raw=%s", user_id, story, start, end, include_raw)
        return await service.get_turns(user_id, story, start=start, end=end, include_raw=include_raw)

    @server.tool(annotations=_READ_ONLY)
    async def search_chat(
        user_id: str,
        story: str,
        query: str,
        role: Literal["user", "writer", "tool"] | None = None,
        tool_name: str | None = None,
        limit: int = 20,
    ) -> list[ChatHit]:
        """Search a story's conversation history by substring, optionally filtered by role or tool_name."""
        logger.info("operator_mcp tool=search_chat user_id=%s story=%s role=%s tool_name=%s", user_id, story, role, tool_name)
        return await service.search_chat(user_id, story, query=query, role=role, tool_name=tool_name, limit=limit)

    @server.tool(annotations=_READ_ONLY)
    async def read_script(
        user_id: str,
        story: str,
        start_paragraph: int | None = None,
        end_paragraph: int | None = None,
    ) -> ScriptSlice:
        """Read a story's script, or a 1-indexed inclusive paragraph range."""
        logger.info("operator_mcp tool=read_script user_id=%s story=%s start=%s end=%s", user_id, story, start_paragraph, end_paragraph)
        return await service.read_script(user_id, story, start_paragraph=start_paragraph, end_paragraph=end_paragraph)

    @server.tool(annotations=_READ_ONLY)
    async def read_lore(user_id: str, story: str, filename: str) -> LoreDocument:
        """Read one Markdown lore file (public ``name.md`` or sealed ``sealed/name.md``)."""
        logger.info("operator_mcp tool=read_lore user_id=%s story=%s filename=%s", user_id, story, filename)
        return await service.read_lore(user_id, story, filename=filename)

    @server.tool(annotations=_READ_ONLY)
    async def read_taste(user_id: str) -> str:
        """Read a user's cross-story taste profile."""
        logger.info("operator_mcp tool=read_taste user_id=%s", user_id)
        return await service.read_taste(user_id)

    @server.tool(annotations=_MUTATING)
    async def create_story(user_id: str, story: str, preset: str | None = None) -> str:
        """Create a new story in a user's workspace with an optional preset id."""
        logger.info("operator_mcp tool=create_story user_id=%s story=%s preset=%s", user_id, story, preset)
        return await service.create_story(user_id, story, preset=preset)

    @server.tool(annotations=_MUTATING)
    async def append_script(user_id: str, story: str, text: str) -> TextEdit:
        """Append text to a story's script."""
        logger.info("operator_mcp tool=append_script user_id=%s story=%s", user_id, story)
        return await service.append_script(user_id, story, text=text)

    @server.tool(annotations=_MUTATING)
    async def replace_in_script(user_id: str, story: str, find: str, replace: str) -> TextEdit:
        """Replace one unique passage in a story's script."""
        logger.info("operator_mcp tool=replace_in_script user_id=%s story=%s", user_id, story)
        return await service.replace_in_script(user_id, story, find=find, replace=replace)

    @server.tool(annotations=_MUTATING)
    async def write_lore(user_id: str, story: str, filename: str, content: str) -> TextEdit:
        """Create or replace a lore file (public ``name.md`` or sealed ``sealed/name.md``)."""
        logger.info("operator_mcp tool=write_lore user_id=%s story=%s filename=%s", user_id, story, filename)
        return await service.write_lore(user_id, story, filename=filename, content=content)

    @server.tool(annotations=_DESTRUCTIVE)
    async def delete_lore(user_id: str, story: str, filename: str) -> str:
        """Delete a lore file."""
        logger.info("operator_mcp tool=delete_lore user_id=%s story=%s filename=%s", user_id, story, filename)
        await service.delete_lore(user_id, story, filename=filename)
        return f"Deleted {filename}."

    @server.tool(annotations=_MUTATING)
    async def write_agenda(user_id: str, story: str, items: list[AgendaItem]) -> list[AgendaItem]:
        """Replace a story's agenda."""
        logger.info("operator_mcp tool=write_agenda user_id=%s story=%s count=%d", user_id, story, len(items))
        return await service.write_agenda(user_id, story, items=items)

    @server.tool(annotations=_MUTATING)
    async def write_clocks(user_id: str, story: str, clocks: list[Clock]) -> list[Clock]:
        """Replace a story's clocks."""
        logger.info("operator_mcp tool=write_clocks user_id=%s story=%s count=%d", user_id, story, len(clocks))
        return await service.write_clocks(user_id, story, clocks=clocks)

    @server.tool(annotations=_MUTATING)
    async def write_setup(user_id: str, story: str, preset: str, mechanics: list[str]) -> StorySetup:
        """Replace a story's setup record (preset id and mechanic ids)."""
        logger.info("operator_mcp tool=write_setup user_id=%s story=%s preset=%s", user_id, story, preset)
        return await service.write_setup(user_id, story, preset=preset, mechanics=mechanics)

    @server.tool(annotations=_MUTATING)
    async def write_model(user_id: str, story: str, model_name: str) -> str:
        """Set the model remembered for a story."""
        logger.info("operator_mcp tool=write_model user_id=%s story=%s model=%s", user_id, story, model_name)
        return await service.write_model(user_id, story, model_name=model_name)

    @server.tool(annotations=_MUTATING)
    async def write_taste(user_id: str, content: str) -> str:
        """Replace a user's cross-story taste profile."""
        logger.info("operator_mcp tool=write_taste user_id=%s", user_id)
        await service.write_taste(user_id, content=content)
        return "Updated taste profile."

    @server.tool(annotations=_DESTRUCTIVE)
    async def truncate_turns(user_id: str, story: str, keep_turns: int) -> TruncateResult:
        """Keep the first ``keep_turns`` turns of conversation history (0 clears history)."""
        logger.info("operator_mcp tool=truncate_turns user_id=%s story=%s keep_turns=%d", user_id, story, keep_turns)
        return await service.truncate_turns(user_id, story, keep_turns=keep_turns)

    @server.tool(annotations=_DESTRUCTIVE)
    async def archive_history(user_id: str, story: str) -> str:
        """Move a story's conversation history aside (e.g. to recover from corrupted history) and return the archive path."""
        logger.info("operator_mcp tool=archive_history user_id=%s story=%s", user_id, story)
        return await service.archive_history(user_id, story)

    # Initialize FastMCP's session manager once so it can be run inside FastAPI's lifespan.
    server.streamable_http_app()
    session_manager = server.session_manager
    asgi_app = _AuthenticatedMcpApp(authenticator=authenticator, session_manager=session_manager)
    return OperatorMcp(route=Route(MCP_PATH, endpoint=asgi_app), session_manager=session_manager)
