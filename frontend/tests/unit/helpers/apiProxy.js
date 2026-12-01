// A stand-in for '@/services/api' that answers every call.
//
// `api.<namespace>.<method>(...)` (and `axiosInstance.get(...)` style calls)
// return a vi.fn that resolves with `{ data }`. `data` is an empty array
// unless a fixture was registered for that call path ('vms.list', 'get', ...).
// A fixture may be a value or a function of the call arguments; it is cloned
// per call so views can mutate what they get back.
import { vi } from 'vitest'

export function createApiProxy () {
  const fixtures = new Map()
  const fns = new Map()

  const respond = (path, args) => {
    const fixture = fixtures.has(path) ? fixtures.get(path) : []
    const data = typeof fixture === 'function' ? fixture(...args) : structuredClone(fixture)
    if (data instanceof Error) return Promise.reject(data)
    return Promise.resolve({ data, status: 200, statusText: 'OK', headers: {}, config: {} })
  }

  const fnFor = (path) => {
    if (!fns.has(path)) fns.set(path, vi.fn((...args) => respond(path, args)))
    return fns.get(path)
  }

  // Properties that must not look like api namespaces/methods: promise
  // detection (`then`), module interop, and vitest/pretty-format probes.
  const notApi = new Set(['then', 'catch', 'finally', '__esModule', 'toJSON', 'asymmetricMatch',
    '$$typeof', 'nodeType', 'constructor', 'prototype'])

  const namespace = (ns) => new Proxy(function () {}, {
    get (_, key) {
      if (typeof key === 'symbol' || notApi.has(key)) return undefined
      return fnFor(`${ns}.${key}`)
    },
    // Calling the namespace itself (axios-style `api.get(url)` / `api(config)`)
    apply (_, __, args) { return fnFor(ns)(...args) }
  })

  const namespaces = new Map()
  const api = new Proxy({}, {
    get (_, key) {
      if (typeof key === 'symbol' || notApi.has(key)) return undefined
      if (!namespaces.has(key)) namespaces.set(key, namespace(key))
      return namespaces.get(key)
    },
    has () { return true }
  })

  return {
    api,
    /** The vi.fn behind a call path, e.g. fn('vms.list'). Created on demand. */
    fn: fnFor,
    /** Register response data for a call path. */
    fixture (path, data) { fixtures.set(path, data); return this },
    /** Paths that were called, in first-call order. */
    calledPaths () { return [...fns.entries()].filter(([, f]) => f.mock.calls.length).map(([p]) => p) },
    reset () {
      fixtures.clear()
      for (const f of fns.values()) f.mockClear()
    }
  }
}
