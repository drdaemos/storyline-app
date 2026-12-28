/** One function per protocol operation, over the HTTP API. */
import type { LoreFileSummary, ModelList, Operation, PresetSummary, Reaction, StoryList } from '@/protocol/types'
import { authHeaders } from './auth'
import { connectRoomStream } from './sse'
import type { RoomStream, RoomStreamHandlers, RoomStreamOptions } from './sse'

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

/** Failures a retry may fix: no answer, a timeout, or a server or proxy that is down for a moment. */
const TRANSIENT_STATUSES = new Set([0, 408, 429, 500, 502, 503, 504])

export function isTransientError(error: unknown): boolean {
  return error instanceof ApiError && TRANSIENT_STATUSES.has(error.status)
}

export function describeError(error: unknown): string {
  if (error instanceof Error) return error.message
  return 'Something went wrong.'
}

const API_ROOT = '/api'

function storyPath(story: string, rest = ''): string {
  return `${API_ROOT}/stories/${encodeURIComponent(story)}${rest}`
}

function detailOf(body: unknown, status: number): string {
  if (typeof body === 'object' && body !== null && 'detail' in body) {
    const detail = (body as { detail: unknown }).detail
    if (typeof detail === 'string' && detail) return detail
    if (Array.isArray(detail)) {
      const messages = detail
        .map((item) => (typeof item === 'object' && item !== null ? (item as { msg?: unknown }).msg : null))
        .filter((message): message is string => typeof message === 'string')
      if (messages.length > 0) return messages.join('; ')
    }
  }
  if (status === 401) return 'You are signed out.'
  return `The server answered ${status}.`
}

export const DEFAULT_TIMEOUT = 15_000

export interface RequestOptions {
  /** Give up on an answer after this many milliseconds; a phone that lost its network may otherwise wait for minutes. */
  timeout?: number
}

function authHeadersWithSignal(signal: AbortSignal): Promise<Record<string, string>> {
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(new Error('Request aborted while fetching token.'))
    if (signal.aborted) {
      onAbort()
      return
    }
    signal.addEventListener('abort', onAbort, { once: true })
    authHeaders().then(
      (headers) => {
        signal.removeEventListener('abort', onAbort)
        resolve(headers)
      },
      (error) => {
        signal.removeEventListener('abort', onAbort)
        reject(error)
      }
    )
  })
}

async function request<T>(method: string, path: string, body?: unknown, options: RequestOptions = {}): Promise<T> {
  const timeout = options.timeout ?? DEFAULT_TIMEOUT
  const controller = new AbortController()
  let timedOut = false
  const timer =
    timeout > 0
      ? setTimeout(() => {
          timedOut = true
          controller.abort()
        }, timeout)
      : undefined
  try {
    let headers: Record<string, string>
    try {
      headers = { Accept: 'application/json', ...(await authHeadersWithSignal(controller.signal)) }
    } catch {
      throw new ApiError(0, timedOut ? 'The server did not answer in time.' : 'Could not reach the server.')
    }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    let response: Response
    try {
      response = await fetch(path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: controller.signal,
      })
    } catch {
      throw new ApiError(0, timedOut ? 'The server did not answer in time.' : 'Could not reach the server.')
    }
    return await readResponse<T>(response, () => timedOut)
  } finally {
    clearTimeout(timer)
  }
}

async function readResponse<T>(response: Response, timedOut: () => boolean): Promise<T> {
  let text: string
  try {
    text = await response.text()
  } catch {
    throw new ApiError(0, timedOut() ? 'The server did not answer in time.' : 'The connection dropped.')
  }
  let parsed: unknown
  if (text) {
    try {
      parsed = JSON.parse(text)
    } catch {
      parsed = undefined
    }
  }
  if (!response.ok) throw new ApiError(response.status, detailOf(parsed, response.status))
  return parsed as T
}

export function listStories(): Promise<StoryList> {
  return request('GET', `${API_ROOT}/stories`)
}

export function listPresets(): Promise<{ presets: PresetSummary[] }> {
  return request('GET', `${API_ROOT}/presets`)
}

export function listModels(): Promise<ModelList> {
  return request('GET', `${API_ROOT}/models`)
}

export function createStory(name: string, preset?: string | null): Promise<{ name: string }> {
  return request('POST', `${API_ROOT}/stories`, { name, preset: preset ?? null })
}

export function openStory(
  story: string,
  handlers: RoomStreamHandlers,
  options?: RoomStreamOptions
): RoomStream {
  return connectRoomStream(story, handlers, options)
}

/** How long a prompt may wait for the server's answer before it is tried again. */
export const PROMPT_TIMEOUT = 15_000

/**
 * Send a prompt. `promptId` names it across retries: the server takes a prompt with an id it has
 * already taken only once, so sending again after a lost answer never doubles it.
 */
export async function sendPrompt(story: string, text: string, promptId?: string): Promise<void> {
  const body = promptId === undefined ? { text } : { text, prompt_id: promptId }
  await request('POST', storyPath(story, '/prompts'), body, { timeout: PROMPT_TIMEOUT })
}

export async function interrupt(story: string): Promise<void> {
  await request('POST', storyPath(story, '/interrupt'))
}

export async function setModel(story: string, modelName: string): Promise<void> {
  await request('PUT', storyPath(story, '/model'), { model_name: modelName })
}

export async function setReviewModel(story: string, modelName: string | null): Promise<void> {
  await request('PUT', storyPath(story, '/review-model'), { model_name: modelName })
}

export function undoLastTurn(story: string): Promise<{ undone: boolean }> {
  return request('POST', storyPath(story, '/undo'))
}

/** Tell the writer how its latest turn landed; the room answers with a notice. */
export async function react(story: string, reaction: Reaction): Promise<void> {
  await request('POST', storyPath(story, '/reactions'), { reaction })
}

export async function clearConversation(story: string): Promise<void> {
  await request('POST', storyPath(story, '/clear'))
}

export function readScript(story: string): Promise<{ text: string }> {
  return request('GET', storyPath(story, '/script'))
}

export function listLore(story: string): Promise<{ files: LoreFileSummary[] }> {
  return request('GET', storyPath(story, '/lore'))
}

export function readLore(story: string, filename: string): Promise<{ filename: string; text: string }> {
  return request('GET', storyPath(story, `/lore/${filename.split('/').map(encodeURIComponent).join('/')}`))
}

/** Every operation of the protocol; `parity.test.ts` fails when one is missing. */
export const OPERATION_CLIENT: Record<Operation, (...args: never[]) => unknown> = {
  list_stories: listStories,
  list_presets: listPresets,
  list_models: listModels,
  create_story: createStory,
  open_story: openStory,
  send_prompt: sendPrompt,
  interrupt,
  set_model: setModel,
  set_review_model: setReviewModel,
  undo_last_turn: undoLastTurn,
  clear_conversation: clearConversation,
  read_script: readScript,
  list_lore: listLore,
  read_lore: readLore,
  react,
}
