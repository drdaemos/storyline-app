"""Load available models from the configured LLM provider."""

import asyncio
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ConfigDict
from pydantic_ai.models import parse_model_id

DEFAULT_CACHE_TTL_SECONDS = 300.0
DEFAULT_REQUEST_TIMEOUT_SECONDS = 10.0
ANTHROPIC_API_VERSION = "2023-06-01"


class ModelEntry(BaseModel):
    """A selectable model offered by the configured provider."""

    model_config = ConfigDict(frozen=True)

    id: str
    """Full ``provider:model`` identifier accepted by ``set_model``."""
    label: str
    """Human-readable display name, falling back to the provider-local model id."""
    provider: str
    """Provider prefix, e.g. ``openrouter``, ``openai``, or ``anthropic``."""
    context_length: int | None = None
    """Maximum context window in tokens when reported by the provider."""


class ModelCatalogResult(BaseModel):
    """The models loaded from the configured provider, or why they could not be loaded."""

    model_config = ConfigDict(frozen=True)

    provider: str
    models: tuple[ModelEntry, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class _OpenAICompatibleSpec:
    default_base_url: str
    api_key_env: str
    base_url_env: str | None = None
    require_api_key: bool = True
    require_api_key_unless_custom_base_url: bool = False


_OPENAI_COMPATIBLE_PROVIDERS: Mapping[str, _OpenAICompatibleSpec] = {
    "openai": _OpenAICompatibleSpec(
        default_base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        base_url_env="OPENAI_BASE_URL",
        require_api_key_unless_custom_base_url=True,
    ),
    "openai-chat": _OpenAICompatibleSpec(
        default_base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        base_url_env="OPENAI_BASE_URL",
        require_api_key_unless_custom_base_url=True,
    ),
    "openai-responses": _OpenAICompatibleSpec(
        default_base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
        base_url_env="OPENAI_BASE_URL",
        require_api_key_unless_custom_base_url=True,
    ),
    "deepseek": _OpenAICompatibleSpec(default_base_url="https://api.deepseek.com/v1", api_key_env="DEEPSEEK_API_KEY"),
    "groq": _OpenAICompatibleSpec(default_base_url="https://api.groq.com/openai/v1", api_key_env="GROQ_API_KEY"),
    "mistral": _OpenAICompatibleSpec(default_base_url="https://api.mistral.ai/v1", api_key_env="MISTRAL_API_KEY"),
    "xai": _OpenAICompatibleSpec(default_base_url="https://api.x.ai/v1", api_key_env="XAI_API_KEY"),
    "together": _OpenAICompatibleSpec(default_base_url="https://api.together.xyz/v1", api_key_env="TOGETHER_API_KEY"),
    "fireworks": _OpenAICompatibleSpec(default_base_url="https://api.fireworks.ai/inference/v1", api_key_env="FIREWORKS_API_KEY"),
    "ollama": _OpenAICompatibleSpec(
        default_base_url="http://localhost:11434/v1",
        api_key_env="OLLAMA_API_KEY",
        base_url_env="OLLAMA_BASE_URL",
        require_api_key=False,
    ),
}


def configured_provider(model_name: str) -> str:
    """Return the provider prefix of a configured ``provider:model`` name, or an empty string if absent."""
    provider_name, _ = parse_model_id(model_name.strip())
    return provider_name.strip() if provider_name else ""


def filter_model_entries(models: Sequence[ModelEntry], query: str) -> list[ModelEntry]:
    """Filter and rank ``models`` by case-insensitive whitespace-separated tokens against id and label."""
    normalized = query.strip().casefold()
    if not normalized:
        return list(models)
    tokens = normalized.split()
    ranked: list[tuple[int, int, ModelEntry]] = []
    for index, entry in enumerate(models):
        entry_id = entry.id.casefold()
        entry_label = entry.label.casefold()
        raw_id = entry_id.removeprefix(f"{entry.provider.casefold()}:")
        if not all(token in entry_id or token in entry_label for token in tokens):
            continue
        if entry_id == normalized or raw_id == normalized or entry_label == normalized:
            tier = 0
        elif entry_label.startswith(normalized) or raw_id.startswith(normalized) or entry_id.startswith(normalized):
            tier = 1
        else:
            tier = 2
        ranked.append((tier, index, entry))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return [entry for _, _, entry in ranked]


class ModelCatalog:
    """Fetches and caches the model catalog for the configured LLM provider."""

    def __init__(
        self,
        *,
        default_model_name: str,
        cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
        environ: Mapping[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._provider = configured_provider(default_model_name)
        self._cache_ttl_seconds = cache_ttl_seconds
        self._timeout_seconds = timeout_seconds
        self._environ = environ
        self._transport = transport
        self._clock = clock
        self._lock = asyncio.Lock()
        self._cached: ModelCatalogResult | None = None
        self._cached_at: float | None = None

    @property
    def provider(self) -> str:
        """The configured provider name inferred from the default model."""
        return self._provider

    async def list_models(self, *, force_refresh: bool = False) -> ModelCatalogResult:
        """Return models from the configured provider, serving from TTL cache when fresh."""
        if not force_refresh and self._is_cache_fresh():
            assert self._cached is not None
            return self._cached

        async with self._lock:
            if not force_refresh and self._is_cache_fresh():
                assert self._cached is not None
                return self._cached
            result = await self._fetch()
            if result.error is None:
                self._cached = result
                self._cached_at = self._clock()
            return result

    def _is_cache_fresh(self) -> bool:
        if self._cached is None or self._cached_at is None or self._cache_ttl_seconds <= 0:
            return False
        return (self._clock() - self._cached_at) < self._cache_ttl_seconds

    def _env(self, key: str) -> str:
        source = os.environ if self._environ is None else self._environ
        return source.get(key, "").strip()

    async def _fetch(self) -> ModelCatalogResult:
        provider = self._provider
        if not provider:
            return ModelCatalogResult(
                provider="",
                error="No model provider is configured; enter a provider:model name manually.",
            )
        try:
            if provider == "openrouter":
                models = await self._fetch_openrouter(provider)
            elif provider == "anthropic":
                models = await self._fetch_anthropic(provider)
            elif provider == "google":
                models = await self._fetch_google(provider)
            elif provider in _OPENAI_COMPATIBLE_PROVIDERS:
                models = await self._fetch_openai_compatible(provider, _OPENAI_COMPATIBLE_PROVIDERS[provider])
            else:
                return ModelCatalogResult(
                    provider=provider,
                    error=f"Loading models from {provider!r} is not supported; enter a provider:model name manually.",
                )
        except _CatalogError as error:
            return ModelCatalogResult(provider=provider, error=str(error))

        return ModelCatalogResult(provider=provider, models=_dedupe_and_sort(models))

    async def _get_json(self, url: str, *, headers: Mapping[str, str] | None = None, params: Mapping[str, str] | None = None) -> object:
        request_headers = {"Accept": "application/json", **(headers or {})}
        try:
            async with httpx.AsyncClient(timeout=self._timeout_seconds, transport=self._transport) as client:
                response = await client.get(url, headers=request_headers, params=params)
        except httpx.TimeoutException:
            raise _CatalogError(f"Timed out loading models from {self._provider}.") from None
        except httpx.HTTPError:
            raise _CatalogError(f"Could not reach {self._provider} to load models.") from None

        if response.status_code >= 400:
            raise _CatalogError(f"{self._provider} answered HTTP {response.status_code} when listing models.")
        try:
            payload: object = response.json()
        except ValueError:
            raise _CatalogError(f"{self._provider} returned an unreadable model list.") from None
        return payload

    async def _fetch_openrouter(self, provider: str) -> list[ModelEntry]:
        headers: dict[str, str] = {}
        if api_key := self._env("OPENROUTER_API_KEY"):
            headers["Authorization"] = f"Bearer {api_key}"
        if app_url := self._env("OPENROUTER_APP_URL"):
            headers["HTTP-Referer"] = app_url
        if app_title := self._env("OPENROUTER_APP_TITLE"):
            headers["X-Title"] = app_title
        payload = await self._get_json("https://openrouter.ai/api/v1/models", headers=headers)
        items = _extract_items(payload, field="data", provider=provider)
        models: list[ModelEntry] = []
        for item in items:
            raw_id = _string_field(item, "id")
            if not raw_id or not _openrouter_outputs_text(item):
                continue
            label = _string_field(item, "name") or raw_id
            models.append(
                ModelEntry(
                    id=f"{provider}:{raw_id}",
                    label=label,
                    provider=provider,
                    context_length=_positive_int(item.get("context_length")),
                )
            )
        return models

    async def _fetch_anthropic(self, provider: str) -> list[ModelEntry]:
        api_key = self._env("ANTHROPIC_API_KEY")
        if not api_key:
            raise _CatalogError("Set ANTHROPIC_API_KEY to load models from anthropic.")
        base_url = (self._env("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
        url = f"{base_url}/models" if base_url.endswith("/v1") else f"{base_url}/v1/models"
        payload = await self._get_json(
            url,
            headers={"x-api-key": api_key, "anthropic-version": ANTHROPIC_API_VERSION},
            params={"limit": "1000"},
        )
        items = _extract_items(payload, field="data", provider=provider)
        models: list[ModelEntry] = []
        for item in items:
            raw_id = _string_field(item, "id")
            if not raw_id:
                continue
            label = _string_field(item, "display_name") or raw_id
            models.append(ModelEntry(id=f"{provider}:{raw_id}", label=label, provider=provider))
        return models

    async def _fetch_google(self, provider: str) -> list[ModelEntry]:
        api_key = self._env("GOOGLE_API_KEY") or self._env("GEMINI_API_KEY")
        if not api_key:
            raise _CatalogError("Set GOOGLE_API_KEY (or GEMINI_API_KEY) to load models from google.")
        payload = await self._get_json(
            "https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": api_key},
            params={"pageSize": "1000"},
        )
        items = _extract_items(payload, field="models", provider=provider)
        models: list[ModelEntry] = []
        for item in items:
            raw_name = _string_field(item, "name")
            if not raw_name or not _google_supports_generate_content(item):
                continue
            raw_id = raw_name.removeprefix("models/").strip()
            if not raw_id:
                continue
            label = _string_field(item, "displayName") or raw_id
            models.append(
                ModelEntry(
                    id=f"{provider}:{raw_id}",
                    label=label,
                    provider=provider,
                    context_length=_positive_int(item.get("inputTokenLimit")),
                )
            )
        return models

    async def _fetch_openai_compatible(self, provider: str, spec: _OpenAICompatibleSpec) -> list[ModelEntry]:
        custom_base_url = self._env(spec.base_url_env) if spec.base_url_env else ""
        base_url = (custom_base_url or spec.default_base_url).rstrip("/")
        api_key = self._env(spec.api_key_env)
        needs_key = spec.require_api_key and not (spec.require_api_key_unless_custom_base_url and custom_base_url)
        if needs_key and not api_key:
            raise _CatalogError(f"Set {spec.api_key_env} to load models from {provider}.")
        headers: dict[str, str] = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if provider.startswith("openai") and (project := self._env("OPENAI_PROJECT")):
            headers["OpenAI-Project"] = project
        payload = await self._get_json(f"{base_url}/models", headers=headers)
        items = _extract_items(payload, field="data", provider=provider, allow_root_list=True)
        models: list[ModelEntry] = []
        for item in items:
            raw_id = _string_field(item, "id")
            if not raw_id:
                continue
            label = _string_field(item, "name") or _string_field(item, "display_name") or raw_id
            models.append(
                ModelEntry(
                    id=f"{provider}:{raw_id}",
                    label=label,
                    provider=provider,
                    context_length=_positive_int(item.get("context_length")),
                )
            )
        return models


class _CatalogError(RuntimeError):
    """Internal error normalized into ``ModelCatalogResult.error``."""


def _extract_items(payload: object, *, field: str, provider: str, allow_root_list: bool = False) -> list[dict[str, object]]:
    raw_items: object
    if allow_root_list and isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        raw_items = payload.get(field)
    else:
        raw_items = None
    if not isinstance(raw_items, list):
        raise _CatalogError(f"{provider} returned an unexpected model list format.")
    return [item for item in raw_items if isinstance(item, dict)]


def _string_field(item: Mapping[str, object], key: str) -> str:
    value = item.get(key)
    return value.strip() if isinstance(value, str) else ""


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _openrouter_outputs_text(item: Mapping[str, object]) -> bool:
    architecture = item.get("architecture")
    if not isinstance(architecture, dict):
        return True
    modalities = architecture.get("output_modalities")
    if not isinstance(modalities, list) or not modalities:
        return True
    return "text" in modalities


def _google_supports_generate_content(item: Mapping[str, object]) -> bool:
    methods = item.get("supportedGenerationMethods")
    if not isinstance(methods, list) or not methods:
        return True
    return "generateContent" in methods


def _dedupe_and_sort(models: Sequence[ModelEntry]) -> tuple[ModelEntry, ...]:
    by_id: dict[str, ModelEntry] = {}
    for entry in models:
        if entry.id not in by_id:
            by_id[entry.id] = entry
    return tuple(sorted(by_id.values(), key=lambda entry: (entry.label.casefold(), entry.id.casefold())))
