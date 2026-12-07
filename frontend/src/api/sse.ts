/**
 * Server-sent events read with `fetch`, because the stream needs a bearer header and `EventSource`
 * cannot send one. `SseParser` is pure; `connectRoomStream` adds reconnecting around it.
 */
import { isRoomEvent } from '@/protocol/types'
import type { RoomEvent, RoomSnapshot } from '@/protocol/types'
import { authHeaders, hasTokenProvider } from './auth'

export interface SseMessage {
  event: string
  data: string
}

/** Incremental parser for the `text/event-stream` format; chunks may split anywhere. */
export class SseParser {
  private buffer = ''
  private pendingCarriageReturn = false
  private event = ''
  private data: string[] = []
  private hasData = false

  feed(chunk: string): SseMessage[] {
    let text = this.buffer + chunk
    this.buffer = ''
    if (text.length === 0) return []
    if (this.pendingCarriageReturn && text.startsWith('\n')) text = text.slice(1)
    this.pendingCarriageReturn = false
    const messages: SseMessage[] = []
    let start = 0
    let index = 0
    while (index < text.length) {
      const char = text[index]
      if (char !== '\n' && char !== '\r') {
        index++
        continue
      }
      const message = this.line(text.slice(start, index))
      if (message) messages.push(message)
      index += this.breakLength(text, index)
      start = index
    }
    this.buffer = text.slice(start)
    return messages
  }

  /** A line ends with LF, CR or CRLF; a CR at the end of a chunk may be the first half of a CRLF. */
  private breakLength(text: string, index: number): number {
    if (text[index] !== '\r') return 1
    if (text[index + 1] === '\n') return 2
    if (index + 1 === text.length) this.pendingCarriageReturn = true
    return 1
  }

  private line(line: string): SseMessage | null {
    if (line === '') return this.dispatch()
    if (line.startsWith(':')) return null
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'event') this.event = value
    else if (field === 'data') {
      this.data.push(value)
      this.hasData = true
    }
    return null
  }

  private dispatch(): SseMessage | null {
    const message = this.hasData ? { event: this.event || 'message', data: this.data.join('\n') } : null
    this.event = ''
    this.data = []
    this.hasData = false
    return message
  }
}

export type StreamStatus = 'connecting' | 'open' | 'reconnecting' | 'failed'

export interface RoomStreamHandlers {
  onSnapshot(snapshot: RoomSnapshot): void
  onEvent(event: RoomEvent): void
  onStatus(status: StreamStatus, detail?: string): void
}

export interface RoomStreamOptions {
  fetchImpl?: typeof fetch
  sleep?: (milliseconds: number, signal: AbortSignal) => Promise<void>
  initialDelay?: number
  maxDelay?: number
  /**
   * How long a connection may stay silent before it counts as dead and is replaced. The server
   * sends a keepalive every 10 seconds; a phone that slept or changed networks can leave a
   * connection that never errors and never delivers again.
   */
  staleAfter?: number
  now?: () => number
}

export interface RoomStream {
  close(): void
  /** Drop the connection and open a new one now; its snapshot brings the room up to date. */
  reconnect(): void
  /** Reconnect when nothing has arrived for `milliseconds`, e.g. when the page comes back from the background. */
  reconnectIfQuiet(milliseconds: number): void
}

/** Status codes that retrying cannot fix. */
const FATAL_STATUSES = new Set([400, 403, 404, 422])
/** Consecutive 401s tolerated while a token provider refreshes before declaring sign-out. */
const MAX_UNAUTHORIZED_RETRIES = 2

/** A little over two keepalives. */
export const STALE_AFTER = 25_000

export function streamUrl(story: string): string {
  return `/api/stories/${encodeURIComponent(story)}/events`
}

function delay(milliseconds: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, milliseconds)
    signal.addEventListener(
      'abort',
      () => {
        clearTimeout(timer)
        resolve()
      },
      { once: true }
    )
  })
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text)
  } catch {
    return undefined
  }
}

/** Route one parsed SSE message to the handlers; returns true when it was a snapshot. */
export function routeMessage(message: SseMessage, handlers: RoomStreamHandlers): boolean {
  const payload = parseJson(message.data)
  if (typeof payload !== 'object' || payload === null) return false
  if (message.event === 'snapshot') {
    handlers.onSnapshot(payload as RoomSnapshot)
    return true
  }
  if (isRoomEvent(payload)) handlers.onEvent(payload)
  return false
}

/**
 * Open the room's event stream and keep it open: each connection starts with a snapshot that
 * replaces the room state, a dropped connection is retried with a growing delay, and a
 * connection that falls silent is dropped and replaced.
 */
export function connectRoomStream(
  story: string,
  handlers: RoomStreamHandlers,
  options: RoomStreamOptions = {}
): RoomStream {
  const fetchImpl = options.fetchImpl ?? ((...args) => fetch(...args))
  const sleep = options.sleep ?? delay
  const initialDelay = options.initialDelay ?? 500
  const maxDelay = options.maxDelay ?? 10_000
  const staleAfter = options.staleAfter ?? STALE_AFTER
  const now = options.now ?? (() => Date.now())
  let closed = false
  /** Aborts the current connection. */
  let connection = new AbortController()
  /** Ends the current wait between connections early. */
  let pause = new AbortController()
  let skipDelay = false
  let attempt = 0
  let unauthorizedCount = 0
  let lastHeard = now()
  let watchdog: ReturnType<typeof setTimeout> | undefined

  /** Something arrived (or a connection starts): the connection is alive for another `staleAfter`. */
  function heard(): void {
    lastHeard = now()
    clearTimeout(watchdog)
    const current = connection
    watchdog = setTimeout(() => current.abort(), staleAfter)
  }

  function inactive(signal: AbortSignal): boolean {
    return closed || signal.aborted
  }

  async function fail(response: Response, signal: AbortSignal, fallback?: string): Promise<null> {
    const detail = await failureDetail(response, fallback)
    if (!inactive(signal)) handlers.onStatus('failed', detail)
    return null
  }

  /** Open the stream; null when the server refused it for good. */
  async function open(signal: AbortSignal): Promise<ReadableStreamDefaultReader<Uint8Array> | null> {
    const headers = { Accept: 'text/event-stream', ...(await authHeaders()) }
    if (inactive(signal)) return null
    const response = await fetchImpl(streamUrl(story), { headers, signal })
    if (response.ok && response.body !== null) {
      unauthorizedCount = 0
      return response.body.getReader()
    }
    if (response.status === 401) {
      unauthorizedCount++
      if (hasTokenProvider() && unauthorizedCount <= MAX_UNAUTHORIZED_RETRIES) {
        throw new Error('The event stream answered 401')
      }
      return fail(response, signal, 'You are signed out.')
    }
    unauthorizedCount = 0
    if (!FATAL_STATUSES.has(response.status)) throw new Error(`The event stream answered ${response.status}`)
    return fail(response, signal)
  }

  function deliver(messages: SseMessage[], signal: AbortSignal): boolean {
    for (const message of messages) {
      if (inactive(signal)) return false
      if (!routeMessage(message, handlers)) continue
      if (inactive(signal)) return false
      handlers.onStatus('open')
      attempt = 0
    }
    return true
  }

  async function pump(reader: ReadableStreamDefaultReader<Uint8Array>, signal: AbortSignal): Promise<void> {
    const decoder = new TextDecoder()
    const parser = new SseParser()
    // Some streams do not end a pending read when their request is aborted; cancelling the reader does.
    const cancel = () => void reader.cancel().catch(() => undefined)
    if (inactive(signal)) {
      cancel()
      reader.releaseLock()
      return
    }
    signal.addEventListener('abort', cancel, { once: true })
    try {
      for (;;) {
        const { done, value } = await reader.read()
        if (done || inactive(signal)) return
        heard()
        if (!deliver(parser.feed(decoder.decode(value, { stream: true })), signal)) return
      }
    } finally {
      signal.removeEventListener('abort', cancel)
      reader.releaseLock()
    }
  }

  async function waitBeforeRetry(): Promise<void> {
    pause = new AbortController()
    await sleep(Math.min(maxDelay, initialDelay * 2 ** attempt), pause.signal)
    if (!skipDelay) attempt++
  }

  async function run(): Promise<void> {
    handlers.onStatus('connecting')
    while (!closed) {
      connection = new AbortController()
      skipDelay = false
      heard()
      try {
        const reader = await open(connection.signal)
        if (reader === null) return
        await pump(reader, connection.signal)
      } catch {
        // A dropped, refused or silent connection is retried below.
      } finally {
        clearTimeout(watchdog)
      }
      if (closed) return
      handlers.onStatus('reconnecting')
      if (!skipDelay) await waitBeforeRetry()
    }
  }

  function reconnect(): void {
    if (closed) return
    attempt = 0
    skipDelay = true
    connection.abort()
    pause.abort()
  }

  void run()
  return {
    close: () => {
      closed = true
      clearTimeout(watchdog)
      connection.abort()
      pause.abort()
    },
    reconnect,
    reconnectIfQuiet: (milliseconds) => {
      if (now() - lastHeard >= milliseconds) reconnect()
    },
  }
}

async function failureDetail(response: Response, fallback?: string): Promise<string> {
  const body = parseJson(await response.text().catch(() => ''))
  if (typeof body === 'object' && body !== null && 'detail' in body) {
    const detail = (body as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
  }
  return fallback ?? `The event stream answered ${response.status}`
}
