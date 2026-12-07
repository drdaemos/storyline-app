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
})
