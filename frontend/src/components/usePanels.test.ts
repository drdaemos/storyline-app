import { effectScope, nextTick } from 'vue'
import { NARROW_SCREEN } from './useMediaQuery'
import { PANELS_STORAGE_KEY, usePanels } from './usePanels'

function matchOnly(...queries: string[]): void {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: queries.includes(query),
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }))
}

function panels() {
  const scope = effectScope()
  const result = scope.run(() => usePanels())!
  return { ...result, stop: () => scope.stop() }
}

afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
})

describe('usePanels', () => {
  it('shows both panels on a wide screen before any choice', () => {
    matchOnly()
    const { agenda, clocks, stop } = panels()
    expect([agenda.value, clocks.value]).toEqual([true, true])
    stop()
  })

  it('hides both panels on a narrow screen before any choice', () => {
    matchOnly(NARROW_SCREEN)
    const { agenda, clocks, stop } = panels()
    expect([agenda.value, clocks.value]).toEqual([false, false])
    stop()
  })

  it('remembers the choice for the next room', async () => {
    matchOnly(NARROW_SCREEN)
    const first = panels()
    first.clocks.value = true
    await nextTick()
    first.stop()
    const second = panels()
    expect([second.agenda.value, second.clocks.value]).toEqual([false, true])
    second.stop()
  })

  it('falls back to the default when what is stored is not a choice', () => {
    matchOnly()
    localStorage.setItem(PANELS_STORAGE_KEY, '{not json')
    const { agenda, stop } = panels()
    expect(agenda.value).toBe(true)
    stop()
  })
})
