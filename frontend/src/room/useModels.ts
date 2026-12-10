/** Available models from the configured provider: loaded lazily, cached in memory, and searchable. */
import { computed, ref } from 'vue'
import { describeError, listModels } from '@/api/client'
import type { ModelOption } from '@/protocol/types'

export type ModelCatalogStatus = 'idle' | 'loading' | 'ready' | 'error'

export interface ModelCatalogState {
  status: ModelCatalogStatus
  provider: string
  models: ModelOption[]
  error: string | null
}

function moveCurrentFirst(models: readonly ModelOption[], currentModelName?: string): ModelOption[] {
  if (!currentModelName) return [...models]
  const currentIndex = models.findIndex((model) => model.id === currentModelName)
  if (currentIndex <= 0) return [...models]
  return [models[currentIndex]!, ...models.slice(0, currentIndex), ...models.slice(currentIndex + 1)]
}

function matchTier(model: ModelOption, normalized: string, tokens: readonly string[]): number | null {
  const id = model.id.toLowerCase()
  const label = model.label.toLowerCase()
  if (!tokens.every((token) => id.includes(token) || label.includes(token))) return null

  const prefix = model.provider ? `${model.provider.toLowerCase()}:` : ''
  const rawId = prefix && id.startsWith(prefix) ? id.slice(prefix.length) : id
  if (id === normalized || rawId === normalized || label === normalized) return 0
  if (label.startsWith(normalized) || rawId.startsWith(normalized) || id.startsWith(normalized)) return 1
  return 2
}

/**
 * Filter and rank models by case-insensitive whitespace-separated tokens against both id and label.
 * When the query is empty, the currently active model is placed first so it stays easy to spot in long lists.
 */
export function filterModels(
  models: readonly ModelOption[],
  query: string,
  currentModelName?: string
): ModelOption[] {
  const normalized = query.trim().toLowerCase()
  if (!normalized) return moveCurrentFirst(models, currentModelName)

  const tokens = normalized.split(/\s+/)
  const ranked: Array<{ tier: number; index: number; model: ModelOption }> = []
  for (let index = 0; index < models.length; index++) {
    const model = models[index]!
    const tier = matchTier(model, normalized, tokens)
    if (tier !== null) ranked.push({ tier, index, model })
  }
  ranked.sort((a, b) => a.tier - b.tier || a.index - b.index)
  return ranked.map((item) => item.model)
}

/** Format a context window size compactly, e.g. `200000` -> `200k`, `1048576` -> `1M`. */
export function formatContextLength(tokens: number | null): string | null {
  if (tokens === null || tokens <= 0) return null
  if (tokens >= 1_000_000) {
    const millions = tokens / 1_000_000
    return `${millions >= 10 || Number.isInteger(millions) ? Math.round(millions) : millions.toFixed(1).replace(/\.0$/, '')}M`
  }
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}k`
  return String(tokens)
}

export function useModels() {
  const state = ref<ModelCatalogState>({
    status: 'idle',
    provider: '',
    models: [],
    error: null,
  })
  let pending: Promise<void> | null = null

  async function load(): Promise<void> {
    if (pending !== null) return pending
    state.value = { ...state.value, status: 'loading', error: null }
    const request = (async () => {
      try {
        const result = await listModels()
        if (result.error && result.models.length === 0) {
          state.value = {
            status: 'error',
            provider: result.provider,
            models: [],
            error: result.error,
          }
        } else {
          state.value = {
            status: 'ready',
            provider: result.provider,
            models: result.models,
            error: result.error,
          }
        }
      } catch (error) {
        state.value = {
          ...state.value,
          status: 'error',
          error: describeError(error),
        }
      } finally {
        pending = null
      }
    })()
    pending = request
    return request
  }

  function ensureLoaded(): void {
    if (state.value.status === 'idle' || state.value.status === 'error') {
      void load()
    }
  }

  function reload(): void {
    void load()
  }

  return {
    state: computed(() => state.value),
    ensureLoaded,
    reload,
  }
}

export type ModelCatalog = ReturnType<typeof useModels>
