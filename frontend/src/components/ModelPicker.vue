<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { filterModels, formatContextLength } from '@/room/useModels'
import type { ModelCatalogState } from '@/room/useModels'

const MAX_VISIBLE_OPTIONS = 80

export interface DefaultModelOption {
  label: string
  detail: string
}

const props = withDefaults(
  defineProps<{
    modelName: string | null
    catalog: ModelCatalogState
    label?: string
    defaultOption?: DefaultModelOption | null
  }>(),
  {
    label: 'Model',
    defaultOption: null,
  }
)

const emit = defineEmits<{
  select: [name: string | null]
  retry: []
}>()

const searchField = ref<HTMLInputElement | null>(null)
const listElement = ref<HTMLElement | null>(null)
const query = ref('')
const highlightedIndex = ref(0)

const trimmedQuery = computed(() => query.value.trim())
const activeId = computed(() => props.modelName ?? undefined)
const filteredModels = computed(() => filterModels(props.catalog.models, query.value, activeId.value))
const visibleModels = computed(() => filteredModels.value.slice(0, MAX_VISIBLE_OPTIONS))
const hiddenCount = computed(() => Math.max(0, filteredModels.value.length - visibleModels.value.length))
const showDefaultOption = computed(() => props.defaultOption !== null && trimmedQuery.value.length === 0)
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
const totalInteractiveOptions = computed(() => (showDefaultOption.value ? 1 : 0) + visibleModels.value.length)
const activeOptionId = computed(() =>
  totalInteractiveOptions.value > 0 ? optionId(highlightedIndex.value) : undefined
)

function optionId(index: number): string {
  return `model-option-${index}`
}

async function focusSearch(): Promise<void> {
  await nextTick()
  searchField.value?.focus()
}

defineExpose({ focusSearch })

onMounted(() => {
  void focusSearch()
})

watch(
  () => props.label,
  () => {
    query.value = ''
    highlightedIndex.value = 0
    void focusSearch()
  }
)

watch(totalInteractiveOptions, (count) => {
  if (count === 0 || highlightedIndex.value >= count) {
    highlightedIndex.value = 0
  }
})

watch(query, () => {
  highlightedIndex.value = 0
})

function choose(name: string | null): void {
  const chosen = name === null ? null : name.trim() || null
  if (chosen === props.modelName) return
  emit('select', chosen)
}

function scrollHighlightedIntoView(): void {
  const active = listElement.value?.querySelector<HTMLElement>(`#${optionId(highlightedIndex.value)}`)
  active?.scrollIntoView?.({ block: 'nearest' })
}

async function moveHighlight(delta: number): Promise<void> {
  const count = totalInteractiveOptions.value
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
  if (showDefaultOption.value && highlightedIndex.value === 0) {
    choose(null)
    return
  }
  const modelIndex = showDefaultOption.value ? highlightedIndex.value - 1 : highlightedIndex.value
  const highlighted = visibleModels.value[modelIndex]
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
  <form id="model-picker-form" class="picker" @submit.prevent="submit">
    <div class="picker__head">
      <label class="picker__label" for="model-search">{{ label }}</label>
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
      :aria-controls="totalInteractiveOptions > 0 ? 'model-options' : undefined"
      :aria-activedescendant="activeOptionId"
      placeholder="Search models or type provider:model…"
      autocomplete="off"
      spellcheck="false"
      @keydown="onSearchKeydown"
    />

    <div class="picker__body">
      <p v-if="catalog.status === 'loading' && catalog.models.length === 0 && !showDefaultOption" class="picker__status" role="status">
        Loading models…
      </p>

      <div v-else-if="catalog.status === 'error' && catalog.models.length === 0 && !showDefaultOption" class="picker__error" role="alert">
        <p class="picker__error-text">{{ catalog.error }}</p>
        <button type="button" class="picker__button picker__button--small" @click="emit('retry')">Retry</button>
      </div>

      <template v-else-if="totalInteractiveOptions > 0">
        <ul id="model-options" ref="listElement" class="picker__list" role="listbox" :aria-label="`Available ${label.toLowerCase()}s`">
          <li v-if="showDefaultOption && defaultOption" role="presentation">
            <button
              :id="optionId(0)"
              type="button"
              role="option"
              data-option="default"
              class="picker__option"
              :class="{
                'picker__option--active': highlightedIndex === 0,
                'picker__option--current': modelName === null,
              }"
              :aria-selected="modelName === null"
              @mouseenter="highlightedIndex = 0"
              @click="choose(null)"
            >
              <span class="picker__option-top">
                <span class="picker__option-label">{{ defaultOption.label }}</span>
                <span v-if="modelName === null" class="picker__option-current">current</span>
              </span>
              <span class="picker__option-id">{{ defaultOption.detail }}</span>
            </button>
          </li>

          <li v-for="(option, index) in visibleModels" :key="option.id" role="presentation">
            <button
              :id="optionId(showDefaultOption ? index + 1 : index)"
              type="button"
              role="option"
              class="picker__option"
              :class="{
                'picker__option--active': (showDefaultOption ? index + 1 : index) === highlightedIndex,
                'picker__option--current': option.id === modelName,
              }"
              :aria-selected="option.id === modelName"
              @mouseenter="highlightedIndex = showDefaultOption ? index + 1 : index"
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

        <p v-if="catalog.status === 'loading' && catalog.models.length === 0" class="picker__status" role="status">
          Loading models…
        </p>
        <div v-else-if="catalog.status === 'error' && catalog.models.length === 0" class="picker__error picker__error--spaced" role="alert">
          <p class="picker__error-text">{{ catalog.error }}</p>
          <button type="button" class="picker__button picker__button--small" @click="emit('retry')">Retry</button>
        </div>
        <p v-else-if="hiddenCount > 0" class="picker__hint">
          Showing {{ visibleModels.length }} of {{ filteredModels.length }} — type to narrow.
        </p>
      </template>

      <p v-else-if="catalog.models.length > 0" class="picker__status">No models match “{{ trimmedQuery }}”.</p>
      <p v-else class="picker__status">No models returned by {{ catalog.provider || 'the provider' }}.</p>
    </div>

    <div v-if="canUseCustom" class="picker__custom">
      <button
        type="button"
        class="picker__button picker__button--primary"
        @click="choose(trimmedQuery)"
      >
        Use “{{ trimmedQuery }}”
      </button>
    </div>
  </form>
</template>

<style scoped>
.picker {
  display: flex;
  flex-direction: column;
  min-width: 0;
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
  max-height: 16rem;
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

.picker__error--spaced {
  margin-top: 0.5rem;
}

.picker__error-text {
  margin: 0;
  font-size: var(--size-small);
  color: var(--error);
}

.picker__custom {
  display: flex;
  justify-content: flex-end;
  margin-top: 0.55rem;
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
</style>
