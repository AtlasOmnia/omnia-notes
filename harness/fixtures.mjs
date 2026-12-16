// Synthetic data only. No filesystem/data-store access; SDK REST is the boundary.
export const NOW = Date.UTC(2026, 11, 1, 17)
const H = 3600, D = 86400, t = NOW / 1000
export const SORT_KEY = 'note-list-sort'
export function createWorld() {
  const notes = [
    { id: 'p1', title: 'Pinned older creation', pinned: true, created_at: t - 40 * D, updated_at: t - H },
    { id: 'p2', title: 'Pinned newer creation', pinned: true, created_at: t - 3 * D, updated_at: t - 2 * H },
    { id: 'a', title: 'Alpha revised today', created_at: t - 40 * D, updated_at: t - 5 * 60 },
    { id: 'b', title: 'Beta created today', created_at: t - 2 * H, updated_at: t - 2 * H },
    { id: 'c', title: 'Project only', folder_id: 'proj', tags: ['project'], created_at: t - 2 * D, updated_at: t - 2 * D },
    { id: 'd', title: 'Deleted pinned note', pinned: true, deleted_at: t, created_at: t - D, updated_at: t }
  ].map((n) => ({ folder_id: 'notes', snippet: 'Synthetic fixture', tags: ['demo'], rev: 1, attachments: 0, html: `<h1>${n.title}</h1><div>Editor content stays mounted.</div>`, ...n }))
  const ref = { id: 'r1', kind: 'inbox_report', folder_id: 'notes', created_at: t - D, updated_at: t - H, rev: 1, phase: 'active', annotation: { text: '', rev: 0 }, ref: { inbox_profile_id: 'synthetic', item_id: 'synthetic-report', content_digest: 'a'.repeat(64) } }
  const data = {
    folders: [{ id: 'notes', name: 'Notes', builtin: true }, { id: 'proj', name: 'Project', parent_id: null }],
    notes,
    smart_folders: [{ id: 'demo', name: 'Demo notes', rules: { tags: ['demo'] } }],
    report_refs: [ref], report_refs_restricted: [], lock_configured: false
  }
  const calls = [], writes = [], notices = [], prefWrites = [], store = new Map()
  const copy = (v) => JSON.parse(JSON.stringify(v))
  const rest = async (path, options = {}) => {
    calls.push({ path, ...copy(options) })
    if (options.method && options.method !== 'GET') { writes.push({ path, ...options }); throw new Error('Harness refuses backend mutations') }
    const url = new URL(path, 'http://synthetic.local')
    if (url.pathname === '/health') return { version: '0.2.3', features: { report_refs: 2, typed_search: 1, search_filters: 1 }, inbox_bridge: { status: 'ready' } }
    if (url.pathname === '/state') return copy(data)
    if (url.pathname === '/report-refs/summaries') return { summaries: [{ id: 'r1', available: true, subject: 'Kept synthetic report', accepted_at: '1800000000000000000', sender_profile_name: 'Demo sender' }] }
    if (url.pathname === '/attachments') return { attachments: [] }
    if (url.pathname === '/search') {
      const q = url.searchParams.get('q').toLowerCase(), folder = url.searchParams.get('folder_id'), sender = url.searchParams.get('source')
      const ids = sender ? [] : notes.filter((n) => !n.deleted_at && (!folder || n.folder_id === folder) && n.title.toLowerCase().includes(q)).map((n) => n.id)
      const report = !folder || folder === 'notes' ? [{ type: 'report_ref', id: 'r1' }] : []
      return { ids, results: [...ids.map((id) => ({ type: 'note', id })), ...report], report_search: { status: 'ok', stores: [] } }
    }
    const n = notes.find((n) => url.pathname === `/notes/${n.id}`)
    if (n) return copy(n)
    if (url.pathname === '/report-refs/r1/report') return { ref: copy(ref), report: { title: 'Kept synthetic report', subject: 'Kept synthetic report', body: '# Synthetic report\n\nNo live data.', content_digest: ref.ref.content_digest, accepted_at: '1800000000000000000', attachments: [], state: { revision: 1 } }, render: { format: 'markdown', trust: 'untrusted_report_body', html: false } }
    throw new Error(`Unexpected harness request: ${path}`)
  }
  const storage = { get: (key, fallback) => store.has(key) ? store.get(key) : fallback, set: (key, value) => { prefWrites.push([key, value]); store.set(key, value) } }
  return { data, calls, writes, notices, prefWrites, store, storage, rest }
}
