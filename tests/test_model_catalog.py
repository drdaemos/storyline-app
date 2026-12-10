"""Tests for provider model catalog loading, filtering, caching, and error handling."""

import httpx
import pytest

from storyline.agent import ModelCatalog, ModelEntry, configured_provider, filter_model_entries


class _StubClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.asyncio
async def test_openrouter_catalog_loads_filters_non_text_and_sends_headers() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "meta/muse-spark-1.3",
                        "name": "Meta: Muse Spark 1.3",
                        "context_length": 128000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                    {
                        "id": "anthropic/claude-sonnet-4.5",
                        "name": "Anthropic: Claude Sonnet 4.5",
                        "context_length": 200000,
                        "architecture": {"output_modalities": ["text"]},
                    },
                    {
                        "id": "black-forest-labs/flux-pro",
                        "name": "Flux Pro",
                        "architecture": {"output_modalities": ["image"]},
                    },
                    {
                        "id": "anthropic/claude-sonnet-4.5",
                        "name": "Duplicate should be ignored",
                        "context_length": 200000,
                    },
                ]
            },
        )

    catalog = ModelCatalog(
        default_model_name="openrouter:meta/muse-spark-1.3",
        environ={
            "OPENROUTER_API_KEY": "or-secret",
            "OPENROUTER_APP_URL": "https://storyline.test",
            "OPENROUTER_APP_TITLE": "Storyline",
        },
        transport=httpx.MockTransport(handler),
    )

    result = await catalog.list_models()

    assert result.error is None
    assert result.provider == "openrouter"
    assert [entry.id for entry in result.models] == [
        "openrouter:anthropic/claude-sonnet-4.5",
        "openrouter:meta/muse-spark-1.3",
    ]
    assert result.models[0].label == "Anthropic: Claude Sonnet 4.5"
    assert result.models[0].context_length == 200000
    assert len(seen) == 1
    assert str(seen[0].url) == "https://openrouter.ai/api/v1/models"
    assert seen[0].headers["authorization"] == "Bearer or-secret"
    assert seen[0].headers["http-referer"] == "https://storyline.test"
    assert seen[0].headers["x-title"] == "Storyline"


@pytest.mark.asyncio
async def test_openai_catalog_preserves_provider_prefix_and_respects_custom_base_url() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"id": "gpt-4.1"}, {"id": "o3"}]})

    catalog = ModelCatalog(
        default_model_name="openai-responses:gpt-4.1",
        environ={"OPENAI_BASE_URL": "http://localhost:9000/v1/"},
        transport=httpx.MockTransport(handler),
    )

    result = await catalog.list_models()

    assert result.error is None
    assert result.provider == "openai-responses"
    assert [entry.id for entry in result.models] == ["openai-responses:gpt-4.1", "openai-responses:o3"]
    assert str(seen[0].url) == "http://localhost:9000/v1/models"
    assert "authorization" not in seen[0].headers


@pytest.mark.asyncio
async def test_openai_catalog_requires_key_when_using_default_url() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"data": []})

    catalog = ModelCatalog(
        default_model_name="openai:gpt-4.1",
        environ={},
        transport=httpx.MockTransport(handler),
    )

    result = await catalog.list_models()

    assert not called
    assert result.models == ()
    assert result.error is not None and "OPENAI_API_KEY" in result.error


@pytest.mark.asyncio
async def test_anthropic_catalog_loads_display_names_with_version_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "claude-sonnet-4-5-20250929", "display_name": "Claude Sonnet 4.5"},
                    {"id": "claude-haiku-4-5-20251001", "display_name": "Claude Haiku 4.5"},
                ]
            },
        )

    catalog = ModelCatalog(
        default_model_name="anthropic:claude-sonnet-4-5-20250929",
        environ={"ANTHROPIC_API_KEY": "ant-secret"},
        transport=httpx.MockTransport(handler),
    )

    result = await catalog.list_models()

    assert result.error is None
    assert [entry.id for entry in result.models] == [
        "anthropic:claude-haiku-4-5-20251001",
        "anthropic:claude-sonnet-4-5-20250929",
    ]
    assert result.models[1].label == "Claude Sonnet 4.5"
    assert seen[0].headers["x-api-key"] == "ant-secret"
    assert seen[0].headers["anthropic-version"] == "2023-06-01"


@pytest.mark.asyncio
async def test_google_catalog_filters_generate_content_and_strips_models_prefix() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemini-2.5-pro",
                        "displayName": "Gemini 2.5 Pro",
                        "inputTokenLimit": 1048576,
                        "supportedGenerationMethods": ["generateContent", "countTokens"],
                    },
                    {
                        "name": "models/text-embedding-004",
                        "displayName": "Text Embedding",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                ]
            },
        )

    catalog = ModelCatalog(
        default_model_name="google:gemini-2.5-pro",
        environ={"GEMINI_API_KEY": "gem-secret"},
        transport=httpx.MockTransport(handler),
    )

    result = await catalog.list_models()

    assert result.error is None
    assert [entry.id for entry in result.models] == ["google:gemini-2.5-pro"]
    assert result.models[0].label == "Gemini 2.5 Pro"
    assert result.models[0].context_length == 1048576
    assert seen[0].headers["x-goog-api-key"] == "gem-secret"


@pytest.mark.asyncio
async def test_together_root_list_and_ollama_keyless_catalogs_work() -> None:
    together_catalog = ModelCatalog(
        default_model_name="together:meta-llama/Llama-3.3-70B",
        environ={"TOGETHER_API_KEY": "tog-key"},
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[{"id": "meta-llama/Llama-3.3-70B"}])),
    )
    ollama_catalog = ModelCatalog(
        default_model_name="ollama:qwen3:32b",
        environ={},
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"data": [{"id": "qwen3:32b"}]})),
    )

    together_result = await together_catalog.list_models()
    ollama_result = await ollama_catalog.list_models()

    assert [entry.id for entry in together_result.models] == ["together:meta-llama/Llama-3.3-70B"]
    assert [entry.id for entry in ollama_result.models] == ["ollama:qwen3:32b"]


@pytest.mark.asyncio
async def test_unsupported_provider_and_http_errors_return_readable_messages() -> None:
    unsupported = ModelCatalog(default_model_name="bedrock:anthropic.claude-v2", environ={})
    unsupported_result = await unsupported.list_models()
    assert unsupported_result.models == ()
    assert unsupported_result.error is not None and "bedrock" in unsupported_result.error

    failing = ModelCatalog(
        default_model_name="openrouter:meta/muse-spark-1.3",
        environ={},
        transport=httpx.MockTransport(lambda _: httpx.Response(502, text="bad gateway")),
    )
    failing_result = await failing.list_models()
    assert failing_result.models == ()
    assert failing_result.error is not None and "502" in failing_result.error

    def timeout_handler(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    timed_out = ModelCatalog(
        default_model_name="openrouter:meta/muse-spark-1.3",
        environ={},
        transport=httpx.MockTransport(timeout_handler),
    )
    timed_out_result = await timed_out.list_models()
    assert timed_out_result.models == ()
    assert timed_out_result.error is not None and "Timed out" in timed_out_result.error


@pytest.mark.asyncio
async def test_catalog_caches_success_until_ttl_and_does_not_cache_errors() -> None:
    calls = 0
    should_fail = True

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if should_fail:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"id": f"vendor/model-{calls}", "name": f"Model {calls}"}]})

    clock = _StubClock()
    catalog = ModelCatalog(
        default_model_name="openrouter:vendor/model-1",
        cache_ttl_seconds=60.0,
        environ={},
        transport=httpx.MockTransport(handler),
        clock=clock,
    )

    first = await catalog.list_models()
    assert first.error is not None
    assert calls == 1

    should_fail = False
    second = await catalog.list_models()
    assert second.error is None
    assert [entry.id for entry in second.models] == ["openrouter:vendor/model-2"]
    assert calls == 2

    clock.advance(30.0)
    cached = await catalog.list_models()
    assert cached == second
    assert calls == 2

    clock.advance(35.0)
    refreshed = await catalog.list_models()
    assert [entry.id for entry in refreshed.models] == ["openrouter:vendor/model-3"]
    assert calls == 3


def test_configured_provider_and_filter_model_entries() -> None:
    assert configured_provider("openrouter:meta/muse-spark-1.3") == "openrouter"
    assert configured_provider("no-provider") == ""

    entries = (
        ModelEntry(id="openrouter:anthropic/claude-sonnet-4.5", label="Anthropic: Claude Sonnet 4.5", provider="openrouter"),
        ModelEntry(id="openrouter:anthropic/claude-haiku-4.5", label="Anthropic: Claude Haiku 4.5", provider="openrouter"),
        ModelEntry(id="openrouter:google/gemini-2.5-pro", label="Google: Gemini 2.5 Pro", provider="openrouter"),
    )

    assert [entry.id for entry in filter_model_entries(entries, "claude sonnet")] == [
        "openrouter:anthropic/claude-sonnet-4.5",
    ]
    assert [entry.id for entry in filter_model_entries(entries, "google/gemini-2.5-pro")] == [
        "openrouter:google/gemini-2.5-pro",
    ]
    assert filter_model_entries(entries, "nonexistent") == []
