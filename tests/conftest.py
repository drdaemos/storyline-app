"""Process-level test safety: hermetic environment for every test.

LLM SDK clients refuse to construct without an API key in env; tests must never
depend on a developer's real keys, so dummy keys are provided when absent
(outbound calls stay forbidden — processors are mocked per testing rules).
"""

import os

import pytest
from pydantic_ai import models

_API_KEY_VARS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY")


@pytest.fixture(autouse=True)
def _isolate_process_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", False)
    for name in _API_KEY_VARS:
        if not os.environ.get(name):
            monkeypatch.setenv(name, "test-key")
