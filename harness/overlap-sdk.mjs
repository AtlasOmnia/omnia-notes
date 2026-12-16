// Desktop SDK boundary only; the plugin and React components run unchanged.
import { jsx } from 'react/jsx-runtime'
export { useQuery, useQueryClient } from '@tanstack/react-query'
export const ROUTES_AREA = 'routes', SIDEBAR_NAV_AREA = 'nav', PALETTE_AREA = 'palette'
export const host = {
  state: { profile: { get: () => window.prof, listen: fn => {window.ls.add(fn); return ()=>window.ls.delete(fn)} } },
  navigate() {}, notify: (n) => window.H.world.notices.push(n)
}
export function Button({ children, onClick, disabled, title }) { return jsx('button', { type: 'button', children, onClick, disabled, title }) }
export function Codicon({ name }) { return jsx('span', { className: 'codicon', 'aria-hidden': true, title: name }) }
export function GlyphSpinner() { return jsx('span', { children: 'Loading…' }) }
export function ErrorState({ title, description }) { return jsx('div', { role: 'alert', children: `${title}: ${description}` }) }