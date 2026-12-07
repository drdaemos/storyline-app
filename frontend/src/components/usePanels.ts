/** Which of the room's side panels (agenda, clocks) the user keeps shown; remembered on this device. */
import { ref, watch } from 'vue'
import type { Ref } from 'vue'
import { NARROW_SCREEN } from './useMediaQuery'

export const PANELS_STORAGE_KEY = 'storyline.panels'

export interface Panels {
  agenda: Ref<boolean>
  clocks: Ref<boolean>
}

interface Stored {
  agenda?: unknown
  clocks?: unknown
}

function readStored(): Stored {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(PANELS_STORAGE_KEY) ?? 'null')
    return typeof parsed === 'object' && parsed !== null ? (parsed as Stored) : {}
  } catch {
    return {}
  }
}

/**
 * The panels start as the user last left them; before any choice, a wide screen shows them and a
 * narrow one hides them, so the conversation keeps the room.
 */
export function usePanels(): Panels {
  const narrow = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(NARROW_SCREEN).matches
    : false
  const shownByDefault = !narrow
  const stored = readStored()
  const agenda = ref(typeof stored.agenda === 'boolean' ? stored.agenda : shownByDefault)
  const clocks = ref(typeof stored.clocks === 'boolean' ? stored.clocks : shownByDefault)
  watch([agenda, clocks], ([agendaShown, clocksShown]) => {
    try {
      localStorage.setItem(PANELS_STORAGE_KEY, JSON.stringify({ agenda: agendaShown, clocks: clocksShown }))
    } catch {
      // Private browsing may refuse storage; the choice then lasts for this page only.
    }
  })
  return { agenda, clocks }
}
