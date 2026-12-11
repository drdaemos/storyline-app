import type { AgendaItem, Entry, RoomEvent, RoomSnapshot } from '@/protocol/types'
import {
  FAILED_NOTICE,
  INTERRUPTED_NOTICE,
  activityLabel,
  addOutgoing,
  agendaFlag,
  applyEvent,
  applySnapshot,
  canReact,
  clocksFlag,
  connectionLabel,
  dropOutgoing,
  initialRoomState,
  isOutgoing,
  isWorking,
  markOutgoing,
  outgoingLabel,
} from './roomState'
import type { LogEntry, RoomState } from './roomState'

function snapshot(overrides: Partial<RoomSnapshot> = {}): RoomSnapshot {
  return {
    story: 'tale',
    preset: 'default',
    model_name: 'muse-1',
    model_from_story: false,
    review_model_name: null,
    entries: [],
    hidden_entries: 0,
    agenda: [],
    agenda_error: null,
    clocks: [],
    hidden_clocks: 0,
    activity: 'idle',
    tool_name: null,
    queue: [],
    archived_conversation: null,
    ...overrides,
  }
}

const userEntry: Entry = { kind: 'message', role: 'user', text: 'Hello', reply_id: null }
const toolEntry: Entry = {
  kind: 'tool_call',
  tool_call_id: 't1',
  tool_name: 'read_lore',
  arguments: '{}',
  result: null,
  outcome: 'working',
}

function loaded(overrides: Partial<RoomState> = {}): RoomState {
  return { ...applySnapshot(initialRoomState('tale'), snapshot()), ...overrides }
}

describe('applySnapshot', () => {
  it('replaces everything the room shows', () => {
    const agenda: AgendaItem[] = [{ id: 'a', title: 'The ferry', status: 'working', outcome: '' }]
    const state = applySnapshot(
      loaded({ entries: [userEntry], queue: ['old'], agenda: [] }),
      snapshot({
        model_name: 'muse-2',
        model_from_story: true,
        entries: [{ kind: 'message', role: 'writer', text: 'Hi', reply_id: 'r1' }],
        hidden_entries: 3,
        agenda,
        agenda_error: 'bad agenda',
        activity: 'using_tool',
        tool_name: 'write_script',
        queue: ['next'],
      })
    )
    expect(state).toMatchObject({
      loaded: true,
      story: 'tale',
      modelName: 'muse-2',
      modelFromStory: true,
      hiddenEntries: 3,
      agenda,
      agendaError: 'bad agenda',
      activity: 'using_tool',
      toolName: 'write_script',
      queue: ['next'],
    })
    expect(state.entries).toEqual([{ kind: 'message', role: 'writer', text: 'Hi', reply_id: 'r1' }])
  })

  it('marks the room loaded and asks for the files to be read again', () => {
    const before = initialRoomState('tale')
    const after = applySnapshot(before, snapshot())
    expect(before.loaded).toBe(false)
    expect(after.loaded).toBe(true)
    expect(after.scriptRevision).toBeGreaterThan(before.scriptRevision)
    expect(after.loreRevision).toBeGreaterThan(before.loreRevision)
  })

  it('keeps what the user has typed', () => {
    expect(applySnapshot(loaded({ draft: 'typing' }), snapshot()).draft).toBe('typing')
  })

  it('shows a conversation that could not be read as an error notice first', () => {
    const state = applySnapshot(
      initialRoomState('tale'),
      snapshot({
        entries: [userEntry],
        archived_conversation: { reason: 'The file was damaged.', archive_name: 'old-1.json' },
      })
    )
    expect(state.entries[0]).toMatchObject({ kind: 'notice', level: 'error' })
    expect(state.entries[0]).toMatchObject({ text: expect.stringContaining('old-1.json') })
    expect(state.entries[1]).toEqual(userEntry)
  })

  it('does not share arrays with the snapshot', () => {
    const source = snapshot({ entries: [userEntry], queue: ['a'] })
    const state = applySnapshot(initialRoomState('tale'), source)
    expect(state.entries).not.toBe(source.entries)
    expect(state.queue).not.toBe(source.queue)
  })
})

describe('event reducers', () => {
  const reduce = (state: RoomState, event: RoomEvent) => applyEvent(state, event)

  it('user_message_added appends a user message', () => {
    const state = reduce(loaded(), { type: 'user_message_added', text: 'Make it older' })
    expect(state.entries).toEqual([
      { kind: 'message', role: 'user', text: 'Make it older', reply_id: null },
    ])
  })

  it('reply_started appends a streaming writer reply', () => {
    const state = reduce(loaded(), { type: 'reply_started', reply_id: 'r1' })
    expect(state.entries).toEqual([{ kind: 'message', role: 'writer', text: '', reply_id: 'r1' }])
  })

  it('reply_delta extends the reply with that id and no other', () => {
    let state = loaded()
    state = reduce(state, { type: 'reply_started', reply_id: 'r1' })
    state = reduce(state, { type: 'user_message_added', text: 'between' })
    state = reduce(state, { type: 'reply_started', reply_id: 'r2' })
    state = reduce(state, { type: 'reply_delta', reply_id: 'r1', text: 'Hel' })
    state = reduce(state, { type: 'reply_delta', reply_id: 'r1', text: 'lo' })
    expect(state.entries.map((entry) => (entry.kind === 'message' ? entry.text : ''))).toEqual([
      'Hello',
      'between',
      '',
    ])
  })

  it('reply_delta starts a reply it has not heard of', () => {
    const state = reduce(loaded(), { type: 'reply_delta', reply_id: 'late', text: 'Hi' })
    expect(state.entries).toEqual([{ kind: 'message', role: 'writer', text: 'Hi', reply_id: 'late' }])
  })

  it('reply_finished ends the streaming mark and keeps the text', () => {
    let state = reduce(loaded(), { type: 'reply_started', reply_id: 'r1' })
    state = reduce(state, { type: 'reply_delta', reply_id: 'r1', text: 'Done' })
    state = reduce(state, { type: 'reply_finished', reply_id: 'r1' })
    expect(state.entries).toEqual([{ kind: 'message', role: 'writer', text: 'Done', reply_id: null }])
  })

  it('does not change the entries when a delta or finish names an unknown reply', () => {
    const before = loaded({ entries: [userEntry] })
    expect(reduce(before, { type: 'reply_finished', reply_id: 'nope' })).toBe(before)
  })

  it('tool_call_started appends a working tool call', () => {
    const state = reduce(loaded(), {
      type: 'tool_call_started',
      tool_call_id: 't1',
      tool_name: 'read_lore',
      arguments: '{"filename":"ines.md"}',
    })
    expect(state.entries).toEqual([
      {
        kind: 'tool_call',
        tool_call_id: 't1',
        tool_name: 'read_lore',
        arguments: '{"filename":"ines.md"}',
        result: null,
        outcome: 'working',
        sealed: false,
      },
    ])
  })

  it('keeps a call sealed from its start, and a finished event for it cannot unseal it', () => {
    let state = reduce(loaded(), {
      type: 'tool_call_started',
      tool_call_id: 's1',
      tool_name: 'read_lore',
      arguments: '{}',
      sealed: true,
    })
    expect(state.entries[0]).toMatchObject({ sealed: true })
    state = reduce(state, { type: 'tool_call_finished', tool_call_id: 's1', result: 'ok', outcome: 'success' })
    expect(state.entries[0]).toMatchObject({ sealed: true, result: 'ok' })
  })

  it('seals a call whose finished event says so', () => {
    const state = reduce(loaded({ entries: [toolEntry] }), {
      type: 'tool_call_finished',
      tool_call_id: 't1',
      result: 'ok',
      outcome: 'success',
      sealed: true,
    })
    expect(state.entries[0]).toMatchObject({ sealed: true })
  })

  it('tool_call_finished fills in the result and outcome of that call only', () => {
    const other: Entry = { ...toolEntry, tool_call_id: 't2' } as Entry
    const state = reduce(loaded({ entries: [toolEntry, other] }), {
      type: 'tool_call_finished',
      tool_call_id: 't1',
      result: 'ok',
      outcome: 'success',
    })
    expect(state.entries[0]).toMatchObject({ result: 'ok', outcome: 'success' })
    expect(state.entries[1]).toMatchObject({ result: null, outcome: 'working' })
  })

  it('tool_call_finished settles the call still working when an earlier turn used the same id', () => {
    const earlier: Entry = { ...toolEntry, result: 'old', outcome: 'success' } as Entry
    const state = reduce(loaded({ entries: [earlier, toolEntry] }), {
      type: 'tool_call_finished',
      tool_call_id: 't1',
      result: 'new',
      outcome: 'success',
    })
    expect(state.entries[0]).toMatchObject({ result: 'old', outcome: 'success' })
    expect(state.entries[1]).toMatchObject({ result: 'new', outcome: 'success' })
  })

  it('activity_changed sets the activity, and the tool only while a tool is used', () => {
    let state = reduce(loaded(), { type: 'activity_changed', activity: 'using_tool', tool_name: 'write_script' })
    expect(state).toMatchObject({ activity: 'using_tool', toolName: 'write_script' })
    state = reduce(state, { type: 'activity_changed', activity: 'writing', tool_name: 'write_script' })
    expect(state).toMatchObject({ activity: 'writing', toolName: null })
    state = reduce(state, { type: 'activity_changed', activity: 'idle', tool_name: null })
    expect(state.activity).toBe('idle')
  })

  it('queue_changed replaces the queue', () => {
    const state = reduce(loaded({ queue: ['old'] }), { type: 'queue_changed', prompts: ['a', 'b'] })
    expect(state.queue).toEqual(['a', 'b'])
  })

  it('agenda_changed replaces the agenda and clears an agenda error', () => {
    const items: AgendaItem[] = [{ id: 'a', title: 'The arc', status: 'waiting', outcome: '' }]
    const state = reduce(loaded({ agendaError: 'broken' }), { type: 'agenda_changed', items })
    expect(state.agenda).toEqual(items)
    expect(state.agendaError).toBeNull()
  })

  it('clocks_changed replaces the clocks and the hidden count', () => {
    const clocks = [{ id: 'c', name: 'The tide', segments: 6, filled: 2 }]
    const state = reduce(loaded({ hiddenClocks: 3 }), { type: 'clocks_changed', clocks, hidden: 1 })
    expect(state.clocks).toEqual(clocks)
    expect(state.hiddenClocks).toBe(1)
  })

  it('applySnapshot takes the clocks and the hidden count', () => {
    const clocks = [{ id: 'c', name: 'The tide', segments: 6, filled: 6 }]
    const state = applySnapshot(loaded(), snapshot({ clocks, hidden_clocks: 2 }))
    expect(state.clocks).toEqual(clocks)
    expect(state.hiddenClocks).toBe(2)
  })

  it('story_files_changed goes up for the files that changed only', () => {
    const before = loaded()
    const script = reduce(before, { type: 'story_files_changed', script: true, lore: false })
    expect(script.scriptRevision).toBe(before.scriptRevision + 1)
    expect(script.loreRevision).toBe(before.loreRevision)
    const lore = reduce(before, { type: 'story_files_changed', script: false, lore: true })
    expect(lore.scriptRevision).toBe(before.scriptRevision)
    expect(lore.loreRevision).toBe(before.loreRevision + 1)
    const both = reduce(before, { type: 'story_files_changed', script: true, lore: true })
    expect(both.scriptRevision).toBe(before.scriptRevision + 1)
    expect(both.loreRevision).toBe(before.loreRevision + 1)
  })

  describe('turn_finished', () => {
    it('adds nothing after a completed turn', () => {
      const before = loaded({ entries: [userEntry] })
      expect(reduce(before, { type: 'turn_finished', outcome: 'completed', error: null })).toBe(before)
    })

    it('says so when the turn was interrupted', () => {
      const state = reduce(loaded(), { type: 'turn_finished', outcome: 'interrupted', error: null })
      expect(state.entries).toEqual([{ kind: 'notice', level: 'info', text: INTERRUPTED_NOTICE }])
    })

    it('shows the error when the turn failed, or says that it did', () => {
      const withError = reduce(loaded(), { type: 'turn_finished', outcome: 'failed', error: 'Rate limited.' })
      expect(withError.entries).toEqual([{ kind: 'notice', level: 'error', text: 'Rate limited.' }])
      const without = reduce(loaded(), { type: 'turn_finished', outcome: 'failed', error: null })
      expect(without.entries).toEqual([{ kind: 'notice', level: 'error', text: FAILED_NOTICE }])
    })

    it('leaves no reply streaming', () => {
      const streaming = reduce(loaded(), { type: 'reply_started', reply_id: 'r1' })
      const state = reduce(streaming, { type: 'turn_finished', outcome: 'completed', error: null })
      expect(state.entries[0]).toMatchObject({ reply_id: null })
    })
  })

  it('conversation_replaced swaps the whole log', () => {
    const state = reduce(loaded({ entries: [userEntry, toolEntry], hiddenEntries: 9 }), {
      type: 'conversation_replaced',
      entries: [toolEntry],
      hidden_entries: 2,
    })
    expect(state.entries).toEqual([toolEntry])
    expect(state.hiddenEntries).toBe(2)
  })

  it('draft_restored fills an empty input', () => {
    expect(reduce(loaded(), { type: 'draft_restored', text: 'Undone prompt' }).draft).toBe('Undone prompt')
  })

  it('draft_restored goes ahead of what is already typed, with a blank line between', () => {
    const state = reduce(loaded({ draft: 'Already typing' }), { type: 'draft_restored', text: 'Undone prompt' })
    expect(state.draft).toBe('Undone prompt\n\nAlready typing')
  })

  it('draft_restored ignores typed text that is only whitespace', () => {
    expect(reduce(loaded({ draft: '  \n' }), { type: 'draft_restored', text: 'Back' }).draft).toBe('Back')
  })

  it('model_changed sets the model and marks it as the story\'s own', () => {
    const state = reduce(loaded(), { type: 'model_changed', model_name: 'muse-9' })
    expect(state).toMatchObject({ modelName: 'muse-9', modelFromStory: true })
  })

  it('review_model_changed sets and clears the separate reviewer model', () => {
    const set = reduce(loaded(), { type: 'review_model_changed', model_name: 'critic-1' })
    expect(set.reviewModelName).toBe('critic-1')
    const reset = reduce(set, { type: 'review_model_changed', model_name: null })
    expect(reset.reviewModelName).toBeNull()
  })

  it('notice adds a notice to the log', () => {
    const state = reduce(loaded(), { type: 'notice', level: 'error', text: 'Nope.' })
    expect(state.entries).toEqual([{ kind: 'notice', level: 'error', text: 'Nope.' }])
  })

  it('never changes the state it was given', () => {
    const before = loaded({ entries: [userEntry], queue: ['a'] })
    const frozen = JSON.stringify(before)
    reduce(before, { type: 'reply_started', reply_id: 'r' })
    reduce(before, { type: 'queue_changed', prompts: [] })
    reduce(before, { type: 'conversation_replaced', entries: [], hidden_entries: 0 })
    expect(JSON.stringify(before)).toBe(frozen)
  })
})

describe('activityLabel and isWorking', () => {
  it('is empty and not working when idle', () => {
    expect(activityLabel({ activity: 'idle', toolName: null })).toBe('')
    expect(isWorking({ activity: 'idle' })).toBe(false)
  })

  it('names what the writer does', () => {
    expect(activityLabel({ activity: 'thinking', toolName: null })).toBe('Thinking…')
    expect(activityLabel({ activity: 'writing', toolName: null })).toBe('Writing…')
    expect(activityLabel({ activity: 'using_tool', toolName: 'read_lore' })).toBe('Using read_lore…')
    expect(isWorking({ activity: 'thinking' })).toBe(true)
  })
})

describe('canReact', () => {
  const writer: LogEntry = { kind: 'message', role: 'writer', text: 'The door gives.', reply_id: 'r1' }
  const user: LogEntry = { kind: 'message', role: 'user', text: 'Open it.', reply_id: null }

  it('offers a reaction once the writer has finished a reply that ends the log', () => {
    expect(canReact({ activity: 'idle', entries: [user, writer] })).toBe(true)
  })

  it('offers none while the writer works, after another entry, or for an empty reply', () => {
    expect(canReact({ activity: 'writing', entries: [user, writer] })).toBe(false)
    expect(canReact({ activity: 'idle', entries: [writer, user] })).toBe(false)
    expect(canReact({ activity: 'idle', entries: [{ kind: 'notice', level: 'info', text: 'Noted.' }] })).toBe(false)
    expect(canReact({ activity: 'idle', entries: [{ ...writer, text: ' ' }] })).toBe(false)
    expect(canReact({ activity: 'idle', entries: [] })).toBe(false)
  })
})

describe('the outbox', () => {
  const user = (text: string): Entry => ({ kind: 'message', role: 'user', text, reply_id: null })

  it('holds a sent prompt until the room shows it as a message', () => {
    let state = addOutgoing(loaded(), 'p1', 'Write the storm.')
    expect(state.outbox).toEqual([{ id: 'p1', text: 'Write the storm.', status: 'sending' }])
    state = markOutgoing(state, 'p1', 'sent')
    expect(state.outbox[0]?.status).toBe('sent')
    state = applyEvent(state, { type: 'user_message_added', text: 'Write the storm.' })
    expect(state.outbox).toEqual([])
    expect(state.entries.at(-1)).toMatchObject({ role: 'user', text: 'Write the storm.' })
  })

  it('lets the queue take a prompt sent while the writer works', () => {
    const state = applyEvent(addOutgoing(loaded(), 'p1', 'Also rain.'), {
      type: 'queue_changed',
      prompts: ['Also rain.'],
    })
    expect(state.outbox).toEqual([])
    expect(state.queue).toEqual(['Also rain.'])
  })

  it('lets a message that joins several prompts take each of them', () => {
    let state = addOutgoing(loaded(), 'p1', 'First.')
    state = addOutgoing(state, 'p2', 'Second.')
    state = addOutgoing(state, 'p3', 'Elsewhere.')
    state = applyEvent(state, { type: 'user_message_added', text: 'First.\n\nSecond.' })
    expect(state.outbox.map((prompt) => prompt.id)).toEqual(['p3'])
  })

  it('settles duplicate outgoing prompts one-to-one in FIFO order', () => {
    let state = addOutgoing(loaded(), 'p1', 'Yes.')
    state = addOutgoing(state, 'p2', 'Yes.')
    state = applyEvent(state, { type: 'user_message_added', text: 'Yes.' })
    expect(state.outbox.map((prompt) => prompt.id)).toEqual(['p2'])
  })

  it('keeps a prompt that only part of a message matches', () => {
    const state = applyEvent(addOutgoing(loaded(), 'p1', 'rain'), {
      type: 'user_message_added',
      text: 'More rain please.',
    })
    expect(isOutgoing(state, 'p1')).toBe(true)
  })

  it('lets a prompt handed back to the input leave the outbox', () => {
    const state = applyEvent(addOutgoing(loaded(), 'p1', 'Unread.'), { type: 'draft_restored', text: 'Unread.' })
    expect(state.outbox).toEqual([])
    expect(state.draft).toBe('Unread.')
  })

  it('drops sent prompts on a snapshot, which already holds them, and keeps those still on their way', () => {
    let state = addOutgoing(loaded(), 'p1', 'Taken.')
    state = markOutgoing(state, 'p1', 'sent')
    state = addOutgoing(state, 'p2', 'On its way.')
    state = addOutgoing(state, 'p3', 'Offline.')
    state = markOutgoing(state, 'p3', 'retrying')
    state = applySnapshot(state, snapshot({ entries: [user('Taken.')] }))
    expect(state.outbox.map((prompt) => [prompt.id, prompt.status])).toEqual([
      ['p2', 'sending'],
      ['p3', 'retrying'],
    ])
  })

  it('lets a snapshot settle a prompt on its way when it shows it last or in the queue', () => {
    let state = addOutgoing(loaded(), 'p1', 'Shown last.')
    state = addOutgoing(state, 'p2', 'Queued.')
    state = addOutgoing(state, 'p3', 'Older.')
    state = applySnapshot(state, snapshot({ entries: [user('Older.'), user('Shown last.')], queue: ['Queued.'] }))
    expect(state.outbox.map((prompt) => prompt.id)).toEqual(['p3'])
  })

  it('takes a refused prompt out, and ignores ids it does not hold', () => {
    const state = addOutgoing(loaded(), 'p1', 'Refused.')
    expect(dropOutgoing(state, 'p1').outbox).toEqual([])
    expect(dropOutgoing(state, 'nope')).toBe(state)
    expect(markOutgoing(state, 'nope', 'sent')).toBe(state)
  })

  it('starts empty for every story', () => {
    expect(initialRoomState('tale').outbox).toEqual([])
  })

  it('says where each outgoing prompt stands', () => {
    expect(outgoingLabel('sending')).toMatch(/sending/i)
    expect(outgoingLabel('retrying')).toMatch(/again/i)
    expect(outgoingLabel('sent')).toMatch(/sent/i)
  })
})

describe('labels', () => {
  it('says what the connection is doing only while it is not open', () => {
    expect(connectionLabel('open')).toBe('')
    expect(connectionLabel('failed')).toBe('')
    expect(connectionLabel('connecting')).toMatch(/connecting/i)
    expect(connectionLabel('reconnecting')).toMatch(/reconnecting/i)
  })

  it('flags the agenda when an item waits on the user or the agenda is broken', () => {
    const item = (status: AgendaItem['status']): AgendaItem => ({ id: status, title: 'x', status, outcome: '' })
    expect(agendaFlag({ agenda: [item('open'), item('working')], agendaError: null })).toBeNull()
    expect(agendaFlag({ agenda: [item('waiting')], agendaError: null })).toMatch(/waits on you/)
    expect(agendaFlag({ agenda: [], agendaError: 'bad' })).toMatch(/error/)
  })

  it('flags the clocks when one is full', () => {
    const clock = (filled: number) => ({ id: 'c', name: 'Storm', segments: 4, filled })
    expect(clocksFlag({ clocks: [clock(3)] })).toBeNull()
    expect(clocksFlag({ clocks: [clock(4)] })).toMatch(/full/)
  })
})
