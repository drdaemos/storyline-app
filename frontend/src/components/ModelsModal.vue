<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { ModelCatalogState } from '@/room/useModels'
import ModelPicker from './ModelPicker.vue'
import type { DefaultModelOption } from './ModelPicker.vue'

type ModelRole = 'writer' | 'reviewer'

const props = defineProps<{
  open: boolean
  modelName: string
  reviewModelName: string | null
  catalog: ModelCatalogState
}>()

const emit = defineEmits<{
  close: []
  'change-model': [name: string]
  'change-review-model': [name: string | null]
  retry: []
}>()

const activeRole = ref<ModelRole>('writer')

const activeModelName = computed(() => (activeRole.value === 'writer' ? props.modelName : props.reviewModelName))
const pickerLabel = computed(() => (activeRole.value === 'writer' ? 'Writer model' : 'Reviewer model'))
const reviewerDefaultOption = computed<DefaultModelOption | null>(() =>
  activeRole.value === 'reviewer'
    ? {
        label: 'Same as writer model (default)',
        detail: props.modelName || 'main story model',
      }
    : null
)

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    emit('close')
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      activeRole.value = 'writer'
      document.addEventListener('keydown', onKeydown)
    } else {
      document.removeEventListener('keydown', onKeydown)
    }
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKeydown)
})

function onSelect(name: string | null): void {
  if (activeRole.value === 'writer') {
    if (name) emit('change-model', name)
  } else {
    emit('change-review-model', name)
  }
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="modal-veil" @click.self="emit('close')">
      <div
        id="models-modal"
        class="modal on-paper"
        role="dialog"
        aria-modal="true"
        aria-labelledby="models-modal-title"
      >
        <div class="modal__head">
          <h2 id="models-modal-title" class="modal__title">Models</h2>
          <button type="button" class="modal__close" aria-label="Close models dialog" @click="emit('close')">
            <span aria-hidden="true">×</span>
          </button>
        </div>

        <div class="modal__tabs" role="tablist" aria-label="Model role">
          <button
            type="button"
            role="tab"
            data-model-role="writer"
            class="modal__tab"
            :class="{ 'modal__tab--active': activeRole === 'writer' }"
            :aria-selected="activeRole === 'writer'"
            @click="activeRole = 'writer'"
          >
            <span class="modal__tab-name">Writer</span>
            <span class="modal__tab-value">{{ modelName || 'default' }}</span>
          </button>

          <button
            type="button"
            role="tab"
            data-model-role="reviewer"
            class="modal__tab"
            :class="{ 'modal__tab--active': activeRole === 'reviewer' }"
            :aria-selected="activeRole === 'reviewer'"
            @click="activeRole = 'reviewer'"
          >
            <span class="modal__tab-name">Reviewer</span>
            <span class="modal__tab-value">{{ reviewModelName || 'Same as writer' }}</span>
          </button>
        </div>

        <ModelPicker
          :model-name="activeModelName"
          :catalog="catalog"
          :label="pickerLabel"
          :default-option="reviewerDefaultOption"
          @select="onSelect"
          @retry="emit('retry')"
        />

        <div class="modal__foot">
          <p class="modal__note">A turn that is running finishes on the previous model.</p>
          <button type="button" class="modal__done" @click="emit('close')">Done</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.modal-veil {
  position: fixed;
  inset: 0;
  z-index: 40;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 1rem;
  background: var(--veil);
}

.modal {
  width: min(30rem, 94vw);
  max-height: 88dvh;
  overflow-y: auto;
  padding: 1rem 1.05rem;
  background: var(--menu-ground);
  color: var(--ink);
  border-radius: var(--radius-paper);
  box-shadow: var(--shadow-popover);
}

.modal__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  margin-bottom: 0.7rem;
}

.modal__title {
  margin: 0;
  font-size: 1.25rem;
  font-style: italic;
  font-weight: 400;
  color: var(--ink);
}

.modal__close {
  min-width: 34px;
  min-height: 34px;
  background: transparent;
  color: var(--ink-muted);
  border: 0;
  border-radius: var(--radius-button);
  font-size: 1.35rem;
  line-height: 1;
}

.modal__close:hover {
  background: var(--menu-hover);
  color: var(--ink);
}

.modal__tabs {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.45rem;
  margin-bottom: 0.85rem;
}

.modal__tab {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.12rem;
  min-width: 0;
  padding: 0.48rem 0.65rem;
  text-align: left;
  background: var(--field);
  color: var(--ink);
  border: 1.5px solid var(--paper-rule-warm);
  border-radius: var(--radius-paper);
}

.modal__tab:hover {
  background: var(--menu-hover);
}

.modal__tab--active {
  border-color: var(--accent);
  background: var(--paper);
}

.modal__tab-name {
  font-size: 0.75rem;
  font-variant: small-caps;
  letter-spacing: var(--tracking-caps);
  color: var(--ink-muted);
}

.modal__tab--active .modal__tab-name {
  color: var(--accent);
}

.modal__tab-value {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-typewriter);
  font-size: 0.75rem;
  color: var(--ink);
}

.modal__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  margin-top: 0.85rem;
  padding-top: 0.7rem;
  border-top: 1px solid var(--paper-rule-warm);
}

.modal__note {
  margin: 0;
  font-size: var(--size-small);
  color: var(--ink-muted);
}

.modal__done {
  flex: none;
  min-height: 36px;
  padding: 0 0.9rem;
  background: var(--button-ground);
  color: var(--button-ink);
  border: 1.5px solid var(--button-edge);
  border-radius: var(--radius-button);
}

.modal__done:hover {
  background: var(--button-ground-hover);
}
</style>
