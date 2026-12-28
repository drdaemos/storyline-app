/**
 * The room against a fake server over the real client and event stream, through what a phone does
 * to connections: the network drops, answers get lost, a stream goes silent, the page sleeps.
 */
import { effectScope, ref } from 'vue'
import type { EffectScope } from 'vue'
import type { Entry, RoomEvent, RoomSnapshot } from '@/protocol/types'
import { useRoom } from './useRoom'
import type { Room, RoomTiming } from './useRoom'

const TIMING: RoomTiming = {
  confirmWithin: 60,
  quietLimit: 40,
  retryDelay: 10,
  maxRetryDelay: 30,
  stream: { initialDelay: 5, maxDelay: 20, staleAfter: 5_000 },
}

interface Subscriber {
  send(chunk: string): void
  deaf: boolean
}

/** One story's room on a server, reached through `fetch`. */
class FakeServer {
  online = true
  /** Take the next prompts, then fail to answer, as when the connection drops mid-request. */
  loseAnswers = 0
  /** Refuse the next prompts with this status. */
  refuseWith: number | null = null
  /** Streams opened from now on deliver their snapshot and then nothing, like a dead connection. */
  deafStreams = false
  entries: Entry[] = []
  queue: string[] = []
  activity: RoomSnapshot['activity'] = 'idle'
  promptBodies: Array<{ text: string; prompt_id?: string }> = []
  streamsOpened = 0
  private takenIds = new Set<string>()
  private subscribers: Subscriber[] = []

  undoCalls = 0
  reactionCalls = 0
  onUndo: (() => Promise<Response>) | null = null
  onReaction: (() => Promise<Response>) | null = null

  readonly fetch = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    if (!this.online) throw new TypeError('Failed to fetch')
    const url = String(input)
    if (url.endsWith('/events')) return this.openStream(init.signal ?? null)
    if (url.endsWith('/prompts')) return this.takePrompt(JSON.parse(String(init.body)))
    if (url.endsWith('/undo')) {
      this.undoCalls++
      return this.onUndo ? this.onUndo() : new Response(JSON.stringify({ undone: true }), { status: 200 })
    }
    if (url.endsWith('/reactions')) {
      this.reactionCalls++
      return this.onReaction ? this.onReaction() : new Response(JSON.stringify({ accepted: true }), { status: 202 })
    }
    return new Response(null, { status: 404 })
  }

  /** Something the room does while nobody may be listening, e.g. the writer starting. */
  emit(event: RoomEvent): void {
    if (event.type === 'activity_changed') this.activity = event.activity
    for (const subscriber of this.subscribers) {
      if (!subscriber.deaf) subscriber.send(`event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`)
    }
  }

  keepalive(): void {
    for (const subscriber of this.subscribers) {
      if (!subscriber.deaf) subscriber.send(': keepalive\n\n')
    }
  }

  /** Every stream opened so far stops delivering, without ending. */
  silenceStreams(): void {
    for (const subscriber of this.subscribers) subscriber.deaf = true
  }

  private snapshot(): RoomSnapshot {
    return {
      story: 'tale',
      preset: 'default',
      model_name: 'muse-1',
      model_from_story: false,
      review_model_name: null,
      entries: [...this.entries],
      hidden_entries: 0,
      agenda: [],
      agenda_error: null,
      clocks: [],
      hidden_clocks: 0,
      activity: this.activity,
      tool_name: null,
      queue: [...this.queue],
      archived_conversation: null,
    }
  }

  private openStream(signal: AbortSignal | null): Response {
    this.streamsOpened++
    const encoder = new TextEncoder()
    let controller: ReadableStreamDefaultController<Uint8Array>
    const subscriber: Subscriber = {
      deaf: this.deafStreams,
      send: (chunk) => {
        try {
          controller.enqueue(encoder.encode(chunk))
        } catch {
          // The client went away.
        }
      },
    }
    const body = new ReadableStream<Uint8Array>({
      start: (started) => {
        controller = started
        started.enqueue(encoder.encode(`event: snapshot\ndata: ${JSON.stringify(this.snapshot())}\n\n`))
      },
      cancel: () => {
        this.subscribers = this.subscribers.filter((other) => other !== subscriber)
      },
    })
    signal?.addEventListener('abort', () => {
      this.subscribers = this.subscribers.filter((other) => other !== subscriber)
    })
    this.subscribers.push(subscriber)
    return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream' } })
  }

  private takePrompt(body: { text: string; prompt_id?: string }): Response {
    this.promptBodies.push(body)
    if (this.refuseWith !== null) {
      return new Response(JSON.stringify({ detail: 'Refused.' }), { status: this.refuseWith })
    }
    const id = body.prompt_id
    if (id === undefined || !this.takenIds.has(id)) {
      if (id !== undefined) this.takenIds.add(id)
      this.entries.push({ kind: 'message', role: 'user', text: body.text, reply_id: null })
      this.emit({ type: 'user_message_added', text: body.text })
    }
    if (this.loseAnswers > 0) {
      this.loseAnswers--
      throw new TypeError('The network connection was lost.')
    }
    return new Response('{}', { status: 202 })
  }
}

let server: FakeServer
let scope: EffectScope
let room: Room
const story = ref('tale')

function openRoom(): void {
  scope = effectScope()
  room = scope.run(() => useRoom(story, TIMING))!
}

const userTexts = () =>
  room.state.value.entries.flatMap((entry) =>
    entry.kind === 'message' && entry.role === 'user' ? [entry.text] : []
  )

async function type(text: string): Promise<void> {
  room.setDraft(text)
  await room.send()
}

function setVisibility(state: DocumentVisibilityState): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
  document.dispatchEvent(new Event('visibilitychange'))
}

beforeEach(async () => {
  server = new FakeServer()
  vi.stubGlobal('fetch', server.fetch)
  story.value = 'tale'
  openRoom()
  await vi.waitFor(() => expect(room.connection.value.status).toBe('open'))
})

afterEach(() => {
  scope.stop()
  vi.unstubAllGlobals()
})

describe('sending a prompt', () => {
  it('shows the prompt at once, and the room’s message takes its place', async () => {
    room.setDraft('  Write the storm.  ')
    const sending = room.send()
    expect(room.state.value.outbox).toEqual([expect.objectContaining({ text: 'Write the storm.', status: 'sending' })])
    expect(room.state.value.draft).toBe('')
    await sending
    await vi.waitFor(() => expect(userTexts()).toEqual(['Write the storm.']))
    expect(room.state.value.outbox).toEqual([])
    expect(server.promptBodies).toEqual([{ text: 'Write the storm.', prompt_id: expect.any(String) }])
  })

  it('keeps a prompt sent offline, says so, and sends it once when the network is back', async () => {
    server.online = false
    const sending = type('Write the storm.')
    await vi.waitFor(() => expect(room.state.value.outbox[0]?.status).toBe('retrying'))
    expect(room.state.value.draft).toBe('')

    server.online = true
    window.dispatchEvent(new Event('online'))
    await sending
    await vi.waitFor(() => expect(userTexts()).toEqual(['Write the storm.']))
    expect(room.state.value.outbox).toEqual([])
    expect(server.entries).toHaveLength(1)
  })

  it('sends a prompt whose answer was lost again with the same id, and the room has it once', async () => {
    server.loseAnswers = 1
    await type('Write the storm.')
    await vi.waitFor(() => expect(room.state.value.outbox).toEqual([]))
    const ids = server.promptBodies.map((body) => body.prompt_id)
    expect(ids).toHaveLength(2)
    expect(ids[0]).toBe(ids[1])
    expect(server.entries).toHaveLength(1)
    expect(userTexts()).toEqual(['Write the storm.'])
  })

  it('reconnects when the server took a prompt that the stream never showed', async () => {
    server.silenceStreams()
    await type('Write the storm.')
    expect(room.state.value.outbox[0]?.status).toBe('sent')
    expect(userTexts()).toEqual([])
    await vi.waitFor(() => expect(userTexts()).toEqual(['Write the storm.']))
    expect(room.state.value.outbox).toEqual([])
    expect(server.streamsOpened).toBe(2)
  })

  it('hands a refused prompt back to the input and says why', async () => {
    server.refuseWith = 400
    room.setDraft('Write the storm.')
    const sending = room.send()
    room.setDraft('typed meanwhile')
    await sending
    expect(room.state.value.outbox).toEqual([])
    expect(room.state.value.draft).toBe('Write the storm.\n\ntyped meanwhile')
    expect(room.state.value.entries.at(-1)).toMatchObject({ kind: 'notice', level: 'error', text: 'Refused.' })
  })

  it('stops trying a prompt for a story the user left', async () => {
    server.online = false
    const sending = type('Write the storm.')
    await vi.waitFor(() => expect(room.state.value.outbox[0]?.status).toBe('retrying'))
    story.value = 'other'
    await sending
    const tries = server.promptBodies.length
    server.online = true
    window.dispatchEvent(new Event('online'))
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(server.promptBodies.length).toBe(tries)
    expect(room.state.value.outbox).toEqual([])
  })
})

describe('coming back to the page', () => {
  it('catches up on what happened while the page slept', async () => {
    setVisibility('hidden')
    server.silenceStreams()
    server.entries.push({ kind: 'message', role: 'writer', text: 'The storm broke.', reply_id: null })
    server.emit({ type: 'activity_changed', activity: 'writing', tool_name: null })
    await new Promise((resolve) => setTimeout(resolve, TIMING.quietLimit + 10))

    setVisibility('visible')
    await vi.waitFor(() => expect(room.state.value.activity).toBe('writing'))
    expect(room.state.value.entries.at(-1)).toMatchObject({ text: 'The storm broke.' })
    expect(server.streamsOpened).toBe(2)
  })

  it('keeps a stream that is still talking when the page is shown again', async () => {
    setVisibility('hidden')
    server.keepalive()
    await new Promise((resolve) => setTimeout(resolve, 5))
    setVisibility('visible')
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(server.streamsOpened).toBe(1)
  })

  it('reconnects at once when the network comes back', async () => {
    window.dispatchEvent(new Event('online'))
    await vi.waitFor(() => expect(server.streamsOpened).toBe(2))
    await vi.waitFor(() => expect(room.connection.value.status).toBe('open'))
  })

  it('shows events sent after a reconnect, and the prompt sent through it', async () => {
    window.dispatchEvent(new Event('online'))
    await type('Write the storm.')
    await vi.waitFor(() => expect(room.connection.value.status).toBe('open'))
    server.emit({ type: 'activity_changed', activity: 'thinking', tool_name: null })
    await vi.waitFor(() => expect(room.state.value.activity).toBe('thinking'))
    await vi.waitFor(() => expect(userTexts()).toEqual(['Write the storm.']))
    expect(room.state.value.outbox).toEqual([])
  })
})

describe('room operations', () => {
  it('deduplicates concurrent undo and reaction requests while one is in flight', async () => {
    let finishUndo!: (response: Response) => void
    let finishReact!: (response: Response) => void
    server.onUndo = () => new Promise<Response>((resolve) => (finishUndo = resolve))
    server.onReaction = () => new Promise<Response>((resolve) => (finishReact = resolve))

    const firstUndo = room.undo()
    const secondUndo = room.undo()
    const firstReact = room.react('liked')
    const secondReact = room.react('liked')
    await vi.waitFor(() => expect(finishUndo).toBeDefined())
    await vi.waitFor(() => expect(finishReact).toBeDefined())
    finishUndo(new Response(JSON.stringify({ undone: true }), { status: 200 }))
    finishReact(new Response(JSON.stringify({ accepted: true }), { status: 202 }))
    await Promise.all([firstUndo, secondUndo, firstReact, secondReact])

    expect(server.undoCalls).toBe(1)
    expect(server.reactionCalls).toBe(1)
  })

  it('drops an error notice from an undo started on a previous story', async () => {
    let finishUndo!: (response: Response) => void
    server.onUndo = () => new Promise<Response>((resolve) => (finishUndo = resolve))

    const pendingUndo = room.undo()
    await vi.waitFor(() => expect(finishUndo).toBeDefined())
    story.value = 'other'
    await vi.waitFor(() => expect(room.connection.value.status).toBe('open'))

    finishUndo(new Response(JSON.stringify({ detail: 'Cannot undo.' }), { status: 409 }))
    await pendingUndo
    expect(room.state.value.entries.some((entry) => entry.kind === 'notice')).toBe(false)
  })
})
