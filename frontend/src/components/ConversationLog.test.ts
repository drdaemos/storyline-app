import { mount } from '@vue/test-utils'
import ConversationLog from './ConversationLog.vue'

function mountLog(reactable: boolean) {
  return mount(ConversationLog, {
    props: {
      entries: [{ kind: 'message', role: 'writer', text: 'The door gives.', reply_id: 'r1' }],
      hiddenEntries: 0,
      outbox: [],
      activity: '',
      reactable,
    },
  })
}

describe('ConversationLog', () => {
  it('lets the user say whether the latest turn landed or fell flat', async () => {
    const wrapper = mountLog(true)
    const buttons = wrapper.findAll('.log__reaction')
    await buttons[0]!.trigger('click')
    await buttons[1]!.trigger('click')
    expect(wrapper.emitted('react')).toEqual([['liked'], ['flat']])
  })

  it('shows no reactions when there is nothing to react to', () => {
    expect(mountLog(false).find('.log__reaction').exists()).toBe(false)
  })

  it('renders user notes without an empty writer prose block', () => {
    const wrapper = mount(ConversationLog, {
      props: {
        entries: [{ kind: 'message', role: 'user', text: 'Keep the storm.', reply_id: null }],
        hiddenEntries: 0,
        outbox: [],
        activity: '',
        reactable: false,
      },
    })
    const note = wrapper.get('.note--user')
    expect(note.text()).toContain('Keep the storm.')
    expect(note.find('.prose').exists()).toBe(false)
  })
})
