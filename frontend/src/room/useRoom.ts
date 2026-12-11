/** The live room of one story: its state, its connection, and the things the user can do in it. */
import { computed, onScopeDispose, ref, shallowRef, watch } from 'vue'
import type { Ref } from 'vue'
import {
  clearConversation,
  describeError,
  interrupt,
  openStory,
  react as sendReaction,
  sendPrompt,
  setModel,
  setReviewModel,
  undoLastTurn,
} from '@/api/client'
import { onResume } from '@/api/connectivity'
import type { ResumeReason } from '@/api/connectivity'
import type { Reaction } from '@/protocol/types'
import type { RoomStream, RoomStreamOptions, StreamStatus } from '@/api/sse'
import { DeliveryAbandoned, deliver } from './delivery'
import {
  addOutgoing,
  applyEvent,
  applySnapshot,
  dropOutgoing,
  initialRoomState,
  isOutgoing,
  markOutgoing,
} from './roomState'
import type { RoomState } from './roomState'

export interface Connection {
  status: StreamStatus
  detail: string | null
}

export interface RoomTiming {
  /** A sent prompt the room has not shown after this long means the stream missed it: reconnect. */
  confirmWithin: number
  /** Coming back to the page reconnects when the stream has been silent this long. */
  quietLimit: number
  /** Waits between tries of a prompt that could not be sent. */
  retryDelay: number
  maxRetryDelay: number
  stream?: RoomStreamOptions
}

export const ROOM_TIMING: RoomTiming = {
  confirmWithin: 6_000,
  quietLimit: 12_000,
  retryDelay: 1_000,
  maxRetryDelay: 15_000,
}

function newPromptId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`
}

export function useRoom(story: Ref<string>, timing: RoomTiming = ROOM_TIMING) {
  const state = shallowRef<RoomState>(initialRoomState(story.value))
  const connection = ref<Connection>({ status: 'connecting', detail: null })
  let stream: RoomStream | null = null
  /** Goes up with every story opened, so work for a story the user left stops. */
  let generation = 0
  const timers = new Set<ReturnType<typeof setTimeout>>()
  const wakers = new Set<() => void>()
  const inFlight = new Set<string>()

  function clearPending(): void {
    for (const timer of timers) clearTimeout(timer)
    timers.clear()
    for (const wake of [...wakers]) wake()
    inFlight.clear()
  }

  function later(milliseconds: number, action: () => void): () => void {
    const timer = setTimeout(() => {
      timers.delete(timer)
      action()
    }, milliseconds)
    timers.add(timer)
    return () => {
      clearTimeout(timer)
      timers.delete(timer)
    }
  }

  /** Wait, or less when the device comes back (see `resume`). */
  function wait(milliseconds: number): Promise<void> {
    return new Promise((resolve) => {
      const done = () => {
        cancel()
        wakers.delete(done)
        resolve()
      }
      const cancel = later(milliseconds, done)
      wakers.add(done)
    })
  }

  function connect(name: string): void {
    stream?.close()
    generation++
    clearPending()
    const openedIn = generation
    state.value = initialRoomState(name)
    connection.value = { status: 'connecting', detail: null }
    stream = openStory(
      name,
      {
        onSnapshot: (snapshot) => {
          if (generation !== openedIn) return
          state.value = applySnapshot(state.value, snapshot)
        },
        onEvent: (event) => {
          if (generation !== openedIn) return
          state.value = applyEvent(state.value, event)
        },
        onStatus: (status, detail) => {
          if (generation !== openedIn) return
          connection.value = { status, detail: detail ?? null }
        },
      },
      timing.stream
    )
  }

  /** The device is back: bring the stream up to date and retry waiting prompts now. */
  function resume(reason: ResumeReason): void {
    if (reason === 'online') stream?.reconnect()
    else stream?.reconnectIfQuiet(timing.quietLimit)
    for (const wake of [...wakers]) wake()
  }

  watch(story, connect, { immediate: true })
  const stopListening = onResume(resume)
  onScopeDispose(() => {
    generation++
    stream?.close()
    stopListening()
    clearPending()
  })

  function fail(error: unknown): void {
    state.value = applyEvent(state.value, { type: 'notice', level: 'error', text: describeError(error) })
  }

  async function attempt(action: () => Promise<void>, key?: string): Promise<boolean> {
    if (key !== undefined && inFlight.has(key)) return false
    const startedIn = generation
    if (key !== undefined) inFlight.add(key)
    try {
      await action()
      return true
    } catch (error) {
      if (generation === startedIn) fail(error)
      return false
    } finally {
      if (key !== undefined && generation === startedIn) inFlight.delete(key)
    }
  }

  function setDraft(text: string): void {
    state.value = { ...state.value, draft: text }
  }

  /** Put text the room could not take back in the input, ahead of anything typed since. */
  function handBack(text: string): void {
    const typedSince = state.value.draft
    setDraft(typedSince.trim() ? `${text}\n\n${typedSince}` : text)
  }

  /**
   * Send the input to the writer, or queue it while the writer works. The prompt shows in the log at
   * once and stays there until the room shows it; it is retried for as long as the network or the
   * server is down, and handed back to the input only when the server refuses it.
   */
  async function send(): Promise<void> {
    const text = state.value.draft.trim()
    if (!text) return
    const name = story.value
    const sentIn = generation
    const id = newPromptId()
    const current = () => generation === sentIn
    state.value = addOutgoing({ ...state.value, draft: '' }, id, text)
    try {
      await deliver(() => sendPrompt(name, text, id), {
        wait,
        abandoned: () => !current(),
        onRetry: () => {
          if (current()) state.value = markOutgoing(state.value, id, 'retrying')
        },
        initialDelay: timing.retryDelay,
        maxDelay: timing.maxRetryDelay,
      })
    } catch (error) {
      if (error instanceof DeliveryAbandoned || !current()) return
      // A prompt the room already shows went through, whatever the answer said.
      if (!isOutgoing(state.value, id)) return
      state.value = dropOutgoing(state.value, id)
      fail(error)
      handBack(text)
      return
    }
    if (!current()) return
    state.value = markOutgoing(state.value, id, 'sent')
    later(timing.confirmWithin, () => {
      // The server took the prompt but the stream never showed it: the stream is stale.
      if (current() && isOutgoing(state.value, id)) stream?.reconnect()
    })
  }

  async function stop(): Promise<void> {
    await attempt(() => interrupt(story.value))
  }

  async function changeModel(modelName: string): Promise<void> {
    const name = modelName.trim()
    if (!name) return
    await attempt(() => setModel(story.value, name))
  }

  async function changeReviewModel(modelName: string | null): Promise<void> {
    const name = modelName?.trim() || null
    await attempt(() => setReviewModel(story.value, name))
  }

  async function undo(): Promise<void> {
    const startedIn = generation
    await attempt(async () => {
      const { undone } = await undoLastTurn(story.value)
      if (!undone && generation === startedIn) {
        state.value = applyEvent(state.value, { type: 'notice', level: 'info', text: 'Nothing to undo.' })
      }
    }, 'undo')
  }

  async function react(reaction: Reaction): Promise<void> {
    await attempt(() => sendReaction(story.value, reaction), 'react')
  }

  async function clear(): Promise<void> {
    await attempt(() => clearConversation(story.value), 'clear')
  }

  return {
    state: computed(() => state.value),
    connection: computed(() => connection.value),
    setDraft,
    send,
    stop,
    changeModel,
    changeReviewModel,
    undo,
    react,
    clear,
  }
}

export type Room = ReturnType<typeof useRoom>
