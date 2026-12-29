// browser-sdk.mjs plus real icon glyphs and a replaceable host, for dropdown-browser.mjs and
// full-browser.mjs. Synthetic only: no chat, provider or microphone is ever reached.
import { jsx } from 'react/jsx-runtime'
import { host as base } from './browser-sdk.mjs'
export * from './browser-sdk.mjs'
export const host = { ...base, state: { profile: { get: () => 'default', listen: () => () => {} } } }
export function Codicon({ name }) { return jsx('span', { className: `codicon codicon-${name}`, 'aria-hidden': true, title: name }) }
