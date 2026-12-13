// Poll `fn` every `intervalMs` while the component is mounted, but not while the browser
// tab is hidden: polling stops on `visibilitychange` to hidden and resumes (with one
// immediate refresh) when the tab is visible again. A dashboard left open in a
// background tab otherwise kept calling the API around the clock.
import { onMounted, onBeforeUnmount } from 'vue'

export function usePolling (fn, intervalMs, { immediate = true } = {}) {
  let timer = null
  const hidden = () => typeof document !== 'undefined' && document.visibilityState === 'hidden'

  const stop = () => {
    if (timer !== null) { clearInterval(timer); timer = null }
  }
  const start = () => {
    if (timer === null && !hidden()) timer = setInterval(() => { if (!hidden()) fn() }, intervalMs)
  }
  const onVisibility = () => {
    if (hidden()) { stop() } else { fn(); start() }
  }

  onMounted(() => {
    if (immediate) fn()
    start()
    document.addEventListener('visibilitychange', onVisibility)
  })
  onBeforeUnmount(() => {
    stop()
    document.removeEventListener('visibilitychange', onVisibility)
  })

  return { start, stop, refresh: fn }
}
