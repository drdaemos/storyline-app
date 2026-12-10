#!/usr/bin/env python3
"""Minimal stdlib CLI client for Storyline's Streamable HTTP operator MCP endpoint."""

import json
import os
import sys
import urllib.error
import urllib.request

DEFAULT_URL = "https://storyline-app.up.railway.app/mcp"
TOKEN_ENV = "STORYLINE_OPERATOR_TOKEN"
URL_ENV = "STORYLINE_OPERATOR_MCP_URL"


def _rpc(url: str, token: str, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
    payload: dict[str, object] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        payload["params"] = params
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        sys.stderr.write(f"HTTP {error.code}: {detail}\n")
        raise SystemExit(1) from None
    except urllib.error.URLError as error:
        sys.stderr.write(f"Connection failed: {error.reason}\n")
        raise SystemExit(1) from None
    if not isinstance(body, dict):
        sys.stderr.write("Unexpected non-object JSON-RPC response.\n")
        raise SystemExit(1)
    if "error" in body:
        sys.stderr.write(f"JSON-RPC error: {json.dumps(body['error'], indent=2)}\n")
        raise SystemExit(1)
    result = body.get("result")
    if not isinstance(result, dict):
        sys.stderr.write("Missing result object in JSON-RPC response.\n")
        raise SystemExit(1)
    return result


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        sys.stderr.write("Usage:\n  operator_mcp.py tools\n  operator_mcp.py call <tool_name> ['<json_arguments>']\n")
        return 2

    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        sys.stderr.write(f"Missing {TOKEN_ENV} environment variable.\n")
        return 1
    url = os.environ.get(URL_ENV, DEFAULT_URL).strip() or DEFAULT_URL

    command = argv[1]
    if command == "tools":
        result = _rpc(url, token, "tools/list")
        tools = result.get("tools", [])
        if isinstance(tools, list):
            for tool in tools:
                if isinstance(tool, dict):
                    annotations = tool.get("annotations")
                    readonly = isinstance(annotations, dict) and annotations.get("readOnlyHint") is True
                    destructive = isinstance(annotations, dict) and annotations.get("destructiveHint") is True
                    tag = "read" if readonly else ("destructive" if destructive else "write")
                    print(f"[{tag}] {tool.get('name')}: {tool.get('description', '')}")
        return 0

    if command == "call":
        if len(argv) < 3:
            sys.stderr.write("Usage: operator_mcp.py call <tool_name> ['<json_arguments>']\n")
            return 2
        tool_name = argv[2]
        raw_args = argv[3] if len(argv) > 3 else "{}"
        try:
            arguments = json.loads(raw_args)
        except json.JSONDecodeError as error:
            sys.stderr.write(f"Invalid JSON arguments: {error}\n")
            return 2
        if not isinstance(arguments, dict):
            sys.stderr.write("Tool arguments must be a JSON object.\n")
            return 2

        result = _rpc(url, token, "tools/call", {"name": tool_name, "arguments": arguments})
        if result.get("isError") is True:
            sys.stderr.write(f"Tool error: {json.dumps(result.get('content'), indent=2)}\n")
            return 1
        if "structuredContent" in result:
            structured = result["structuredContent"]
            output = structured["result"] if isinstance(structured, dict) and set(structured) == {"result"} else structured
            print(json.dumps(output, indent=2, ensure_ascii=False))
            return 0
        content = result.get("content", [])
        if isinstance(content, list) and content and isinstance(content[0], dict) and isinstance(content[0].get("text"), str):
            print(content[0]["text"])
            return 0
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    sys.stderr.write(f"Unknown command: {command!r}\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
