import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { defineComponent, h } from 'vue'
import { mount } from '@vue/test-utils'
import { usePolling } from '@/composables/usePolling.js'

let visibility = 'visible'
beforeEach(() => {
  vi.useFakeTimers()
  visibility = 'visible'
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility })
})
afterEach(() => { vi.useRealTimers() })

const setVisibility = (v) => { visibility = v; document.dispatchEvent(new Event('visibilitychange')) }
const host = (fn, ms, opts) => mount(defineComponent({ setup () { usePolling(fn, ms, opts); return () => h('div') } }))

describe('usePolling', () => {
  it('fetches immediately and then on the interval', () => {
    const fn = vi.fn()
    const w = host(fn, 1000)
    expect(fn).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(3000)
    expect(fn).toHaveBeenCalledTimes(4)
    w.unmount()
  })

  it('stops while the tab is hidden and refreshes once when it is shown again', () => {
    const fn = vi.fn()
    const w = host(fn, 1000)
    setVisibility('hidden')
    vi.advanceTimersByTime(10_000)
    expect(fn).toHaveBeenCalledTimes(1)          // no calls while hidden
    setVisibility('visible')
    expect(fn).toHaveBeenCalledTimes(2)          // immediate refresh on return
    vi.advanceTimersByTime(1000)
    expect(fn).toHaveBeenCalledTimes(3)
    w.unmount()
  })

  it('stops polling and listening on unmount', () => {
    const fn = vi.fn()
    const w = host(fn, 1000)
    w.unmount()
    vi.advanceTimersByTime(5000)
    setVisibility('hidden'); setVisibility('visible')
    expect(fn).toHaveBeenCalledTimes(1)
  })

  it('can skip the immediate fetch', () => {
    const fn = vi.fn()
    const w = host(fn, 1000, { immediate: false })
    expect(fn).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1000)
    expect(fn).toHaveBeenCalledTimes(1)
    w.unmount()
  })
})
