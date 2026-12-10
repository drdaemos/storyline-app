<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { filterModels, formatContextLength } from '@/room/useModels'
import type { ModelCatalogState } from '@/room/useModels'
import { useDismiss } from './useDismiss'

const MAX_VISIBLE_OPTIONS = 80

const props = defineProps<{
  modelName: string
  catalog: ModelCatalogState
}>()

const emit = defineEmits<{
  select: [name: string]
  open: []
  retry: []
}>()

const open = ref(false)
const root = ref<HTMLElement | null>(null)
const triggerButton = ref<HTMLButtonElement | null>(null)
const searchField = ref<HTMLInputElement | null>(null)
const listElement = ref<HTMLElement | null>(null)
const query = ref('')
const highlightedIndex = ref(0)

useDismiss(open, root, triggerButton)

const trimmedQuery = computed(() => query.value.trim())
const filteredModels = computed(() => filterModels(props.catalog.models, query.value, props.modelName))
const visibleModels = computed(() => filteredModels.value.slice(0, MAX_VISIBLE_OPTIONS))
const hiddenCount = computed(() => Math.max(0, filteredModels.value.length - visibleModels.value.length))
const hasExactMatch = computed(() => {
  const target = trimmedQuery.value.toLowerCase()
  return target.length > 0 && props.catalog.models.some((model) => model.id.toLowerCase() === target)
})
const canUseCustom = computed(
  () =>
    trimmedQuery.value.length > 0 &&
    !hasExactMatch.value &&
    (visibleModels.value.length === 0 || trimmedQuery.value.includes(':'))
)
const activeOptionId = computed(() =>
  visibleModels.value.length > 0 ? optionId(highlightedIndex.value) : undefined
)

function optionId(index: number): string {
  return `model-option-${index}`
}

watch(open, async (isOpen) => {
  if (!isOpen) return
  query.value = ''
  highlightedIndex.value = 0
  emit('open')
  await nextTick()
  searchField.value?.focus()
})

watch(visibleModels, (options) => {
  if (options.length === 0) {
    highlightedIndex.value = 0
  } else if (highlightedIndex.value >= options.length) {
    highlightedIndex.value = 0
  }
})

watch(query, () => {
  highlightedIndex.value = 0
})

function close(): void {
  open.value = false
  triggerButton.value?.focus()
}

function choose(name: string): void {
  const chosen = name.trim()
  close()
  if (chosen && chosen !== props.modelName) emit('select', chosen)
}

function scrollHighlightedIntoView(): void {
  const active = listElement.value?.querySelector<HTMLElement>(`#${optionId(highlightedIndex.value)}`)
  active?.scrollIntoView?.({ block: 'nearest' })
}

async function moveHighlight(delta: number): Promise<void> {
  const count = visibleModels.value.length
  if (count === 0) return
  highlightedIndex.value = (highlightedIndex.value + delta + count) % count
  await nextTick()
  scrollHighlightedIntoView()
}

function onSearchKeydown(event: KeyboardEvent): void {
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    void moveHighlight(1)
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    void moveHighlight(-1)
  }
}

function submit(): void {
  const highlighted = visibleModels.value[highlightedIndex.value]
  if (highlighted) {
    choose(highlighted.id)
    return
  }
  if (trimmedQuery.value) {
    choose(trimmedQuery.value)
  }
}
</script>

<template>
  <div ref="root" class="picker">
    <button
      ref="triggerButton"
      type="button"
      class="picker__trigger"
      :aria-expanded="open"
      :aria-controls="open ? 'model-popover' : undefined"
      :title="`Model: ${modelName}. Change it.`"
      @click="open = !open"
    >
      <span class="sr-only">Model: </span>{{ modelName || 'model' }}
    </button>

    <form v-if="open" id="model-popover" class="picker__popover on-paper" @submit.prevent="submit">
      <div class="picker__head">
        <label class="picker__label" for="model-search">Model</label>
        <span v-if="catalog.provider" class="picker__provider">{{ catalog.provider }}</span>
      </div>

      <input
        id="model-search"
        ref="searchField"
        v-model="query"
        class="picker__input"
        type="text"
        role="combobox"
        aria-autocomplete="list"
        aria-expanded="true"
        :aria-controls="visibleModels.length > 0 ? 'model-options' : undefined"
        :aria-activedescendant="activeOptionId"
        placeholder="Search models or type provider:model…"
        autocomplete="off"
        spellcheck="false"
        @keydown="onSearchKeydown"
      />

      <div class="picker__body">
        <p v-if="catalog.status === 'loading' && catalog.models.length === 0" class="picker__status" role="status">
          Loading models…
        </p>

        <div v-else-if="catalog.status === 'error' && catalog.models.length === 0" class="picker__error" role="alert">
          <p class="picker__error-text">{{ catalog.error }}</p>
          <button type="button" class="picker__button picker__button--small" @click="emit('retry')">Retry</button>
        </div>

        <template v-else-if="visibleModels.length > 0">
          <ul id="model-options" ref="listElement" class="picker__list" role="listbox" aria-label="Available models">
            <li v-for="(option, index) in visibleModels" :key="option.id" role="presentation">
              <button
                :id="optionId(index)"
                type="button"
                role="option"
                class="picker__option"
                :class="{
                  'picker__option--active': index === highlightedIndex,
                  'picker__option--current': option.id === modelName,
                }"
                :aria-selected="option.id === modelName"
                @mouseenter="highlightedIndex = index"
                @click="choose(option.id)"
              >
                <span class="picker__option-top">
                  <span class="picker__option-label">{{ option.label }}</span>
                  <span class="picker__option-meta">
                    <span v-if="formatContextLength(option.context_length)" class="picker__option-ctx">
                      {{ formatContextLength(option.context_length) }}
                    </span>
                    <span v-if="option.id === modelName" class="picker__option-current">current</span>
                  </span>
                </span>
                <span class="picker__option-id">{{ option.id }}</span>
              </button>
            </li>
          </ul>
          <p v-if="hiddenCount > 0" class="picker__hint">
            Showing {{ visibleModels.length }} of {{ filteredModels.length }} — type to narrow.
          </p>
        </template>

        <p v-else-if="catalog.models.length > 0" class="picker__status">No models match “{{ trimmedQuery }}”.</p>
        <p v-else class="picker__status">No models returned by {{ catalog.provider || 'the provider' }}.</p>
      </div>

      <p class="picker__note">A turn that is running finishes on the previous model.</p>

      <div class="picker__actions">
        <button type="button" class="picker__button" @click="close">Cancel</button>
        <button
          v-if="canUseCustom"
          type="button"
          class="picker__button picker__button--primary"
          @click="choose(trimmedQuery)"
        >
          Use “{{ trimmedQuery }}”
        </button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.picker {
  position: relative;
  flex: 0 1 auto;
  min-width: 0;
}

.picker__trigger {
  max-width: 100%;
  min-height: 28px;
  margin-left: -0.35rem;
  padding: 0 0.35rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: transparent;
  color: var(--ink-on-desk-muted);
  border: 0;
  border-radius: var(--radius-button);
  font-family: var(--font-typewriter);
  font-size: 0.8125rem;
  text-decoration: underline dotted;
  text-underline-offset: 3px;
}

.picker__trigger:hover {
  background: var(--desk-hover);
  color: var(--link-on-desk-hover);
}

.picker__popover {
  position: absolute;
  z-index: 20;
  top: calc(100% + 0.4rem);
  left: 0;
  width: min(26rem, 88vw);
  padding: 0.85rem;
  background: var(--menu-ground);
  color: var(--ink);
  border-radius: var(--radius-paper);
  box-shadow: var(--shadow-popover);
}

.picker__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.5rem;
  margin-bottom: 0.3rem;
}

.picker__label {
  font-size: var(--size-small);
  color: var(--ink-muted);
}

.picker__provider {
  font-family: var(--font-typewriter);
  font-size: 0.75rem;
  color: var(--ink-faint);
}

.picker__input {
  width: 100%;
  min-height: 38px;
  padding: 0 0.6rem;
  background: var(--field);
  color: var(--ink);
  border: 1.5px solid var(--field-edge);
  border-radius: var(--radius-paper);
  font-family: var(--font-typewriter);
  font-size: 0.875rem;
}

.picker__input::placeholder {
  color: var(--field-placeholder);
}

.picker__body {
  margin-top: 0.55rem;
}

.picker__list {
  max-height: 15.5rem;
  margin: 0;
  padding: 0.15rem 0;
  list-style: none;
  overflow-y: auto;
  border: 1px solid var(--paper-rule-warm);
  border-radius: var(--radius-paper);
  background: var(--field);
}

.picker__option {
  display: flex;
  flex-direction: column;
  gap: 0.12rem;
  width: 100%;
  padding: 0.45rem 0.6rem;
  text-align: left;
  background: transparent;
  color: var(--ink);
  border: 0;
  border-bottom: 1px solid var(--paper-shade);
}

.picker__list li:last-child .picker__option {
  border-bottom: 0;
}

.picker__option--active,
.picker__option:hover {
  background: var(--menu-hover);
}

.picker__option--current {
  border-left: 3px solid var(--accent);
  padding-left: calc(0.6rem - 3px);
}

.picker__option-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.5rem;
  width: 100%;
}

.picker__option-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 0.9375rem;
  color: var(--ink);
}

.picker__option-meta {
  flex: none;
  display: inline-flex;
  align-items: baseline;
  gap: 0.4rem;
}

.picker__option-ctx {
  font-family: var(--font-typewriter);
  font-size: 0.75rem;
  color: var(--ink-faint);
}

.picker__option-current {
  font-size: 0.75rem;
  font-variant: small-caps;
  letter-spacing: var(--tracking-caps);
  color: var(--accent);
}

.picker__option-id {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-typewriter);
  font-size: 0.75rem;
  color: var(--ink-muted);
}

.picker__status,
.picker__hint {
  margin: 0.4rem 0 0;
  font-size: var(--size-small);
  color: var(--ink-muted);
}

.picker__status {
  padding: 0.5rem 0.25rem;
  font-style: italic;
}

.picker__error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
  padding: 0.5rem 0.6rem;
  border: 1px solid var(--paper-rule-warm);
  border-radius: var(--radius-paper);
  background: var(--note-error);
}

.picker__error-text {
  margin: 0;
  font-size: var(--size-small);
  color: var(--error);
}

.picker__note {
  margin: 0.55rem 0 0;
  font-size: var(--size-small);
  color: var(--ink-muted);
}

.picker__actions {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
  margin-top: 0.65rem;
}

.picker__button {
  min-height: 36px;
  padding: 0 0.85rem;
  background: var(--button-ground);
  color: var(--button-ink);
  border: 1.5px solid var(--button-edge);
  border-radius: var(--radius-button);
}

.picker__button:hover {
  background: var(--button-ground-hover);
}

.picker__button--small {
  flex: none;
  min-height: 30px;
  padding: 0 0.6rem;
  font-size: var(--size-small);
}

.picker__button--primary {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: var(--send-bottom);
  border-color: var(--send-bottom);
  color: var(--send-ink);
}

.picker__button--primary:hover {
  background: var(--send-top);
}

@media (max-width: 760px) {
  .picker__trigger {
    min-height: 20px;
    font-size: 0.6875rem;
  }

  .picker__popover {
    width: min(22rem, 90vw);
  }
}
</style>
