/** When a page may have lost its connections without being told: the network came back, or the page came back to the screen. */

export type ResumeReason = 'online' | 'visible'

/**
 * Call `callback` when the device is back online, when the page is shown again after being in the
 * background (a phone may have frozen it), and when the browser restores it from its page cache.
 * Returns the function that stops listening.
 */
export function onResume(callback: (reason: ResumeReason) => void): () => void {
  const online = () => callback('online')
  const visible = () => {
    if (document.visibilityState === 'visible') callback('visible')
  }
  // A page restored from the back/forward cache has had every connection closed under it.
  const restored = (event: PageTransitionEvent) => {
    if (event.persisted) callback('online')
  }
  window.addEventListener('online', online)
  document.addEventListener('visibilitychange', visible)
  window.addEventListener('pageshow', restored)
  return () => {
    window.removeEventListener('online', online)
    document.removeEventListener('visibilitychange', visible)
    window.removeEventListener('pageshow', restored)
  }
}
