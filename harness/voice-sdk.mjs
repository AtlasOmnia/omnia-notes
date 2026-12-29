// Desktop SDK boundary for the voice lane only; the plugin and its React components run unchanged.
// Same surface as browser-sdk.mjs plus a scriptable stand-in for the optional
// `useSurfaceDictation` export (src/sdk/index.ts in the host). The stand-in never opens a
// microphone, never transcribes, never talks to a provider: the test drives it through
// window.VOICE (partials, settle, fail, levels, elapsed). Chat entry points are recorders.
import { jsx } from 'react/jsx-runtime'
import { useCallback, useEffect, useRef, useState } from 'react'
export { useQuery, useQueryClient } from '@tanstack/react-query'
export const ROUTES_AREA = 'routes', SIDEBAR_NAV_AREA = 'nav', PALETTE_AREA = 'palette'

const atom = (value) => {
  const ls = new Set()
  return {
    get: () => value,
    set(next) { value = next; for (const fn of [...ls]) fn(value) },
    listen(fn) { ls.add(fn); return () => ls.delete(fn) },
    subscribe(fn) { fn(value); ls.add(fn); return () => ls.delete(fn) }
  }
}
const V = (globalThis.VOICE = {
  profile: atom('synthetic'),
  connectionId: atom('conn-synthetic'),
  level: atom(0),
  log: [], // ['mount'|'unmount'|'start'|'stop'|'stopAndSend'|'cancel'|'settle'|'fail'|'focusInput', id, detail]
  chat: [], // any newChat/composer use: must stay empty for recording flows
  instances: new Set(),
  seq: 0,
  active: null, // instance currently recording
  pending: [], // instances waiting in 'transcribing', oldest first
  auto: [], // queued transcripts settled automatically on stop (FIFO)
  autoDelayMs: 30,
  ops(op) { return V.log.filter((e) => e[0] === op) },
  hook: null, // set below: lets the harness control exercise the stand-in directly
  partial(text) { const i = V.active; if (!i) throw new Error('VOICE.partial: nothing recording'); update(i, { partial: text }) },
  tick(seconds) { const i = V.active; if (i) update(i, { elapsedSeconds: seconds }) },
  /** Deliver the settled transcript for the oldest pending take. `late` allows delivery after unmount. */
  settle(text, { late = false } = {}) {
    const i = V.pending.shift()
    if (!i) throw new Error('VOICE.settle: nothing transcribing')
    V.log.push(['settle', i.id, { text, mounted: i.mounted, discarded: !!i.discarded }])
    update(i, { status: 'idle', partial: '', elapsedSeconds: 0 })
    if (i.discarded || (!i.mounted && !late)) return false
    const cb = i.cb.current
    if (i.send && cb.onTranscriptAndSend) cb.onTranscriptAndSend(text)
    else cb.onTranscript(text)
    return true
  },
  /** STT failure for the oldest pending take: no transcript, an error toast like the host's. */
  fail(message = 'Transcription failed (synthetic)') {
    const i = V.pending.shift()
    if (!i) throw new Error('VOICE.fail: nothing transcribing')
    V.log.push(['fail', i.id, message])
    update(i, { status: 'idle', partial: '', elapsedSeconds: 0 })
    globalThis.H?.world.notices.push({ kind: 'error', message, source: 'sdk-dictation' })
  }
})
function update(i, patch) {
  Object.assign(i.state, patch)
  if (i.mounted) i.setState({ ...i.state })
}

export const host = {
  state: { profile: V.profile, connectionId: atom('other-window'), focusedSessionOwner: atom({connectionId:'conn-synthetic',profile:'synthetic'}) },
  navigate() {},
  notify: (n) => globalThis.H.world.notices.push(n),
  newChat: (...args) => { V.chat.push(['newChat', args]); return Promise.resolve({ ok: false, reason: 'unsupported' }) },
  composer: {
    setDraft: (...args) => { V.chat.push(['composer.setDraft', args]); return false },
    focus: (...args) => { V.chat.push(['composer.focus', args]) }
  }
}

export function useSurfaceDictation(opts) {
  const cb = useRef(opts)
  cb.current = opts
  const ref = useRef(null)
  if (!ref.current) ref.current = { id: ++V.seq, cb, mounted: false, state: { status: 'idle', elapsedSeconds: 0, partial: '' } }
  const i = ref.current
  const [state, setState] = useState(i.state)
  i.setState = setState
  useEffect(() => {
    i.mounted = true
    V.instances.add(i)
    V.log.push(['mount', i.id, { ...cb.current.owner }])
    return () => {
      i.mounted = false
      V.instances.delete(i)
      if (V.active === i) V.active = null
      V.log.push(['unmount', i.id, i.state.status])
    }
  }, [])
  const stop = (send) => {
    V.log.push([send ? 'stopAndSend' : 'stop', i.id])
    if (i.state.status !== 'recording') return
    if (V.active === i) V.active = null
    i.send = send
    update(i, { status: 'transcribing' })
    V.pending.push(i)
    if (V.auto.length) { const text = V.auto.shift(); setTimeout(() => { if (V.pending.includes(i)) { V.pending.splice(V.pending.indexOf(i), 1); V.pending.unshift(i); V.settle(text) } }, V.autoDelayMs) }
  }
  const dictate = useCallback(() => {
    if (i.state.status === 'idle') {
      V.log.push(['start', i.id, { ...cb.current.owner }])
      i.discarded = false
      V.active = i
      update(i, { status: 'recording', elapsedSeconds: 0, partial: '' })
      try { cb.current.focusInput?.(); V.log.push(['focusInput', i.id]) } catch (e) { V.log.push(['focusInput', i.id, String(e)]) }
    } else if (i.state.status === 'recording') stop(false)
    else V.log.push(['dictate-ignored', i.id, i.state.status])
  }, [])
  const stopAndSend = useCallback(() => stop(true), [])
  const cancel = useCallback(() => {
    V.log.push(['cancel', i.id, i.state.status])
    i.discarded = true
    if (V.active === i) V.active = null
    const at = V.pending.indexOf(i)
    if (at >= 0) V.pending.splice(at, 1)
    update(i, { status: 'idle', partial: '', elapsedSeconds: 0 })
  }, [])
  const activity = { elapsedSeconds: state.elapsedSeconds, levelStore: V.level, partial: state.partial, status: state.status }
  return { activity, cancel, dictate, status: state.status, stopAndSend }
}
V.focused = host.state.focusedSessionOwner
V.hook = useSurfaceDictation
globalThis.__HERMES_PLUGIN_SDK__ = { useSurfaceDictation }
export function DictationStrip() { return jsx('div', { className: 'sdk-dictation-strip', 'data-synthetic': '' }) }

export function Button({ children, onClick, disabled, title }) { return jsx('button', { type: 'button', children, onClick, disabled, title }) }
export function Codicon({ name }) { return jsx('span', { className: 'codicon', 'aria-hidden': true, title: name }) }
export function GlyphSpinner() { return jsx('span', { children: 'Loading…' }) }
export function ErrorState({ title, description }) { return jsx('div', { role: 'alert', children: `${title}: ${description}` }) }
