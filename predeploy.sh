#!/bin/bash
# Check that a deployment can start: the frontend is built and the web server's configuration (.env or environment) works.
# Run after build.sh, before `uv run -m storyline.cli serve --host 0.0.0.0 --port <port>`.
set -euo pipefail
cd "$(dirname "$0")"

uv run --no-sync python - <<'PY'
import os
from pathlib import Path
from dotenv import load_dotenv

from storyline.agent import create_writer_agent, validate_model_name
from storyline.web.settings import WebSettings

load_dotenv(".env")
settings = WebSettings.from_environment()
index = settings.frontend_dir() / "index.html"
if not index.is_file():
    raise SystemExit(f"No built frontend at {index}: run ./build.sh first.")
settings.authenticator()
settings.operator_authenticator()
settings.user_workspaces()
validate_model_name(settings.default_model_name)
create_writer_agent(model_name=settings.default_model_name)
storage_dir = settings.data_dir if settings.auth_enabled else Path(settings.workspace or "")
if storage_dir and storage_dir.exists() and not os.access(storage_dir, os.W_OK):
    raise SystemExit(f"Storage directory is not writable: {storage_dir}")
print(f"OK: auth {'on' if settings.auth_enabled else 'off'}, model {settings.default_model_name}, frontend {index.parent}")
PY
