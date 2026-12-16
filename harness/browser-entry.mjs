import React from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import plugin from '../desktop/plugin.js'
import { createWorld } from './fixtures.mjs'
const world = createWorld(), key = 'synthetic-omnia-notes:'
const storage = {
  get(k, fallback) { const s = localStorage.getItem(key + k); return s === null ? fallback : JSON.parse(s) },
  set(k, v) { world.prefWrites.push([k, v]); localStorage.setItem(key + k, JSON.stringify(v)) }
}
let root, qc, route
window.H = {
  world,
  before: JSON.stringify(world.data),
  remount() {
    root?.unmount(); qc?.clear()
    const regs = []
    plugin.register({ register: (r) => regs.push(r), storage, rest: world.rest })
    route = regs.find((r) => r.id === 'route')
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity, refetchOnWindowFocus: false } } })
    root = createRoot(document.getElementById('app'))
    root.render(React.createElement(QueryClientProvider, { client: qc }, route.render()))
  }
}
window.H.remount()
