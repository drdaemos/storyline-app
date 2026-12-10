---
name: storyline-operator
description: >-
  Inspect, debug, or administer live Storyline user workspaces, stories, scripts,
  lore, state (agenda, clocks, rolls, reactions, setup, taste), and conversation
  turns on the deployed Railway instance via the Storyline operator MCP endpoint.
  Use whenever the user asks about live/production/deployed stories, chats, or
  workspaces on storyline-app.up.railway.app.
---

# Storyline Operator MCP

Use this skill to work with live Storyline stories and chats on the Railway deployment (`https://storyline-app.up.railway.app/mcp`).

## Choosing the call path

1. **Native MCP tools available (Desktop App / CLI / IDE):** If the `storyline-operator` MCP server is connected directly (via `.agents/plugins/storyline-operator`), call its MCP tools directly.
2. **Remote Agents / Web App (no custom MCP UI):** Use the bundled stdlib helper script [operator_mcp.py](./scripts/operator_mcp.py), which authenticates with `$STORYLINE_OPERATOR_TOKEN` (a proxy-swapped HTTP secret scoped to `storyline-app.up.railway.app`).

If `$STORYLINE_OPERATOR_TOKEN` is unset, emit a host-scoped credential prompt so the user can save it securely (never ask them to paste the token in chat):

```xml
<credential-card kind="http_secret" label="Storyline Operator MCP Token" allowed-hosts="storyline-app.up.railway.app" env-var="STORYLINE_OPERATOR_TOKEN" reason="Authenticate against the live Storyline operator MCP endpoint at https://storyline-app.up.railway.app/mcp"></credential-card>
```

## Helper CLI Usage

List all tools and their read/write/destructive tags:

```bash
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py tools
```

Call any tool with a JSON object of arguments:

```bash
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py call list_users
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py call list_stories '{"user_id": "<user_id>"}'
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py call get_story_overview '{"user_id": "<user_id>", "story": "<story>"}'
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py call list_turns '{"user_id": "<user_id>", "story": "<story>", "offset": 0, "limit": 20}'
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py call get_turns '{"user_id": "<user_id>", "story": "<story>", "start": 1, "end": 5, "include_raw": false}'
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py call search_chat '{"user_id": "<user_id>", "story": "<story>", "query": "lantern"}'
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py call read_script '{"user_id": "<user_id>", "story": "<story>", "start_paragraph": 1, "end_paragraph": 10}'
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py call read_lore '{"user_id": "<user_id>", "story": "<story>", "filename": "sealed/vera.md"}'
python3 .agents/skills/storyline-operator/scripts/operator_mcp.py call read_taste '{"user_id": "<user_id>"}'
```

## Available Tools

- **Read:** `list_users`, `list_stories`, `get_story_overview`, `list_turns`, `get_turns` (pass `include_raw: true` for raw Pydantic AI messages), `search_chat`, `read_script`, `read_lore`, `read_taste`.
- **Write:** `create_story`, `append_script`, `replace_in_script`, `write_lore`, `write_agenda`, `write_clocks`, `write_setup`, `write_model`, `write_taste`.
- **Destructive:** `delete_lore`, `truncate_turns`, `archive_history`.

## Safety & Workflow Notes

- Start with `list_users` → `list_stories` → `get_story_overview` / `list_turns` before pulling full turns or scripts, so large stories stay within context limits.
- Confirm with the user before calling destructive tools (`delete_lore`, `truncate_turns`, `archive_history`) on production stories.
- Mutations are automatically rejected if a user currently has an active live room open for that story.
- Never print `$STORYLINE_OPERATOR_TOKEN` or commit it to git.
