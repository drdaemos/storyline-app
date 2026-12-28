<script setup lang="ts">
import { computed } from 'vue'
import { activityLabel, agendaFlag, canReact, clocksFlag, connectionLabel, isWorking } from '@/room/roomState'
import type { ModelCatalog } from '@/room/useModels'
import type { Room } from '@/room/useRoom'
import AgendaCard from './AgendaCard.vue'
import ClocksCard from './ClocksCard.vue'
import Composer from './Composer.vue'
import ConversationLog from './ConversationLog.vue'
import RoomHeader from './RoomHeader.vue'
import type { PanelToggle } from './RoomHeader.vue'
import { usePanels } from './usePanels'

const props = defineProps<{ room: Room; models: ModelCatalog; story: string }>()

const state = computed(() => props.room.state.value)
const connection = computed(() => props.room.connection.value)
const working = computed(() => isWorking(state.value))
const activity = computed(() => activityLabel(state.value))
const reactable = computed(() => canReact(state.value))
const connectionNote = computed(() => connectionLabel(connection.value.status))

const shown = usePanels()
const hasAgenda = computed(() => state.value.agenda.length > 0 || state.value.agendaError !== null)
const hasClocks = computed(() => state.value.clocks.length > 0 || state.value.hiddenClocks > 0)
const panels = computed<PanelToggle[]>(() => [
  ...(hasAgenda.value
    ? [{ id: 'agenda', label: 'Agenda', shown: shown.agenda.value, flag: agendaFlag(state.value) }]
    : []),
  ...(hasClocks.value
    ? [{ id: 'clocks', label: 'Clocks', shown: shown.clocks.value, flag: clocksFlag(state.value) }]
    : []),
])

function togglePanel(id: string): void {
  if (id === 'agenda') shown.agenda.value = !shown.agenda.value
  if (id === 'clocks') shown.clocks.value = !shown.clocks.value
}
</script>

<template>
  <section class="conversation" aria-label="Conversation with the writer">
    <RoomHeader
      :story="story"
      :model-name="state.modelName"
      :review-model-name="state.reviewModelName"
      :model-catalog="models.state.value"
      :working="working"
      :connection-note="connectionNote"
      :panels="panels"
      @toggle-panel="togglePanel"
      @change-model="room.changeModel"
      @change-review-model="room.changeReviewModel"
      @open-models="models.ensureLoaded"
      @retry-models="models.reload"
      @undo="room.undo"
      @clear="room.clear"
    />
    <AgendaCard v-if="shown.agenda.value" :items="state.agenda" :error="state.agendaError" />
    <ClocksCard v-if="shown.clocks.value" :clocks="state.clocks" :hidden="state.hiddenClocks" />
    <ConversationLog
      :entries="state.entries"
      :hidden-entries="state.hiddenEntries"
      :outbox="state.outbox"
      :activity="activity"
      :reactable="reactable"
      @react="room.react"
    />
    <Composer
      :draft="state.draft"
      :working="working"
      :queue="state.queue"
      :disabled="connection.status === 'failed'"
      @update:draft="room.setDraft"
      @send="room.send"
      @stop="room.stop"
    />
  </section>
</template>

<style scoped>
.conversation {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 1rem;
  height: 100%;
  min-height: 0;
  min-width: 0;
  padding: 1.15rem 1.35rem 1.35rem;
  background: var(--surface-blotter);
  border-radius: var(--radius-blotter);
  box-shadow: var(--shadow-blotter);
}

/* A tooled line just inside the pad's edge. */
.conversation::before {
  content: '';
  position: absolute;
  inset: 7px;
  border: 1px solid var(--blotter-tooling);
  border-radius: calc(var(--radius-blotter) - 4px);
  pointer-events: none;
}

.conversation > * {
  position: relative;
}

@media (max-width: 760px) {
  /* The pad fills the screen: it is the ground the notes lie on, not another box around them. */
  .conversation {
    padding: 0.5rem 0.5rem max(0.5rem, env(safe-area-inset-bottom));
    gap: 0.5rem;
    border-radius: 0;
    box-shadow: none;
  }

  .conversation::before {
    display: none;
  }
}
</style>
