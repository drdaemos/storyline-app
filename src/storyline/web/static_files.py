"""Serving the built frontend as a single-page app."""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

INDEX_FILENAME = "index.html"
RESERVED_PREFIXES = ("api", "mcp")
ASSETS_PREFIX = "assets/"
IMMUTABLE_CACHE = {"Cache-Control": "public, max-age=31536000, immutable"}
NO_CACHE = {"Cache-Control": "no-cache"}


def default_static_dir() -> Path:
    """Return ``static/`` at the repository root, where the frontend build is written."""
    return Path(__file__).resolve().parents[3] / "static"


def mount_frontend(app: FastAPI, static_dir: Path) -> bool:
    """Serve ``static_dir`` at ``/``, answering paths that are not files with ``index.html``; ``/api`` and ``/mcp`` stay 404s.

    Register this after every other route. Returns whether there was a frontend to serve.
    """
    root = static_dir.resolve()
    index = root / INDEX_FILENAME
    if not index.is_file():
        return False

    @app.get("/{path:path}", include_in_schema=False)
    async def frontend(path: str) -> FileResponse:
        if any(path == prefix or path.startswith(f"{prefix}/") for prefix in RESERVED_PREFIXES) or "\x00" in path:
            raise HTTPException(status_code=404, detail="Not Found")
        try:
            requested = (root / path).resolve()
        except (OSError, ValueError):
            raise HTTPException(status_code=404, detail="Not Found") from None
        if requested.is_relative_to(root) and requested.is_file():
            headers = IMMUTABLE_CACHE if path.startswith(ASSETS_PREFIX) else (NO_CACHE if requested == index else None)
            return FileResponse(requested, headers=headers)
        return FileResponse(index, headers=NO_CACHE)

    return True
