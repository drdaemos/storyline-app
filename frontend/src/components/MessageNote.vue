<script setup lang="ts">
import { computed } from 'vue'
import { renderMarkdown } from '@/markdown/markdown'
import type { MessageEntry } from '@/protocol/types'

const props = defineProps<{
  entry: MessageEntry
  /** For a prompt the room has not shown yet: where it stands, e.g. "Sending…". */
  pending?: string
}>()

const streaming = computed(() => props.entry.reply_id !== null)
const html = computed(() => (props.entry.role === 'writer' ? renderMarkdown(props.entry.text, { chat: true }) : ''))
const empty = computed(() => props.entry.text.trim() === '')
</script>

<template>
  <div
    v-if="!empty"
    class="note on-paper"
    :class="[`note--${entry.role}`, { 'note--pending': pending }]"
    :data-role="entry.role"
    :aria-busy="streaming"
  >
    <template v-if="entry.role === 'user'">
      <p class="note__user">{{ entry.text }}</p>
      <p v-if="pending" class="note__pending" role="status">{{ pending }}</p>
    </template>
    <!-- renderMarkdown escapes raw HTML except whitelisted details/summary tags -->
    <div v-else class="prose prose--note" v-html="html"></div>
  </div>
</template>

<style scoped>
.note {
  padding: 0.8rem 1.05rem;
  border-radius: var(--radius-paper);
  box-shadow: var(--shadow-note);
  color: var(--ink);
}

.note--user {
  align-self: flex-end;
  max-width: 88%;
  background: var(--surface-note-user);
}

.note--writer {
  align-self: stretch;
  background: var(--surface-note-writer);
  font-family: var(--font-note);
}

.note__user {
  margin: 0;
  font-size: 1.125rem;
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.note--pending {
  opacity: 0.75;
}

.note__pending {
  margin: 0.3rem 0 0;
  font-size: var(--size-small);
  font-style: italic;
  color: var(--ink-muted);
  text-align: right;
}

@media (max-width: 760px) {
  .note {
    padding: 0.6rem 0.75rem;
  }

  .note--user {
    max-width: 92%;
  }

  .note__user {
    font-size: 1.0625rem;
  }
}
</style>
