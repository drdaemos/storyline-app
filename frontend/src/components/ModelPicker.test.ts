import { mount } from '@vue/test-utils'
import type { ModelCatalogState } from '@/room/useModels'
import ModelPicker from './ModelPicker.vue'

const SAMPLE_CATALOG: ModelCatalogState = {
  status: 'ready',
  provider: 'openrouter',
  models: [
    {
      id: 'openrouter:anthropic/claude-haiku-4.5',
      label: 'Anthropic: Claude Haiku 4.5',
      provider: 'openrouter',
      context_length: 200_000,
    },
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
    {
      id: 'openrouter:meta/muse-spark-1.3',
      label: 'Meta: Muse Spark 1.3',
      provider: 'openrouter',
      context_length: 128_000,
    },
  ],
  error: null,
}

describe('ModelPicker', () => {
  it('puts the active model first and emits select when another option is clicked', async () => {
    const wrapper = mount(ModelPicker, {
      props: {
        modelName: 'openrouter:meta/muse-spark-1.3',
        catalog: SAMPLE_CATALOG,
      },
    })

    const options = wrapper.findAll('[role="option"]')
    expect(options).toHaveLength(4)
    expect(options[0]?.text()).toContain('Meta: Muse Spark 1.3')
    expect(options[0]?.text()).toContain('current')

    await options[2]!.trigger('click')
    expect(wrapper.emitted('select')).toEqual([['openrouter:anthropic/claude-sonnet-4.5']])
  })

  it('filters by multi-word query and supports ArrowDown/Enter selection', async () => {
    const wrapper = mount(ModelPicker, {
      props: {
        modelName: 'openrouter:meta/muse-spark-1.3',
        catalog: SAMPLE_CATALOG,
      },
    })

    const input = wrapper.get('#model-search')
    await input.setValue('claude')

    const matched = wrapper.findAll('[role="option"]')
    expect(matched.map((option) => option.text())).toEqual([
      expect.stringContaining('Claude Haiku 4.5'),
      expect.stringContaining('Claude Sonnet 4.5'),
    ])

    await input.trigger('keydown', { key: 'ArrowDown' })
    await wrapper.get('#model-picker-form').trigger('submit')

    expect(wrapper.emitted('select')).toEqual([['openrouter:anthropic/claude-sonnet-4.5']])
  })

  it('allows entering a custom provider:model when catalog fails to load and emits retry', async () => {
    const wrapper = mount(ModelPicker, {
      props: {
        modelName: 'openrouter:meta/muse-spark-1.3',
        catalog: {
          status: 'error',
          provider: 'openrouter',
          models: [],
          error: 'Could not reach openrouter to load models.',
        },
      },
    })

    expect(wrapper.get('[role="alert"]').text()).toContain('Could not reach openrouter')

    await wrapper.get('.picker__error button').trigger('click')
    expect(wrapper.emitted('retry')).toHaveLength(1)

    await wrapper.get('#model-search').setValue('anthropic:claude-sonnet-4-5')
    await wrapper.get('#model-picker-form').trigger('submit')

    expect(wrapper.emitted('select')).toEqual([['anthropic:claude-sonnet-4-5']])
  })

  it('supports a default option row that emits null to reset reviewer model to main story default', async () => {
    const wrapper = mount(ModelPicker, {
      props: {
        modelName: 'openrouter:anthropic/claude-sonnet-4.5',
        catalog: SAMPLE_CATALOG,
        label: 'Reviewer model',
        defaultOption: {
          label: 'Same as writer model (default)',
          detail: 'openrouter:meta/muse-spark-1.3',
        },
      },
    })

    const defaultButton = wrapper.get('[data-option="default"]')
    expect(defaultButton.text()).toContain('Same as writer model (default)')
    await defaultButton.trigger('click')

    expect(wrapper.emitted('select')).toEqual([[null]])
  })

  it('does not emit select when choosing the already active model', async () => {
    const wrapper = mount(ModelPicker, {
      props: {
        modelName: 'openrouter:meta/muse-spark-1.3',
        catalog: SAMPLE_CATALOG,
      },
    })

    await wrapper.findAll('[role="option"]')[0]!.trigger('click')
    expect(wrapper.emitted('select')).toBeUndefined()
  })
})
