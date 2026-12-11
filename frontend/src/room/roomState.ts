/**
 * The room's state as plain data, and the pure functions that carry it forward.
 * Components read this state and call the API client; the protocol logic lives here.
 */
import type { StreamStatus } from '@/api/sse'
import type {
  Activity,
  AgendaItem,
  ArchivedConversation,
  ClockView,
  Entry,
  EventOf,
  NoticeLevel,
  RoomEvent,
  RoomEventType,
  RoomSnapshot,
} from '@/protocol/types'

/** A line in the log that the room says rather than the writer or the user. The server never sends it as an entry. */
export interface NoticeEntry {
  kind: 'notice'
  level: NoticeLevel
  text: string
}

export type LogEntry = Entry | NoticeEntry

/**
 * Where a prompt the user sent stands before the room shows it: `sending` until the server
 * answers, `retrying` while the network or the server is down, `sent` once the server took it.
 */
export type OutgoingStatus = 'sending' | 'retrying' | 'sent'

/** A prompt the user sent that the room has not shown yet. */
export interface OutgoingPrompt {
  id: string
  text: string
  status: OutgoingStatus
}

export interface RoomState {
  /** False until the first snapshot of the connection has arrived. */
  loaded: boolean
  story: string
  modelName: string
  modelFromStory: boolean
  reviewModelName: string | null
  entries: LogEntry[]
  hiddenEntries: number
  agenda: AgendaItem[]
  agendaError: string | null
  /** The clocks the user may see, and how many more exist that they may not. */
  clocks: ClockView[]
  hiddenClocks: number
  activity: Activity
  toolName: string | null
  queue: string[]
  archived: ArchivedConversation | null
  /** Prompts sent from here that the room has not shown yet, oldest first. */
  outbox: OutgoingPrompt[]
  /** The text in the input. The room writes to it when it hands a prompt back. */
  draft: string
  /** Counters that go up when the writer changed the files shown in the book. */
  scriptRevision: number
  loreRevision: number
}

export function initialRoomState(story = ''): RoomState {
  return {
    loaded: false,
    story,
    modelName: '',
    modelFromStory: false,
    reviewModelName: null,
    entries: [],
    hiddenEntries: 0,
    agenda: [],
    agendaError: null,
    clocks: [],
    hiddenClocks: 0,
    activity: 'idle',
    toolName: null,
    queue: [],
    archived: null,
    outbox: [],
    draft: '',
    scriptRevision: 0,
    loreRevision: 0,
  }
}

export const INTERRUPTED_NOTICE = 'Interrupted.'
export const FAILED_NOTICE = 'The writer stopped because of an error.'

function archiveNotice(archived: ArchivedConversation): NoticeEntry {
  return {
    kind: 'notice',
    level: 'error',
    text: `${archived.reason}\nMoved it to ${archived.archive_name} and started a new conversation.`,
  }
}

/** The room joins prompts the writer read together with a blank line. */
const PROMPT_JOINER = '\n\n'

/** Remove one occurrence of `prompt` from `text` on a prompt boundary, or return null if absent. */
function consumePart(prompt: string, text: string): string | null {
  if (!text) return null
  if (text === prompt) return ''
  const head = `${prompt}${PROMPT_JOINER}`
  if (text.startsWith(head)) return text.slice(head.length)
  const tail = `${PROMPT_JOINER}${prompt}`
  if (text.endsWith(tail)) return text.slice(0, text.length - tail.length)
  const middle = `${PROMPT_JOINER}${prompt}${PROMPT_JOINER}`
  const index = text.indexOf(middle)
  if (index !== -1) return `${text.slice(0, index)}${text.slice(index + PROMPT_JOINER.length + prompt.length)}`
  return null
}

/** The outbox without the prompts the room has now shown in `texts` (matched FIFO, one occurrence each). */
function settleOutbox(outbox: OutgoingPrompt[], texts: readonly string[]): OutgoingPrompt[] {
  if (outbox.length === 0 || texts.length === 0) return outbox
  const remaining = outbox.slice()
  let changed = false
  for (const text of texts) {
    let unmatched = text
    for (let index = 0; index < remaining.length && unmatched !== ''; ) {
      const next = consumePart(remaining[index]!.text, unmatched)
      if (next !== null) {
        remaining.splice(index, 1)
        unmatched = next
        changed = true
      } else {
        index++
      }
    }
  }
  return changed ? remaining : outbox
}

function lastUserMessage(entries: readonly Entry[]): string | null {
  for (let index = entries.length - 1; index >= 0; index--) {
    const entry = entries[index]!
    if (entry.kind === 'message' && entry.role === 'user') return entry.text
  }
  return null
}

/**
 * The outbox after a snapshot. The snapshot holds every prompt the server took before it, and the
 * events after it bring the rest, so a `sent` prompt is done; one still on its way stays unless
 * the snapshot already shows it.
 */
function outboxAfterSnapshot(outbox: OutgoingPrompt[], snapshot: RoomSnapshot): OutgoingPrompt[] {
  const unanswered = outbox.filter((prompt) => prompt.status !== 'sent')
  const last = lastUserMessage(snapshot.entries)
  return settleOutbox(unanswered, [...(snapshot.queue ?? []), ...(last === null ? [] : [last])])
}

/** Put a prompt the user just sent in the outbox. */
export function addOutgoing(state: RoomState, id: string, text: string): RoomState {
  return { ...state, outbox: [...state.outbox, { id, text, status: 'sending' }] }
}

/** Change where an outgoing prompt stands; nothing happens when the room has shown it already. */
export function markOutgoing(state: RoomState, id: string, status: OutgoingStatus): RoomState {
  const index = state.outbox.findIndex((prompt) => prompt.id === id)
  if (index === -1 || state.outbox[index]!.status === status) return state
  const outbox = state.outbox.slice()
  outbox[index] = { ...outbox[index]!, status }
  return { ...state, outbox }
}

/** Take a prompt out of the outbox, e.g. because the server refused it. */
export function dropOutgoing(state: RoomState, id: string): RoomState {
  const outbox = state.outbox.filter((prompt) => prompt.id !== id)
  return outbox.length === state.outbox.length ? state : { ...state, outbox }
}

export function isOutgoing(state: Pick<RoomState, 'outbox'>, id: string): boolean {
  return state.outbox.some((prompt) => prompt.id === id)
}

/** The line under an outgoing prompt in the log. */
export function outgoingLabel(status: OutgoingStatus): string {
  switch (status) {
    case 'sending':
      return 'Sending…'
    case 'retrying':
      return 'Not sent yet. Trying again…'
    case 'sent':
      return 'Sent'
  }
}

/** Replace the room with `snapshot`. The input carries over; the files are read again. */
export function applySnapshot(state: RoomState, snapshot: RoomSnapshot): RoomState {
  const archived = snapshot.archived_conversation ?? null
  return {
    ...state,
    outbox: outboxAfterSnapshot(state.outbox, snapshot),
    loaded: true,
    story: snapshot.story,
    modelName: snapshot.model_name,
    modelFromStory: snapshot.model_from_story,
    reviewModelName: snapshot.review_model_name ?? null,
    entries: archived ? [archiveNotice(archived), ...snapshot.entries] : [...snapshot.entries],
    hiddenEntries: snapshot.hidden_entries,
    agenda: [...snapshot.agenda],
    agendaError: snapshot.agenda_error ?? null,
    clocks: snapshot.clocks.map((clock) => ({ ...clock })),
    hiddenClocks: snapshot.hidden_clocks,
    activity: snapshot.activity ?? 'idle',
    toolName: snapshot.tool_name ?? null,
    queue: [...(snapshot.queue ?? [])],
    archived,
    scriptRevision: state.scriptRevision + 1,
    loreRevision: state.loreRevision + 1,
  }
}

function withEntries(state: RoomState, entries: LogEntry[]): RoomState {
  return { ...state, entries }
}

function updateEntry(
  state: RoomState,
  matches: (entry: LogEntry) => boolean,
  update: (entry: LogEntry) => LogEntry
): RoomState {
  const index = state.entries.findIndex(matches)
  if (index === -1) return state
  const entries = state.entries.slice()
  entries[index] = update(entries[index]!)
  return withEntries(state, entries)
}

/** The call a result belongs to: the latest one still working under that id, else the latest under it. */
function pendingToolCall(entries: readonly LogEntry[], toolCallId: string): LogEntry | undefined {
  let latest: LogEntry | undefined
  for (let index = entries.length - 1; index >= 0; index--) {
    const entry = entries[index]!
    if (entry.kind !== 'tool_call' || entry.tool_call_id !== toolCallId) continue
    if (entry.outcome === 'working') return entry
    latest ??= entry
  }
  return latest
}

function isReply(entry: LogEntry, replyId: string): boolean {
  return entry.kind === 'message' && entry.reply_id === replyId
}

function addNotice(state: RoomState, level: NoticeLevel, text: string): RoomState {
  return withEntries(state, [...state.entries, { kind: 'notice', level, text }])
}

type Reducers = { [T in RoomEventType]: (state: RoomState, event: EventOf<T>) => RoomState }

/** What each kind of event does to the room. `parity.test.ts` fails when the protocol gains one without an entry here. */
export const EVENT_REDUCERS: Reducers = {
  user_message_added: (state, event) => ({
    ...state,
    entries: [...state.entries, { kind: 'message', role: 'user', text: event.text, reply_id: null }],
    outbox: settleOutbox(state.outbox, [event.text]),
  }),

  reply_started: (state, event) =>
    withEntries(state, [
      ...state.entries,
      { kind: 'message', role: 'writer', text: '', reply_id: event.reply_id },
    ]),

  reply_delta: (state, event) => {
    if (!state.entries.some((entry) => isReply(entry, event.reply_id))) {
      return withEntries(state, [
        ...state.entries,
        { kind: 'message', role: 'writer', text: event.text, reply_id: event.reply_id },
      ])
    }
    return updateEntry(
      state,
      (entry) => isReply(entry, event.reply_id),
      (entry) => (entry.kind === 'message' ? { ...entry, text: entry.text + event.text } : entry)
    )
  },

  reply_finished: (state, event) =>
    updateEntry(
      state,
      (entry) => isReply(entry, event.reply_id),
      (entry) => (entry.kind === 'message' ? { ...entry, reply_id: null } : entry)
    ),

  tool_call_started: (state, event) =>
    withEntries(state, [
      ...state.entries,
      {
        kind: 'tool_call',
        tool_call_id: event.tool_call_id,
        tool_name: event.tool_name,
        arguments: event.arguments,
        result: null,
        outcome: 'working',
        sealed: event.sealed ?? false,
      },
    ]),

  tool_call_finished: (state, event) => {
    const call = pendingToolCall(state.entries, event.tool_call_id)
    return updateEntry(
      state,
      (entry) => entry === call,
      (entry) =>
        entry.kind === 'tool_call'
          ? { ...entry, result: event.result, outcome: event.outcome, sealed: Boolean(entry.sealed || event.sealed) }
          : entry
    )
  },

  activity_changed: (state, event) => ({
    ...state,
    activity: event.activity,
    toolName: event.activity === 'using_tool' ? (event.tool_name ?? null) : null,
  }),

  queue_changed: (state, event) => ({
    ...state,
    queue: [...event.prompts],
    outbox: settleOutbox(state.outbox, event.prompts),
  }),

  agenda_changed: (state, event) => ({ ...state, agenda: [...event.items], agendaError: null }),

  clocks_changed: (state, event) => ({
    ...state,
    clocks: event.clocks.map((clock) => ({ ...clock })),
    hiddenClocks: event.hidden,
  }),

  story_files_changed: (state, event) => ({
    ...state,
    scriptRevision: state.scriptRevision + (event.script ? 1 : 0),
    loreRevision: state.loreRevision + (event.lore ? 1 : 0),
  }),

  turn_finished: (state, event) => {
    // A turn that ends leaves no reply streaming, whatever the last event said.
    const entries = state.entries.map((entry) =>
      entry.kind === 'message' && entry.reply_id !== null ? { ...entry, reply_id: null } : entry
    )
    const next = entries.some((entry, index) => entry !== state.entries[index])
      ? withEntries(state, entries)
      : state
    if (event.outcome === 'interrupted') return addNotice(next, 'info', INTERRUPTED_NOTICE)
    if (event.outcome === 'failed') return addNotice(next, 'error', event.error || FAILED_NOTICE)
    return next
  },

  conversation_replaced: (state, event) => ({
    ...state,
    entries: [...event.entries],
    hiddenEntries: event.hidden_entries,
  }),

  draft_restored: (state, event) => ({
    ...state,
    outbox: settleOutbox(state.outbox, [event.text]),
    draft: state.draft.trim() ? `${event.text}\n\n${state.draft}` : event.text,
  }),

  model_changed: (state, event) => ({ ...state, modelName: event.model_name, modelFromStory: true }),

  review_model_changed: (state, event) => ({ ...state, reviewModelName: event.model_name }),

  notice: (state, event) => addNotice(state, event.level, event.text),
}

export function applyEvent(state: RoomState, event: RoomEvent): RoomState {
  const reduce = EVENT_REDUCERS[event.type] as (state: RoomState, event: RoomEvent) => RoomState
  return reduce(state, event)
}

/** The activity line under the log: empty when it is the user's move. */
export function activityLabel(state: Pick<RoomState, 'activity' | 'toolName'>): string {
  switch (state.activity) {
    case 'thinking':
      return 'Thinking…'
    case 'writing':
      return 'Writing…'
    case 'using_tool':
      return state.toolName ? `Using ${state.toolName}…` : 'Using a tool…'
    default:
      return ''
  }
}

export function isWorking(state: Pick<RoomState, 'activity'>): boolean {
  return state.activity !== 'idle'
}

/** Whether the user can react to the writer's latest turn: the room is idle and the log ends with its reply. */
export function canReact(state: Pick<RoomState, 'activity' | 'entries'>): boolean {
  const last = state.entries.at(-1)
  return !isWorking(state) && last?.kind === 'message' && last.role === 'writer' && last.text.trim() !== ''
}

/** What the header says about the connection: nothing while it is open. */
export function connectionLabel(status: StreamStatus): string {
  switch (status) {
    case 'connecting':
      return 'Connecting…'
    case 'reconnecting':
      return 'Reconnecting…'
    default:
      return ''
  }
}

/** Why the agenda wants attention while it is hidden, or null. */
export function agendaFlag(state: Pick<RoomState, 'agenda' | 'agendaError'>): string | null {
  if (state.agendaError !== null) return 'has an error'
  return state.agenda.some((item) => item.status === 'waiting') ? 'something waits on you' : null
}

/** Why the clocks want attention while they are hidden, or null. */
export function clocksFlag(state: Pick<RoomState, 'clocks'>): string | null {
  const full = state.clocks.some((clock) => clock.segments > 0 && clock.filled >= clock.segments)
  return full ? 'a clock is full' : null
}
