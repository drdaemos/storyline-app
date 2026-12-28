import { flushPromises, mount } from '@vue/test-utils'
import * as client from '@/api/client'
import type { RoomStreamHandlers } from '@/api/sse'
import type { RoomEvent, RoomSnapshot } from '@/protocol/types'
import RoomView from './RoomView.vue'

vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  openStory: vi.fn(),
  sendPrompt: vi.fn(),
  interrupt: vi.fn(),
  listModels: vi.fn(),
  setModel: vi.fn(),
  setReviewModel: vi.fn(),
  readScript: vi.fn(),
  listLore: vi.fn(),
  readLore: vi.fn(),
}))

const SNAPSHOT: RoomSnapshot = {
  story: 'tale',
  preset: 'default',
  model_name: 'muse-1',
  model_from_story: false,
  review_model_name: null,
  entries: [
    { kind: 'message', role: 'user', text: 'Make Ines older.', reply_id: null },
    { kind: 'message', role: 'writer', text: 'I would **keep** the barometer.', reply_id: null },
    {
      kind: 'tool_call',
      tool_call_id: 't1',
      tool_name: 'read_lore',
      arguments: '{"filename":"ines.md"}',
      result: 'Fifty-eight.',
      outcome: 'success',
    },
  ],
  hidden_entries: 2,
  agenda: [{ id: 'a', title: 'The ferry scene', status: 'waiting', outcome: '' }],
  agenda_error: null,
  clocks: [],
  hidden_clocks: 0,
  activity: 'idle',
  tool_name: null,
  queue: [],
  archived_conversation: null,
}

let handlers: RoomStreamHandlers

function mountRoom() {
  vi.mocked(client.openStory).mockImplementation((_story, given) => {
    handlers = given
    return { close: () => undefined, reconnect: () => undefined, reconnectIfQuiet: () => undefined }
  })
  vi.mocked(client.readScript).mockResolvedValue({ text: 'The ferry had stopped.' })
  vi.mocked(client.listLore).mockResolvedValue({ files: [] })
  vi.mocked(client.readLore).mockRejectedValue(new client.ApiError(404, 'No such file.'))
  vi.mocked(client.listModels).mockResolvedValue({ provider: 'openrouter', models: [], error: null })
  vi.mocked(client.setModel).mockResolvedValue(undefined)
  vi.mocked(client.setReviewModel).mockResolvedValue(undefined)
  return mount(RoomView, {
    props: { name: 'tale' },
    global: { stubs: { RouterLink: { template: '<a><slot /></a>' }, Teleport: true } },
  })
}

async function emit(event: RoomEvent): Promise<void> {
  handlers.onEvent(event)
  await flushPromises()
}

describe('RoomView', () => {
  it('draws the room from the snapshot', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    expect(wrapper.text()).toContain('Make Ines older.')
    expect(wrapper.find('.note--writer strong').text()).toBe('keep')
    expect(wrapper.text()).toContain('2 earlier entries not shown')
    expect(wrapper.text()).toContain('The ferry scene')
    expect(wrapper.text()).toContain('muse-1')
    expect(wrapper.text()).toContain('The ferry had stopped.')
  })

  it('expands a tool call to its request and result', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    const stamp = wrapper.get('.stamp__button')
    expect(stamp.text()).toContain('read_lore')
    expect(stamp.text()).toContain('success')
    expect(stamp.attributes('aria-expanded')).toBe('false')
    await stamp.trigger('click')
    expect(stamp.attributes('aria-expanded')).toBe('true')
    expect(wrapper.get('.stamp__details').text()).toContain('Fifty-eight.')
  })

  it('streams a reply, names what the writer is doing, and offers Stop', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    await emit({ type: 'activity_changed', activity: 'thinking', tool_name: null })
    expect(wrapper.get('[role="status"][aria-live="polite"]').text()).toBe('Thinking…')
    await emit({ type: 'reply_started', reply_id: 'r1' })
    await emit({ type: 'reply_delta', reply_id: 'r1', text: 'Which scene' })
    await emit({ type: 'reply_delta', reply_id: 'r1', text: ' next?' })
    expect(wrapper.findAll('.note--writer').at(-1)?.text()).toBe('Which scene next?')
    expect(wrapper.findAll('button').map((button) => button.text())).toContain('Stop')
    await emit({ type: 'activity_changed', activity: 'idle', tool_name: null })
    expect(wrapper.get('[role="status"][aria-live="polite"]').text()).toBe('')
    expect(wrapper.findAll('button').map((button) => button.text())).not.toContain('Stop')
  })

  it('puts a restored draft in the input', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    await emit({ type: 'draft_restored', text: 'Take it back' })
    expect(wrapper.get('textarea').element.value).toBe('Take it back')
  })

  it('sends the typed prompt to this story and empties the input', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    vi.mocked(client.sendPrompt).mockResolvedValue(undefined)
    await wrapper.get('textarea').setValue('  Keep the dog.  ')
    await wrapper.get('textarea').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(client.sendPrompt).toHaveBeenCalledWith('tale', 'Keep the dog.', expect.any(String))
    expect(wrapper.get('textarea').element.value).toBe('')
  })

  it('gives the prompt back and says why when the server refuses it', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    vi.mocked(client.sendPrompt).mockRejectedValue(new client.ApiError(400, 'The prompt is empty.'))
    await wrapper.get('textarea').setValue('Keep the dog.')
    await wrapper.get('textarea').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.get('textarea').element.value).toBe('Keep the dog.')
    expect(wrapper.get('[role="alert"]').text()).toBe('The prompt is empty.')
    expect(wrapper.find('[data-outgoing]').exists()).toBe(false)
  })

  it('shows a sent prompt in the log at once, until the room shows it', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    let answer: () => void = () => undefined
    vi.mocked(client.sendPrompt).mockImplementation(() => new Promise<void>((resolve) => (answer = resolve)))
    await wrapper.get('textarea').setValue('Keep the dog.')
    await wrapper.get('textarea').trigger('keydown', { key: 'Enter' })
    const pending = wrapper.get('[data-outgoing]')
    expect(pending.text()).toContain('Keep the dog.')
    expect(pending.text()).toContain('Sending…')
    answer()
    await flushPromises()
    expect(wrapper.get('[data-outgoing]').text()).toContain('Sent')
    await emit({ type: 'user_message_added', text: 'Keep the dog.' })
    expect(wrapper.find('[data-outgoing]').exists()).toBe(false)
    expect(wrapper.findAll('.note--user').at(-1)?.text()).toBe('Keep the dog.')
  })

  it('says a prompt that could not be sent yet is being tried again, and keeps the input empty', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    vi.mocked(client.sendPrompt).mockRejectedValue(new client.ApiError(0, 'Could not reach the server.'))
    await wrapper.get('textarea').setValue('Keep the dog.')
    await wrapper.get('textarea').trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(wrapper.get('[data-outgoing]').text()).toContain('Trying again')
    expect(wrapper.get('textarea').element.value).toBe('')
    wrapper.unmount()
  })

  it('says when the connection is being restored', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    handlers.onStatus('open')
    await flushPromises()
    expect(wrapper.get('.header__connection').text()).toBe('')
    handlers.onStatus('reconnecting')
    await flushPromises()
    expect(wrapper.get('.header__connection').text()).toBe('Reconnecting…')
  })

  it('shows and hides the agenda and the clocks from the header, and remembers it', async () => {
    localStorage.clear()
    const wrapper = mountRoom()
    handlers.onSnapshot({ ...SNAPSHOT, clocks: [{ id: 'c', name: 'The storm', segments: 4, filled: 4 }] })
    await flushPromises()
    const agenda = wrapper.get('[data-panel="agenda"]')
    const clocks = wrapper.get('[data-panel="clocks"]')
    expect(agenda.attributes('aria-pressed')).toBe('true')
    expect(wrapper.text()).toContain('The storm')
    await clocks.trigger('click')
    expect(clocks.attributes('aria-pressed')).toBe('false')
    expect(wrapper.text()).not.toContain('The storm')
    expect(clocks.text()).toContain('a clock is full')
    await agenda.trigger('click')
    expect(wrapper.find('.agenda').exists()).toBe(false)
    expect(agenda.text()).toContain('something waits on you')
    wrapper.unmount()

    const again = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    expect(again.get('[data-panel="agenda"]').attributes('aria-pressed')).toBe('false')
    expect(again.find('.agenda').exists()).toBe(false)
    localStorage.clear()
  })

  it('offers no switch for a panel with nothing in it', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot({ ...SNAPSHOT, agenda: [] })
    await flushPromises()
    expect(wrapper.find('[data-panel="agenda"]').exists()).toBe(false)
    expect(wrapper.find('[data-panel="clocks"]').exists()).toBe(false)
  })

  it('replaces the log when the conversation is replaced', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    await emit({ type: 'conversation_replaced', entries: [], hidden_entries: 0 })
    expect(wrapper.text()).not.toContain('Make Ines older.')
  })

  it('shows the bookmarks as a tablist with Script open first', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    const tabs = wrapper.findAll('[role="tab"]')
    expect(tabs.map((tab) => tab.text())).toEqual(['Script', 'Lore', 'Plan', 'Style', 'Agreement'])
    expect(tabs[0]?.attributes('aria-selected')).toBe('true')
    await tabs[2]!.trigger('click')
    await flushPromises()
    expect(tabs[2]?.attributes('aria-selected')).toBe('true')
    expect(wrapper.get('#panel-plan').text()).toContain('No plan has been written yet.')
  })

  it('moves between bookmarks with the arrow keys', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    const tabs = wrapper.findAll('[role="tab"]')
    await tabs[0]!.trigger('keydown', { key: 'ArrowRight' })
    expect(tabs[1]?.attributes('aria-selected')).toBe('true')
    await tabs[1]!.trigger('keydown', { key: 'End' })
    expect(tabs[4]?.attributes('aria-selected')).toBe('true')
    await tabs[4]!.trigger('keydown', { key: 'ArrowRight' })
    expect(tabs[0]?.attributes('aria-selected')).toBe('true')
  })

  it('marks the Book tab when the writer changes the files while the conversation is shown', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    const book = wrapper.get('[data-pane="book"]')
    expect(book.find('.room__tab-mark').exists()).toBe(false)
    await emit({ type: 'activity_changed', activity: 'using_tool', tool_name: 'write_script' })
    await emit({ type: 'story_files_changed', script: true, lore: false })
    expect(book.find('.room__tab-mark').exists()).toBe(true)
    expect(book.text()).toContain('updated')
    await book.trigger('click')
    expect(book.find('.room__tab-mark').exists()).toBe(false)
  })

  it('marks the Conversation tab when the writer finishes while the book is shown', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    await wrapper.get('[data-pane="book"]').trigger('click')
    const conversation = wrapper.get('[data-pane="conversation"]')
    await emit({ type: 'activity_changed', activity: 'thinking', tool_name: null })
    expect(conversation.find('.room__tab-mark').exists()).toBe(false)
    await emit({ type: 'activity_changed', activity: 'idle', tool_name: null })
    expect(conversation.find('.room__tab-mark').exists()).toBe(true)
    await conversation.trigger('click')
    expect(conversation.find('.room__tab-mark').exists()).toBe(false)
  })

  it('does not mark the Book tab for the snapshot a reconnect brings', async () => {
    const wrapper = mountRoom()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()
    expect(wrapper.get('[data-pane="book"]').find('.room__tab-mark').exists()).toBe(false)
  })

  it('opens the models modal from the three-dots menu and configures both writer and reviewer models', async () => {
    const wrapper = mountRoom()
    vi.mocked(client.listModels).mockResolvedValue({
      provider: 'openrouter',
      models: [
        {
          id: 'openrouter:anthropic/claude-sonnet-4.5',
          label: 'Anthropic: Claude Sonnet 4.5',
          provider: 'openrouter',
          context_length: 200_000,
        },
        {
          id: 'openrouter:google/gemini-2.5-pro',
          label: 'Google: Gemini 2.5 Pro',
          provider: 'openrouter',
          context_length: 1_048_576,
        },
      ],
      error: null,
    })
    handlers.onSnapshot(SNAPSHOT)
    await flushPromises()

    await wrapper.get('.header__more').trigger('click')
    await wrapper.get('[data-action="models"]').trigger('click')
    await flushPromises()
    expect(client.listModels).toHaveBeenCalledTimes(1)
    expect(wrapper.find('#models-modal').exists()).toBe(true)

    await wrapper.get('#model-search').setValue('gemini')
    const writerOptions = wrapper.findAll('[role="option"]')
    expect(writerOptions).toHaveLength(1)
    await writerOptions[0]!.trigger('click')
    await flushPromises()
    expect(client.setModel).toHaveBeenCalledWith('tale', 'openrouter:google/gemini-2.5-pro')

    // Switch to Reviewer tab and pick a separate reviewer model using the same UI.
    await wrapper.get('[data-model-role="reviewer"]').trigger('click')
    await wrapper.get('#model-search').setValue('claude')
    const reviewerOptions = wrapper.findAll('[role="option"]')
    expect(reviewerOptions).toHaveLength(1)
    await reviewerOptions[0]!.trigger('click')
    await flushPromises()
    expect(client.setReviewModel).toHaveBeenCalledWith('tale', 'openrouter:anthropic/claude-sonnet-4.5')

    // Simulate server event, then reset reviewer model back to main story default.
    await emit({ type: 'review_model_changed', model_name: 'openrouter:anthropic/claude-sonnet-4.5' })
    await wrapper.get('#model-search').setValue('')
    await wrapper.get('[data-option="default"]').trigger('click')
    await flushPromises()
    expect(client.setReviewModel).toHaveBeenLastCalledWith('tale', null)
  })
})
