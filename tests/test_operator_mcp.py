"""Tests for the opt-in, read-only operator Streamable HTTP MCP endpoint at /mcp."""

import json

import httpx
import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from storyline.agent import create_writer_agent
from storyline.web.app import create_app
from storyline.web.operator_auth import OperatorAuthenticator, hash_operator_token
from storyline.web.settings import WebConfigurationError, WebSettings
from storyline.web.user_workspaces import DirectoryUserWorkspaces
from tests.web_support import ALICE, DEFAULT_MODEL, FakeAuthenticator, http_client

OPERATOR_TOKEN = "slop_test_secret_token_0123456789abcdef"
ROTATED_TOKEN = "slop_rotated_secret_token_fedcba9876543210"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _mcp_app(tmp_path, *, hashes: tuple[str, ...] | None = None, with_frontend: bool = False):
    static_dir = tmp_path / "static"
    if with_frontend:
        static_dir.mkdir(parents=True)
        (static_dir / "index.html").write_text("<html><body>SPA</body></html>", encoding="utf-8")
    operator_auth = OperatorAuthenticator(hashes) if hashes is not None else None
    return create_app(
        authenticator=FakeAuthenticator(),
        workspaces=DirectoryUserWorkspaces(tmp_path / "data"),
        agent=create_writer_agent(),
        default_model_name=DEFAULT_MODEL,
        static_dir=static_dir,
        operator_authenticator=operator_auth,
    )


async def _mcp_rpc(client: httpx.AsyncClient, payload: dict[str, object], *, token: str | None = OPERATOR_TOKEN) -> httpx.Response:
    headers = dict(MCP_HEADERS)
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return await client.post("/mcp", headers=headers, json=payload)


def test_settings_validate_operator_token_hashes() -> None:
    assert WebSettings.from_environment({}).operator_authenticator() is None

    digest = hash_operator_token(OPERATOR_TOKEN)
    auth = WebSettings.from_environment({"STORYLINE_OPERATOR_TOKEN_HASHES": f" {digest} , {hash_operator_token(ROTATED_TOKEN)} "}).operator_authenticator()
    assert auth is not None
    auth.authenticate({"Authorization": f"Bearer {OPERATOR_TOKEN}"})
    auth.authenticate({"Authorization": f"Bearer {ROTATED_TOKEN}"})

    with pytest.raises(WebConfigurationError, match="SHA-256"):
        WebSettings.from_environment({"STORYLINE_OPERATOR_TOKEN_HASHES": "plaintext-token-not-a-hash"}).operator_authenticator()


@pytest.mark.asyncio
async def test_mcp_is_disabled_and_never_serves_spa_or_mcp_responses(tmp_path) -> None:
    app_with_spa = _mcp_app(tmp_path / "spa", hashes=None, with_frontend=True)
    app_without_spa = _mcp_app(tmp_path / "bare", hashes=None, with_frontend=False)

    async with http_client(app_with_spa) as client:
        get_resp = await client.get("/mcp")
        post_resp = await _mcp_rpc(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    async with http_client(app_without_spa) as client:
        bare_post_resp = await _mcp_rpc(client, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert get_resp.status_code == 404
    assert post_resp.status_code in (404, 405)
    assert bare_post_resp.status_code == 404


@pytest.mark.asyncio
async def test_mcp_enforces_operator_auth_and_isolates_from_user_auth(tmp_path) -> None:
    app = _mcp_app(tmp_path, hashes=(hash_operator_token(OPERATOR_TOKEN),))
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}

    async with http_client(app) as client:
        missing = await _mcp_rpc(client, payload, token=None)
        wrong = await _mcp_rpc(client, payload, token="wrong-token")
        clerk_user_token = await _mcp_rpc(client, payload, token="alice-token")
        query_param = await client.post(f"/mcp?token={OPERATOR_TOKEN}", headers=MCP_HEADERS, json=payload)
        operator_on_user_api = await client.get("/api/stories", headers={"Authorization": f"Bearer {OPERATOR_TOKEN}"})
        user_on_user_api = await client.get("/api/stories", headers=ALICE)

    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert wrong.status_code == 401
    assert clerk_user_token.status_code == 401
    assert query_param.status_code == 401
    assert operator_on_user_api.status_code == 401
    assert user_on_user_api.status_code == 200


@pytest.mark.asyncio
async def test_mcp_end_to_end_lists_tools_and_reads_stories_across_users(tmp_path) -> None:
    workspaces = DirectoryUserWorkspaces(tmp_path / "data")
    alice_ws = workspaces.workspace_for("alice")
    story = await alice_ws.create_story(name="harbor")
    await story.append_script(text="First paragraph.\n\nSecond paragraph.")
    await story.write_lore(filename="sealed/secret.md", content="---\nsummary: Sealed secret.\nkeywords: secret\n---\n\nHidden truth.")
    await story.write_taste(content="Dark coastal noir.")
    await story.write_message_history(
        message_history=[
            ModelRequest(parts=[UserPromptPart(content="Write the opening.")]),
            ModelResponse(parts=[TextPart(content="Done — check the quay.")]),
        ]
    )
    bob_ws = workspaces.workspace_for("bob")
    await bob_ws.create_story(name="oasis")

    app = _mcp_app(tmp_path, hashes=(hash_operator_token(OPERATOR_TOKEN), hash_operator_token(ROTATED_TOKEN)))

    async with http_client(app) as client:
        init_resp = await _mcp_rpc(
            client,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "test-harness", "version": "1.0"},
                },
            },
        )
        assert init_resp.status_code == 200
        assert init_resp.json()["result"]["serverInfo"]["name"] == "storyline-operator"

        tools_resp = await _mcp_rpc(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token=ROTATED_TOKEN)
        assert tools_resp.status_code == 200
        tools = {tool["name"]: tool for tool in tools_resp.json()["result"]["tools"]}
        read_tools = {
            "list_users",
            "list_stories",
            "get_story_overview",
            "list_turns",
            "get_turns",
            "search_chat",
            "read_script",
            "read_lore",
            "read_taste",
        }
        mutating_tools = {
            "create_story",
            "append_script",
            "replace_in_script",
            "write_lore",
            "write_agenda",
            "write_clocks",
            "write_setup",
            "write_model",
            "write_taste",
        }
        destructive_tools = {"delete_lore", "truncate_turns", "archive_history"}
        assert set(tools) == read_tools | mutating_tools | destructive_tools
        assert all(tools[name]["annotations"]["readOnlyHint"] is True for name in read_tools)
        assert all(tools[name]["annotations"]["readOnlyHint"] is False for name in mutating_tools | destructive_tools)
        assert all(tools[name]["annotations"]["destructiveHint"] is True for name in destructive_tools)

        async def call_tool(name: str, arguments: dict[str, object]) -> object:
            response = await _mcp_rpc(
                client,
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
            )
            assert response.status_code == 200
            result = response.json()["result"]
            assert result.get("isError") is not True, result
            if "structuredContent" in result:
                structured = result["structuredContent"]
                return structured["result"] if isinstance(structured, dict) and set(structured) == {"result"} else structured
            return json.loads(result["content"][0]["text"])

        users = await call_tool("list_users", {})
        assert [user["user_id"] for user in users] == ["alice", "bob"]

        stories = await call_tool("list_stories", {"user_id": "alice"})
        assert [item["name"] for item in stories] == ["harbor"]

        overview = await call_tool("get_story_overview", {"user_id": "alice", "story": "harbor"})
        assert overview["script_paragraphs"] == 2
        assert overview["turn_count"] == 1

        turn_list = await call_tool("list_turns", {"user_id": "alice", "story": "harbor"})
        assert turn_list["total_turns"] == 1
        assert turn_list["turns"][0]["user_preview"] == "Write the opening."

        turns = await call_tool("get_turns", {"user_id": "alice", "story": "harbor", "start": 1, "include_raw": True})
        assert turns[0]["user_prompt"] == "Write the opening."
        assert turns[0]["writer_reply"] == "Done — check the quay."
        assert len(turns[0]["raw_messages"]) == 2

        hits = await call_tool("search_chat", {"user_id": "alice", "story": "harbor", "query": "quay"})
        assert len(hits) == 1 and hits[0]["turn_index"] == 1

        lore = await call_tool("read_lore", {"user_id": "alice", "story": "harbor", "filename": "sealed/secret.md"})
        assert lore["sealed"] is True
        assert "Hidden truth." in lore["text"]

        script = await call_tool("read_script", {"user_id": "alice", "story": "harbor", "start_paragraph": 2, "end_paragraph": 2})
        assert script["text"] == "Second paragraph."

        taste = await call_tool("read_taste", {"user_id": "alice"})
        assert isinstance(taste, str) and taste.strip() == "Dark coastal noir."

        # Exercise admin write + destructive tools over MCP.
        await call_tool("replace_in_script", {"user_id": "alice", "story": "harbor", "find": "Second paragraph.", "replace": "Revised second."})
        revised = await call_tool("read_script", {"user_id": "alice", "story": "harbor", "start_paragraph": 2, "end_paragraph": 2})
        assert revised["text"] == "Revised second."

        await call_tool("write_agenda", {"user_id": "alice", "story": "harbor", "items": [{"id": "a1", "title": "Fix pacing", "status": "open"}]})
        updated_overview = await call_tool("get_story_overview", {"user_id": "alice", "story": "harbor"})
        assert [item["title"] for item in updated_overview["agenda"]] == ["Fix pacing"]

        truncated = await call_tool("truncate_turns", {"user_id": "alice", "story": "harbor", "keep_turns": 0})
        assert truncated == {"previous_turns": 1, "kept_turns": 0}
        assert (await call_tool("list_turns", {"user_id": "alice", "story": "harbor"}))["total_turns"] == 0
