// voice-sdk.mjs (scriptable dictation) plus real icon glyphs and a replaceable host, for
// dropdown-browser.mjs and full-browser.mjs. No provider or physical microphone is ever reached.
import { jsx } from 'react/jsx-runtime'
import { host as base } from './voice-sdk.mjs'
export * from './voice-sdk.mjs'
globalThis.VOICE.profile.set('default')
export const host = { ...base }
export function Codicon({ name }) { return jsx('span', { className: `codicon codicon-${name}`, 'aria-hidden': true, title: name }) }
