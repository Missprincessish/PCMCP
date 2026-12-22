// Live data layer: talks to the owner's own PCMCP on this computer (loopback API). The designed UI keeps working
// with its demo data when PCMCP is not running, not paired, or a territory has no real connection.
import { createContext, useCallback, useContext, useEffect, useId, useMemo, useRef, useState } from 'react'
import { PcmcpClient, statusTag } from '@pcmcp-client'
import { systemNotify } from './prefs'
import type { Connection, MetricInfo } from '@pcmcp-client'

// Served by `pcmcp analytics serve` (any port): use the page's own origin. Vite dev server (5173) or an explicit env keeps the old default.
const _loop = ['127.0.0.1', 'localhost', '[::1]'].includes(window.location.hostname) && window.location.port !== '5173'
const API = (import.meta as any).env?.VITE_PCMCP_API || (_loop ? window.location.origin : 'http://127.0.0.1:8765')

// The PCMCP app opens this page with its own already-approved session in the URL fragment (never sent to any server).
// Store it like a normal pairing, then remove it from the address so it is not kept in history.
;(() => {
  const m = /[#&]pcmcp-session=([A-Za-z0-9_-]{20,})(?:&manage=([01]))?/.exec(window.location.hash || '')
  if (!m) return
  try { window.sessionStorage.setItem('pcmcp.session', JSON.stringify({ token: m[1], manage: m[2] === '1', api: window.location.origin })) } catch { /* private mode */ }
  try { history.replaceState(null, '', window.location.pathname + window.location.search) } catch { /* ignore */ }
})()

// The server writes the exact command that starts it (absolute Python path, works in any Terminal) into the page.
export const START_COMMAND = (document.querySelector('meta[name="pcmcp-start"]') as HTMLMetaElement | null)?.content
  || 'pcmcp analytics serve --allow-manage'
export const IN_APP = /PCMCPApp/.test(navigator.userAgent)

export type LiveSample = { connection: string; source: string; metric: string; value: number; unit: string; kind: string; ts: string }
export type LiveStatus = 'checking' | 'offline' | 'error' | 'unpaired' | 'paired'
export type EndpointError = { key: string; section: string; message: string; status: number }

// Which designed territory is backed by which real connector. Territories not listed here have no connector yet.
export const LIVE_MAP: Record<string, { type: string; field?: { key: string; label: string; placeholder: string }; blurb: string }> = {
  system: { type: 'local', blurb: 'This computer: disk, memory, load and PCMCP bot health' },
  files: { type: 'files', field: { key: 'folder', label: 'Folder to watch', placeholder: '/Users/you/Documents' }, blurb: 'A folder you choose: names, sizes and dates only, read-only' },
  developer: { type: 'pypi', field: { key: 'package', label: 'PyPI package name', placeholder: 'pcmcp' }, blurb: 'Public download counts for a PyPI package' },
  github: { type: 'github', field: { key: 'repo', label: 'Repository (owner/name)', placeholder: 'Missprincessish/PCMCP' }, blurb: 'Public repository stats. Traffic needs a token you enter on this computer' },
  youtube: { type: 'youtube', field: { key: 'channel_id', label: 'Channel ID (starts with UC)', placeholder: 'UC...' }, blurb: 'Public channel stats. Needs a YouTube API key you enter on this computer' },
}
// Pages with several possible sources (each its own card). 'csv:ads' = a CSV import marked for that page.
export const MULTI_MAP: Record<string, string[]> = { ai: ['deja'], ads: ['meta_ads', 'instagram', 'tiktok', 'facebook_page', 'threads', 'pinterest', 'mailchimp', 'csv:ads'], business: ['stripe', 'shopify', 'gumroad', 'plausible', 'csv:business'] }
export const NO_CONNECTOR_NOTE: Record<string, string> = {}
const inMulti = (t: string, c: Connection) => (MULTI_MAP[t] || []).some(x => { const [ty, kind] = x.split(':'); return c.type === ty && (!kind || (c.params as any)?.kind === kind) })
export const ALL_TERRITORIES = () => [...Object.keys(LIVE_MAP), ...Object.keys(MULTI_MAP)]
export const connectionsForTerritory = (connections: Connection[], territory: string): Connection[] => {
  if (MULTI_MAP[territory]) return connections.filter(c => inMulti(territory, c))
  const m = LIVE_MAP[territory]
  return m ? connections.filter(c => c.type === m.type) : []
}
export const allTerritoryConnections = (connections: Connection[]): Connection[] => {
  const seen = new Set<string>()
  const out: Connection[] = []
  for (const t of ALL_TERRITORIES()) {
    for (const c of connectionsForTerritory(connections, t)) {
      if (!seen.has(c.id)) { seen.add(c.id); out.push(c) }
    }
  }
  return out
}

const NAMES: Record<string, string> = {
  'disk.free_bytes': 'Disk free', 'disk.used_percent': 'Disk used', 'cpu.load_1m': 'CPU load (1 min)', 'memory.available_bytes': 'Memory available',
  'pcmcp.bots_ops_total': 'Bot operations', 'pcmcp.bots_errors_total': 'Bot errors', 'pcmcp.bots_problem_count': 'Bots flagged',
  'pypi.downloads_daily_with_mirrors': 'Downloads/day (incl. mirrors)', 'pypi.downloads_daily_without_mirrors': 'Downloads/day (excl. mirrors)',
  'posthog.active_installs_daily': 'Active installs/day', 'posthog.returning_installs_daily': 'Returning installs/day', 'posthog.new_installs_daily': 'New installs/day', 'posthog.installs_total': 'Installs ever reported (tests excluded)',
  'github.release_asset_downloads': 'Release file downloads',
  'agents.sessions': 'Sessions, all agents', 'agents.messages': 'Messages, all agents', 'agents.sessions_by_agent': 'Sessions', 'agents.messages_by_agent': 'Messages',
  'agents.sessions_by_project': 'Sessions in project', 'agents.memory_recalls': 'Memory recalls (deja)',
  'ads.spend_daily': 'Ad spend', 'ads.impressions_daily': 'Impressions', 'ads.clicks_daily': 'Clicks', 'ads.reach_daily': 'Reach',
  'facebook.page_followers': 'Page followers', 'facebook.page_likes': 'Page likes', 'threads.followers': 'Threads followers', 'threads.views_30d': 'Views (30 days)', 'threads.likes_30d': 'Likes (30 days)', 'threads.replies_30d': 'Replies (30 days)', 'threads.reposts_30d': 'Reposts (30 days)',
  'pinterest.followers': 'Pinterest followers', 'pinterest.monthly_views': 'Monthly views', 'pinterest.pins': 'Pins', 'web.visitors_daily': 'Visitors', 'web.pageviews_daily': 'Page views', 'email.subscribers': 'Subscribers', 'email.open_rate': 'Open rate',
  'instagram.followers': 'Instagram followers', 'instagram.following': 'Following', 'instagram.posts': 'Posts', 'instagram.recent_likes': 'Likes on latest 25 posts', 'instagram.recent_comments': 'Comments on latest 25 posts',
  'tiktok.followers': 'TikTok followers', 'tiktok.likes_total': 'Total likes', 'tiktok.videos': 'Videos', 'tiktok.recent_views': 'Views on latest 20 videos',
  'sales.revenue_daily': 'Sales', 'sales.orders_daily': 'Charges', 'sales.refunds_daily': 'Refunds',
  'files.count': 'Files', 'files.total_bytes': 'Total size', 'files.changed_24h': 'Files changed in the last 24 h',
}
export const metricLabel = (m: string) => NAMES[m] || (m.startsWith('csv.') ? m.slice(4).replace(/_/g, ' ').replace(/^./, c => c.toUpperCase()) + ' (CSV)' : '') || m.replace(/[._]/g, ' ').replace(/^./, c => c.toUpperCase())
export function formatValue(v: number, unit: string) {
  if (unit === 'bytes') { const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0, x = v; while (x >= 1024 && i < u.length - 1) { x /= 1024; i++ } return `${x.toFixed(i ? 1 : 0)} ${u[i]}` }
  if (unit === 'percent') return `${v.toFixed(1)}%`
  return Number.isInteger(v) ? v.toLocaleString() : v.toFixed(2)
}
export const ago = (iso?: string | null) => { if (!iso) return 'never'; const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000); return s < 90 ? 'just now' : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 129600 ? `${Math.round(s / 3600)} hr ago` : `${Math.round(s / 86400)} days ago` }

type Live = {
  client: PcmcpClient; status: LiveStatus; errorText: string; failedEndpoints: EndpointError[]; serverVersion: string; manage: boolean; connections: Connection[]; latest: LiveSample[]; changes: any[]; privacy: any | null
  notifications: any[]; rules: any[]; tracked: Record<string, number>; game: any; setGame: (g: any) => void
  pair: () => Promise<void>; unpair: () => void; refresh: (opts?: { force?: boolean }) => Promise<void>
  connectionFor: (territory: string) => Connection | undefined
  liveCount: number
  liveFor: (territory: string) => boolean
  setReporting: (c: 'on' | 'off') => Promise<void>
  metricsFor: (territory: string) => { label: string; value: string; stale: boolean }[] | null
}
const Ctx = createContext<Live | null>(null)
export const useLive = () => { const c = useContext(Ctx); if (!c) throw new Error('LiveProvider missing'); return c }

export function LiveProvider({ children }: { children: React.ReactNode }) {
  const client = useMemo(() => new PcmcpClient({ api: API, storage: window.sessionStorage }), [])
  const [status, setStatus] = useState<LiveStatus>('checking')
  const [errorText, setErrorText] = useState('')
  const [failedEndpoints, setFailedEndpoints] = useState<EndpointError[]>([])
  const [serverVersion, setServerVersion] = useState('')
  const [manage, setManage] = useState(client.manage)
  const [connections, setConnections] = useState<Connection[]>([])
  const [latest, setLatest] = useState<LiveSample[]>([])
  const [changes, setChanges] = useState<any[]>([])
  const [privacy, setPrivacy] = useState<any | null>(null)
  const [totals, setTotals] = useState<any[]>([])
  const [notifications, setNotifications] = useState<any[]>([])
  const [game, setGame] = useState<any>(null)
  const [rules, setRules] = useState<any[]>([])
  const [tracked, setTracked] = useState<Record<string, number>>({})
  const activeCtrl = useRef<AbortController | null>(null)
  const reqGen = useRef(0)

  const clearLiveState = useCallback(() => {
    setConnections([]); setLatest([]); setChanges([]); setPrivacy(null); setTotals([])
    setNotifications([]); setRules([]); setGame(null); setTracked({}); setFailedEndpoints([])
  }, [])

  const refresh = useCallback(async (opts?: { force?: boolean }) => {
    if (activeCtrl.current) {
      if (opts?.force) activeCtrl.current.abort()
      else return
    }
    const gen = ++reqGen.current
    const ctrl = new AbortController()
    activeCtrl.current = ctrl
    const { signal } = ctrl
    const stale = () => gen !== reqGen.current || signal.aborted

    try {
      const h = await client.health({ signal })
      if (stale()) return
      if (h?.pcmcp) setServerVersion(h.pcmcp)
      if (!client.paired) {
        const up = h ? true : await client.available({ signal })
        if (stale()) return
        clearLiveState()
        if (!up) {
          setStatus('offline')
          setErrorText('')
        } else if (!h && client.lastHealthStatus >= 400 && client.lastHealthStatus !== 401) {
          setStatus('error')
          setErrorText(`HTTP ${client.lastHealthStatus}`)
        } else {
          setStatus('unpaired')
          setErrorText('')
        }
        return
      }

      const defs = [
        { key: 'connections', section: 'Connections', run: () => client.connections({ signal }) },
        { key: 'summary', section: 'Summary', run: () => client.summary(undefined, { signal }) as Promise<any> },
        { key: 'changes', section: 'Changes', run: () => client.changes({ limit: 20, signal }) },
        { key: 'privacy', section: 'Privacy', run: () => client.privacy({ signal }) },
        { key: 'downloads', section: 'Downloads', run: () => client.downloadsTotal({ signal }) },
        { key: 'notifications', section: 'Alerts', run: () => client.notifications(20, { signal }) },
        { key: 'rules', section: 'Rules', run: () => client.rules({ signal }) },
        { key: 'game', section: 'Game', run: () => client.game({ signal }) },
      ] as const

      const settled = await Promise.allSettled(defs.map(d => d.run()))
      if (stale()) return

      const errors: EndpointError[] = []
      const okValues: Record<string, any> = {}
      let has401 = false
      let anySucceeded = false

      settled.forEach((res, i) => {
        const def = defs[i]
        if (res.status === 'fulfilled') {
          anySucceeded = true
          okValues[def.key] = res.value
        } else {
          const reason: any = res.reason
          const st = typeof reason?.status === 'number' ? reason.status : 0
          if (st === 401) has401 = true
          errors.push({
            key: def.key,
            section: def.section,
            status: st,
            message: String(reason?.message || reason || 'request failed'),
          })
        }
      })

      if (has401) {
        client.unpair()
        clearLiveState()
        setManage(false)
        setStatus('unpaired')
        setErrorText('')
        return
      }

      if (!anySucceeded) {
        const allNetwork = errors.every(e => e.status === 0)
        if (allNetwork) {
          const up = await client.available({ signal })
          if (stale()) return
          clearLiveState()
          setStatus(up ? 'error' : 'offline')
          setErrorText('it did not answer this page in time. Try Check again.')
        } else {
          const firstHttp = errors.find(e => e.status > 0)
          clearLiveState()
          setStatus('error')
          setErrorText(firstHttp?.message || 'unknown error')
        }
        return
      }

      // Partial or full success: update each healthy slice independently, clear failed slices so stale values are never shown as LIVE.
      if ('connections' in okValues) setConnections(okValues.connections?.connections || [])
      else { setConnections([]); setTracked({}) }
      if ('summary' in okValues) setLatest(okValues.summary?.latest || [])
      else setLatest([])
      if ('changes' in okValues) setChanges(okValues.changes?.changes || [])
      else setChanges([])
      if ('privacy' in okValues) setPrivacy(okValues.privacy ?? null)
      else setPrivacy(null)
      if ('downloads' in okValues) setTotals(okValues.downloads?.totals || [])
      else setTotals([])
      if ('notifications' in okValues) setNotifications(okValues.notifications?.notifications || [])
      else setNotifications([])
      if ('rules' in okValues) setRules(okValues.rules?.rules || [])
      else setRules([])
      if ('game' in okValues) setGame(okValues.game || null)
      else setGame(null)

      setManage(client.manage)
      setStatus('paired')
      setErrorText('')
      setFailedEndpoints(errors)

      // Critical signals: tell the owner once about each NEW alert (ids remembered on this computer).
      if ('notifications' in okValues) {
        const nt = okValues.notifications
        try {
          const seen: string[] = JSON.parse(localStorage.getItem('pcmcp-notified') || 'null') ?? null
          const ids = (nt?.notifications || []).map((n: any) => n.id)
          if (seen === null) localStorage.setItem('pcmcp-notified', JSON.stringify(ids))   // first run: don't replay history
          else { const fresh = (nt?.notifications || []).filter((n: any) => !seen.includes(n.id)); fresh.slice(0, 4).forEach((n: any) => systemNotify('PCMCP: ' + n.title, String(n.detail || ''))); if (fresh.length > 4) systemNotify('PCMCP', `${fresh.length - 4} more alerts: open the dashboard to see them all`); if (fresh.length) localStorage.setItem('pcmcp-notified', JSON.stringify([...seen, ...fresh.map((n: any) => n.id)].slice(-500))) }
        } catch { /* storage unavailable */ }
      }

      if ('connections' in okValues) {
        const tk: Record<string, number> = {}
        await Promise.all(((okValues.connections?.connections || []) as Connection[]).filter(x => x.type === 'files').map(async x => { try { tk[x.id] = (await client.states(x.id, { signal })).tracked } catch { /* keep unknown */ } }))
        if (!stale()) setTracked(tk)
      }
    } catch (e: any) {
      if (stale()) return
      if (e && e.status === 401) { client.unpair(); clearLiveState(); setManage(false); setStatus('unpaired'); setErrorText('') }
      else if (e && e.status === 0) {
        const up = await client.available({ signal })
        if (stale()) return
        clearLiveState()
        setStatus(up ? 'error' : 'offline')
        setErrorText('it did not answer this page in time. Try Check again.')
      } else { clearLiveState(); setStatus('error'); setErrorText(String(e?.message || e)) }
    } finally {
      if (activeCtrl.current === ctrl) activeCtrl.current = null
    }
  }, [client, clearLiveState])

  useEffect(() => {
    refresh(); const t = window.setInterval(() => refresh(), 20000)
    const again = () => { if (document.visibilityState !== 'hidden') refresh() }   // coming back to the tab re-checks right away
    window.addEventListener('focus', again); document.addEventListener('visibilitychange', again)
    return () => {
      window.clearInterval(t); window.removeEventListener('focus', again); document.removeEventListener('visibilitychange', again)
      reqGen.current++; activeCtrl.current?.abort(); activeCtrl.current = null
    }
  }, [refresh])

  const pair = useCallback(async () => { const r = await client.pair(); setManage(r.manage); await refresh({ force: true }) }, [client, refresh])
  const setReporting = useCallback(async (choice: 'on' | 'off') => { await client.setReporting(choice); await refresh({ force: true }) }, [client, refresh])
  const unpair = useCallback(() => { reqGen.current++; activeCtrl.current?.abort(); activeCtrl.current = null; client.unpair(); clearLiveState(); setManage(false); setStatus('unpaired'); setErrorText('') }, [client, clearLiveState])
  const fresh = status === 'paired'      // nothing from PCMCP is shown as live unless the source answered and we are paired
  const gConnections = fresh ? connections : []
  const gLatest = fresh ? latest : []
  const connectionFor = useCallback((t: string) => { const m = LIVE_MAP[t]; if (MULTI_MAP[t]) { const all = gConnections.filter(c => inMulti(t, c)); return all.find(c => ['ok', 'partial'].includes(statusTag(c))) || all[0] } return m ? (gConnections.filter(c => c.type === m.type).find(c => ['ok', 'partial'].includes(statusTag(c))) || gConnections.find(c => c.type === m.type)) : undefined }, [gConnections])
  const isFresh = (c: Connection) => { const g = statusTag(c); return g === 'ok' || g === 'partial' }
  const liveFor = useCallback((t: string) => { const c = connectionFor(t); return !!c && isFresh(c) }, [connectionFor])
  const metricsFor = useCallback((t: string) => {
    const c = connectionFor(t); if (!c) return null
    const stale = !isFresh(c)
    const rows = gLatest.filter(s => s.connection === c.id && c.metrics.includes(s.metric))
    const out = rows.map(s => ({ label: metricLabel(s.metric) + ((s as any).dims?.day ? ` · ${(s as any).dims.day.slice(5)}` : ''), value: formatValue(s.value, s.unit), stale }))
    if (c.type === 'files' && !out.length) {   // a folder watch records states, not metric samples: show what it really tracks
      const n = tracked[c.id]
      return [{ label: 'Items watched in the folder', value: n == null ? 'Unknown' : String(n), stale },
              { label: 'File changes', value: 'In the change feed below', stale: false }]
    }
    if (t === 'developer') {   // glanceable core first: total downloads, daily use, returning use. Optional breakdowns follow.
      const day = (x: any) => (x?.dims?.day ? ` · ${x.dims.day.slice(5)}` : '')
      const tl = (fresh ? totals : []).filter((x: any) => x.source === 'pypistats').map((x: any) => ({
        incl: !x.metric.includes('without'),
        label: `Total downloads ${x.metric.includes('without') ? '(excl. mirrors)' : '(incl. mirrors)'} · since ${String(x.since).slice(5)} · saved through ${String(x.saved_through).slice(5)}${x.missing_days.length ? ` · ${x.missing_days.length} day(s) missing` : ''}`,
        value: Number(x.total).toLocaleString('en-US'), stale: !isFresh(c) }))
      const gh = (fresh ? totals : []).filter((x: any) => x.source === 'github_release_assets').map((x: any) => ({
        label: `GitHub release-asset downloads (separate source) · as of ${String(x.saved_through).slice(5)}`, value: Number(x.total).toLocaleString('en-US'), stale: false }))
      const ph = gConnections.find(x => x.type === 'posthog')
      const usage = (n: string) => {
        const rows = ph && isFresh(ph) ? gLatest.filter((x: any) => x.connection === ph.id && x.metric === n).sort((a: any, b: any) => String(a.dims?.day).localeCompare(String(b.dims?.day))) : []
        const fmt = (x: any) => ({ label: metricLabel(n) + day(x), value: formatValue(x.value, x.unit), stale: false })
        return rows.length ? { latest: fmt(rows[rows.length - 1]), older: rows.slice(0, -1).reverse().map(fmt) }
          : { latest: { label: metricLabel(n), value: 'Not connected', stale: true }, older: [] as any[] }
      }
      const act = usage('posthog.active_installs_daily'), ret = usage('posthog.returning_installs_daily')
      const totalInst = ph && isFresh(ph) ? gLatest.find((x: any) => x.connection === ph.id && x.metric === 'posthog.installs_total') : undefined
      const core = [...tl.filter((x: any) => x.incl), ...(totalInst ? [{ label: metricLabel('posthog.installs_total'), value: formatValue(totalInst.value, totalInst.unit), stale: false }] : []), act.latest, ret.latest]
      return [...core, ...tl.filter((x: any) => !x.incl), ...gh, ...act.older, ...ret.older, ...out].map(({ label, value, stale }: any) => ({ label, value, stale }))
    }
    return out
  }, [connectionFor, gLatest, totals, fresh, tracked])
  const liveCount = useMemo(() => ALL_TERRITORIES().filter(t => liveFor(t)).length, [liveFor])
  const value: Live = { client, status, errorText, failedEndpoints: fresh ? failedEndpoints : [], serverVersion, manage, connections: gConnections, latest: gLatest, changes: fresh ? changes : [], privacy: fresh ? privacy : null, notifications: fresh ? notifications : [], rules: fresh ? rules : [], game: fresh ? game : null, setGame, tracked, pair, unpair, refresh, setReporting, connectionFor, liveCount, liveFor, metricsFor }
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

// ---- small UI pieces, using the app's existing classes -------------------------------------------------------------

export function LiveStatusBar({ openModal, notify }: { openModal: (m: any) => void; notify: (s: string) => void }) {
  const L = useLive()
  const msg = L.status === 'paired' ? `PCMCP ${L.serverVersion} on this computer: connected${L.manage ? ', can add and change connections' : ', read-only'}`
    : L.status === 'unpaired' ? `PCMCP ${L.serverVersion} is running on this computer, but this page is not allowed in yet`
    : L.status === 'error' ? `PCMCP is running, but it answered with an error: ${L.errorText || 'unknown error'}`
    : L.status === 'offline' ? 'PCMCP is not running on this computer, so nothing here can be read'
    : 'Looking for PCMCP on this computer…'
  const doPair = async () => { try { await L.pair(); notify('Paired with PCMCP on this computer') } catch (e: any) { notify(e.message || 'Pairing did not finish') } }
  const partialCount = L.status === 'paired' ? L.failedEndpoints.length : 0
  const partialNames = L.failedEndpoints.map(e => e.section).join(', ')
  const partialMsg = partialCount > 0 ? `PCMCP is running. ${partialCount} ${partialCount === 1 ? 'part' : 'parts'} did not load: ${partialNames}. Try again.` : ''
  return <div className="custom-connection live-status-bar" data-live-status={L.status}>
    <div><span>LIVE DATA · YOUR PCMCP</span><p style={{ margin: '4px 0 0' }}>{msg}</p>
      {L.status === 'offline' && <StartHelp notify={notify} />}</div>
    <div className="live-status-actions">
      {L.status === 'unpaired' && <button className="primary-button" onClick={doPair}>Pair with PCMCP</button>}
      {L.status === 'error' && <button className="secondary-button" onClick={() => L.refresh({ force: true })}>Check again</button>}
      {L.status === 'paired' && !L.manage && <button className="secondary-button" onClick={doPair}>Allow adding connections</button>}
      {L.status === 'paired' && <button className="secondary-button" onClick={() => { L.unpair(); notify('Disconnected from PCMCP. Your data stays on your computer.') }}>Unpair</button>}
      {L.status === 'offline' && <button className="secondary-button" onClick={() => L.refresh({ force: true })}>Check again</button>}
    </div>
    {partialCount > 0 && <div className="live-partial-alert" role="status" data-live-partial-error={partialNames}>
      <div className="live-partial-copy">
        <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" /><line x1="12" y1="9" x2="12" y2="13" /><line x1="12" y1="17" x2="12.01" y2="17" /></svg>
        <p>{partialMsg}</p>
      </div>
      <button type="button" className="secondary-button live-partial-retry" onClick={() => L.refresh({ force: true })}>Check again</button>
    </div>}
  </div>
}

export function StartHelp({ notify }: { notify: (s: string) => void }) {
  const copy = async () => { try { await navigator.clipboard.writeText(START_COMMAND); notify('Copied. Paste it into Terminal and press Return.') } catch { notify('Select the command and copy it.') } }
  return <div data-start-help style={{ display: 'grid', gap: 6, marginTop: 6 }}>
    <small style={{ opacity: .85 }}>Easiest: open the <b>PCMCP</b> app from your Applications folder or Dock. Or paste this into Terminal (works from any folder):</small>
    <code style={{ userSelect: 'all', fontSize: 12, padding: '6px 8px', background: 'rgba(255,255,255,.06)', borderRadius: 6, wordBreak: 'break-all' }}>{START_COMMAND}</code>
    <div><button className="secondary-button" onClick={copy}>Copy command</button></div></div>
}

export function LiveCardBlock({ territory, name, openModal, notify, showBlurb = true }: { territory: string; name: string; openModal: (m: any) => void; notify: (s: string) => void; showBlurb?: boolean }) {
  const L = useLive()
  const map = LIVE_MAP[territory]
  const conn = L.connectionFor(territory)
  if (!map) { const n = L.connections.filter(c => inMulti(territory, c)).length
    return <div data-live-card={territory}><div className="permission-row"><span>{n ? `${n} source${n === 1 ? '' : 's'} connected on this page` : 'Several sources can feed this page. Open it to connect one.'}</span></div>
      <div className="connection-actions"><button onClick={() => window.dispatchEvent(new CustomEvent('pcmcp-territory', { detail: territory }))}>Open {name}</button></div></div> }
  if (conn) {
    const tag = statusTag(conn)
    const storedRows = L.latest.filter((r: any) => r.connection === conn.id && conn.metrics.includes(r.metric))
    return <div data-live-card={territory} data-live-state={tag}>
      <div className="permission-row"><span><b style={{ color: tag === 'ok' || tag === 'partial' ? '#8cff66' : '#f3b95f' }}>{tag === 'ok' || tag === 'partial' ? 'LIVE' : tag === 'pending' ? 'SET UP' : tag === 'paused' ? 'PAUSED' : 'LAST KNOWN'}</b> · {conn.metrics.length} metric{conn.metrics.length === 1 ? '' : 's'} selected · {conn.type === 'files' ? `${L.tracked[conn.id] ?? 'unknown number of'} items watched (states, not metric values)` : `${storedRows.length} value${storedRows.length === 1 ? '' : 's'} stored for ${new Set(storedRows.map((r: any) => r.metric)).size} of them`} · {tag === 'ok' ? 'reading fine' : tag === 'partial' ? 'partly read, see Read now' : tag === 'pending' ? 'not read yet' : tag === 'paused' ? 'paused: kept, never read' : tag === 'skipped' ? 'needs a key' : tag === 'error' ? 'last read failed' : tag}</span><small>Last read {ago(conn.last_collected)}</small></div>
      {tag === 'pending' && <p className="real-note" data-live-hint>Not LIVE yet. Press <b>Choose metrics</b>, pick what to track, then press <b>Save choices and read now</b> (or press <b>Read now</b> here).</p>}
      <div className="connection-actions">
        <button onClick={() => openModal({ live: true, eyebrow: 'LIVE CONNECTION · YOUR PCMCP', title: `${name}: choose metrics`, content: <AddLive territory={territory} existing={conn} close={() => openModal(null)} notify={notify} /> })}>Choose metrics</button>
        {L.manage && <button data-live-action="pause" onClick={async () => { try { await L.client.setEnabled(conn.id, !conn.enabled); await L.refresh(); notify(conn.enabled ? `${name} paused. Its settings and stored history stay on this computer; nothing is read while paused.` : `${name} resumed.`) } catch (e: any) { notify(e.message) } }}>{conn.enabled ? 'Pause' : 'Resume'}</button>}
        <button onClick={async () => { try { const r = await L.client.collect(conn.id); await L.refresh(); notify(r.results[0] ? `${name}: ${r.results[0].status}${r.results[0].detail ? ', ' + r.results[0].detail : ''}` : 'Nothing to read') } catch (e: any) { notify(e.message) } }}>Read now</button>
        <button className="disconnect" onClick={async () => { try { await L.client.removeConnection(conn.id, false); await L.refresh(); notify(`${name} disconnected. Stored history is kept on this computer.`) } catch (e: any) { notify(e.message) } }}>Disconnect</button>
      </div></div>
  }
  const doOpen = () => openModal({ live: true, eyebrow: 'ADD CONNECTION · YOUR PCMCP', title: `Connect ${name} for real`, content: <AddLive territory={territory} close={() => openModal(null)} notify={notify} /> })
  return <div data-live-card={territory} data-live-state="none">{showBlurb && <div className="permission-row"><span>{map.blurb}</span></div>}
    <div className="connection-actions"><button onClick={doOpen}>Connect real data</button></div></div>
}

export function AddLive({ territory, existing, close, notify }: { territory: string; existing?: Connection; close: () => void; notify: (s: string) => void }) {
  const L = useLive()
  const map = LIVE_MAP[territory]
  const [label, setLabel] = useState(existing?.label || territory)
  const [val, setVal] = useState('')
  const [conn, setConn] = useState<Connection | undefined>(existing)
  const [metrics, setMetrics] = useState<MetricInfo[] | null>(null)
  const [picked, setPicked] = useState<string[]>([])
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [results, setResults] = useState<any[] | null>(null)
  const [needsKey, setNeedsKey] = useState(false)
  const loadMetrics = useCallback(async (c: Connection) => {
    const r = await L.client.availableMetrics(c.id)
    setMetrics(r.metrics); const sel = r.metrics.filter(m => m.selected).map(m => m.name)
    // public metrics by default; metrics that need a key are only pre-selected if the owner already chose them
    setPicked(sel.length ? sel : r.metrics.filter(m => !m.requires_secret).map(m => m.name))
  }, [L.client])
  const hasSecret = !!(conn && L.connections.find(c => c.id === conn.id)?.has_secret)
  const poll = useRef<number | undefined>(undefined)
  useEffect(() => () => window.clearInterval(poll.current), [])
  useEffect(() => { if (existing) loadMetrics(existing).catch(e => setErr(e.message)) }, [])  // eslint-disable-line
  if (!map) return <p>No real connector exists for this territory yet.</p>
  if (L.status !== 'paired') return <div className="evidence-detail" style={{ display: 'block' }}>
    <p>{L.status === 'offline' ? 'PCMCP is not running on this computer. Start it, then try again.' : L.status === 'error' ? `PCMCP answered with an error: ${L.errorText}` : 'Allow this app to talk to your PCMCP first. A small window from your own computer will ask you to approve it.'}</p>
    {L.status === 'offline' ? <StartHelp notify={notify} /> : <p style={{ opacity: .7 }}>Nothing is shared with anyone. PCMCP stays on this computer.</p>}
    {L.status === 'unpaired' && <button className="primary-button" data-live-action="pair" onClick={async () => { try { await L.pair() } catch (e: any) { setErr(e.message) } }}>Pair with PCMCP</button>}
    {err && <p role="alert">{err}</p>}</div>
  if (!L.manage) return <div className="evidence-detail" style={{ display: 'block' }}>
    <p>This app is paired read-only. To add a connection, pair again and tick "Also let it add, change and remove connections". The PCMCP server must also be started with --allow-manage.</p>
    <button className="primary-button" onClick={async () => { try { await L.pair() } catch (e: any) { setErr(e.message) } }}>Pair again</button>{err && <p role="alert">{err}</p>}</div>

  const create = async () => {
    setErr(''); setMsg('')
    try {
      const params: Record<string, unknown> = {}
      if (map.field) { if (!val.trim()) { setErr(`${map.field.label} is required`); return } params[map.field.key] = val.trim() }
      const c = await L.client.addConnection({ type: map.type, label: label.trim() || territory, params })
      setConn(c); setNeedsKey(map.type === 'youtube'); await loadMetrics(c); await L.refresh()
    } catch (e: any) { setErr(e.message) }
  }
  const save = async () => {
    if (!conn) return; setErr(''); setMsg('')
    try {
      await L.client.chooseMetrics(conn.id, picked)
      const r = await L.client.collect(conn.id); setResults(r.results); await L.refresh()
      notify('Live data read from your PCMCP')
    } catch (e: any) { setErr(e.message) }
  }
  const key = async () => { if (!conn) return; try { await L.client.enterKey(conn.id); setMsg('Type the key in the window that opened. It goes to PCMCP on this computer only, never into this app. Metrics that need it unlock here once PCMCP has it.'); window.clearInterval(poll.current); let n = 0; poll.current = window.setInterval(() => { L.refresh(); if (++n > 45) window.clearInterval(poll.current) }, 2000) } catch (e: any) { setErr(e.message) } }
  const auth = map.type === 'github' ? 'optional' : map.type === 'youtube' ? 'required' : null

  return <div data-live-flow={territory} style={{ display: 'grid', gap: 10 }}>
    {!conn && <>
      <p style={{ margin: 0 }}>{map.blurb}. Read-only. You choose what is tracked.</p>
      <label className="custom-connection-field"><span>Name</span><input aria-label="Connection name" value={label} onChange={e => setLabel(e.target.value)} /></label>
      {map.field && <label className="custom-connection-field"><span>{map.field.label}</span><input aria-label={map.field.label} value={val} placeholder={map.field.placeholder} onChange={e => setVal(e.target.value)} /></label>}
      <button className="primary-button" data-live-action="create" onClick={create}>Connect</button></>}
    {conn && <>
      <p style={{ margin: 0 }}><b>{conn.label}</b> is saved. Nothing has been read from it yet. Choose what to track:</p>
      {!metrics && !err && <p>Loading available metrics…</p>}
      {metrics && <div style={{ display: 'grid', gap: 6 }}>{metrics.map(m => <label key={m.name} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', opacity: m.requires_secret && !hasSecret ? .55 : 1 }}><input type="checkbox" disabled={!!m.requires_secret && !hasSecret} checked={picked.includes(m.name)} onChange={e => setPicked(e.target.checked ? [...picked, m.name] : picked.filter(x => x !== m.name))} /><span><b>{metricLabel(m.name)}</b><br /><small style={{ opacity: .7 }}>{String(m.description || '')}{m.requires_secret && !hasSecret ? ' · enter your key below to enable' : ''}</small></span></label>)}</div>}
      {auth && <div><p style={{ margin: '4px 0' }}>{auth === 'required' ? 'This source needs a key.' : 'A token is optional (public stats work without it; traffic needs one).'}</p><button className="secondary-button" onClick={key}>Enter key on this computer</button></div>}
      {metrics && <button className="primary-button" data-live-action="save" disabled={!picked.length} onClick={save}>Save choices and read now</button>}
      {results && <div data-live-results>{results.map((r, i) => <p key={i} style={{ margin: '4px 0' }}><b>{r.status}</b>{r.detail ? `: ${r.detail}` : ''}{typeof r.samples === 'number' ? ` · ${r.samples} values stored` : ''}</p>)}<button className="secondary-button" onClick={close}>Done</button></div>}
    </>}
    {msg && <p>{msg}</p>}{err && <p role="alert" style={{ color: '#ff8a8a' }}>{err}</p>}
    {needsKey && !results && null}
  </div>
}

type HistoryRow = { ts: string; value: number; unit?: string; dims?: Record<string, string> }
type ChartPoint = { ts: string; day?: string; value: number; unit: string; label: string; shortLabel: string }

function rangeDays(range?: string): number {
  if (range === '7 days') return 7
  if (range === '30 days') return 30
  if (range === '90 days') return 90
  if (range === '12 months') return 365
  return 0
}

function groupMeta(dims?: Record<string, string>): { key: string; label: string } {
  if (!dims || typeof dims !== 'object') return { key: '', label: '' }
  const entries = Object.entries(dims)
    .filter(([k, v]) => k !== 'day' && v !== undefined && v !== null && String(v).trim() !== '')
    .sort(([a], [b]) => a.localeCompare(b))
  if (!entries.length) return { key: '', label: '' }
  const key = entries.map(([k, v]) => `${k}=${v}`).join('|')
  const visible = entries.length > 1 ? entries.filter(([k]) => k !== 'window') : entries
  const label = visible.map(([, v]) => String(v)).join(' · ')
  return { key, label }
}

function formatDayShort(day: string): string {
  const t = Date.parse(`${day}T12:00:00Z`)
  if (!Number.isFinite(t)) return day
  return new Date(t).toLocaleDateString('en-US', { month: 'short', day: '2-digit', timeZone: 'UTC' })
}

function formatTsLabel(ts: string, showTime: boolean): string {
  const t = Date.parse(ts)
  if (!Number.isFinite(t)) return ts
  return showTime
    ? new Date(t).toLocaleString('en-US', { month: 'short', day: '2-digit', hour: 'numeric', minute: '2-digit' })
    : new Date(t).toLocaleDateString('en-US', { month: 'short', day: '2-digit' })
}

function buildSeriesGroups(raw: HistoryRow[], range?: string, fallbackUnit = '') {
  const grouped = new Map<string, { key: string; label: string; rows: HistoryRow[] }>()
  for (const r of raw) {
    if (typeof r?.value !== 'number' || !Number.isFinite(r.value)) continue
    const gm = groupMeta(r.dims)
    let bucket = grouped.get(gm.key)
    if (!bucket) { bucket = { key: gm.key, label: gm.label || 'All', rows: [] }; grouped.set(gm.key, bucket) }
    bucket.rows.push(r)
  }

  const days = rangeDays(range)
  const cut = days ? Date.now() - days * 86400000 : 0
  const result: { key: string; label: string; isDaily: boolean; points: ChartPoint[] }[] = []

  for (const g of grouped.values()) {
    const hasDay = g.rows.some(r => typeof r.dims?.day === 'string' && r.dims.day.length >= 10)
    let ordered: HistoryRow[]
    if (hasDay) {
      const byDay = new Map<string, HistoryRow>()
      for (const r of g.rows) {
        const d = r.dims?.day
        if (!d) continue
        const prev = byDay.get(d)
        if (!prev || String(r.ts).localeCompare(String(prev.ts)) >= 0) byDay.set(d, r)
      }
      ordered = [...byDay.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([, r]) => r)
        .filter(r => {
          if (!cut) return true
          const t = Date.parse(`${r.dims!.day}T23:59:59Z`)
          return Number.isFinite(t) ? t >= cut : Date.parse(r.ts) >= cut
        })
    } else {
      ordered = [...g.rows]
        .sort((a, b) => Date.parse(a.ts) - Date.parse(b.ts))
        .filter(r => !cut || Date.parse(r.ts) >= cut)
    }

    const daySet = new Set(ordered.map(r => (r.dims?.day || String(r.ts).slice(0, 10))))
    const showTime = !hasDay && daySet.size < ordered.length
    const points: ChartPoint[] = ordered.map(r => {
      const unit = r.unit || fallbackUnit
      const day = r.dims?.day
      const shortLabel = day ? formatDayShort(day) : formatTsLabel(r.ts, false)
      const label = day ? formatDayShort(day) : formatTsLabel(r.ts, showTime)
      return { ts: r.ts, day, value: r.value, unit, label, shortLabel }
    })
    result.push({ key: g.key, label: g.label, isDaily: hasDay, points })
  }

  result.sort((a, b) => {
    if (b.points.length !== a.points.length) return b.points.length - a.points.length
    const av = a.points[a.points.length - 1]?.value ?? -Infinity
    const bv = b.points[b.points.length - 1]?.value ?? -Infinity
    return bv - av
  })
  return result
}

function formatDelta(curr: number, prev: number | undefined, isDaily: boolean): { text: string; tone: 'up' | 'down' | 'flat' } {
  if (prev === undefined) return { text: 'First reading', tone: 'flat' }
  if (prev === 0) {
    if (curr === 0) return { text: 'No change', tone: 'flat' }
    return { text: curr > 0 ? 'Up from 0' : 'Down from 0', tone: curr > 0 ? 'up' : 'down' }
  }
  const pct = ((curr - prev) / Math.abs(prev)) * 100
  const suffix = isDaily ? 'vs prior day' : 'vs prior'
  if (Math.abs(pct) < 0.05) return { text: `0.0% ${suffix}`, tone: 'flat' }
  return {
    text: `${pct > 0 ? '+' : ''}${pct.toFixed(1)}% ${suffix}`,
    tone: pct > 0 ? 'up' : 'down',
  }
}

export type LiveHistoryProps = {
  territory?: string
  range?: string
  connectionId?: string
  metric?: string
  connections?: Connection[]
  onConnectionChange?: (id: string) => void
  showSourceSelector?: boolean
}

// Same chart classes as the designed performance chart, drawn from real stored history with interactive inspection.
export function LiveHistory({
  territory,
  range,
  connectionId,
  metric: metricProp,
  connections: connectionsProp,
  onConnectionChange,
  showSourceSelector = false,
}: LiveHistoryProps) {
  const L = useLive()
  const gradId = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  const stageRef = useRef<HTMLDivElement | null>(null)

  const sourcePool = useMemo(() => {
    if (connectionsProp && connectionsProp.length) return connectionsProp
    if (territory) {
      const list = connectionsForTerritory(L.connections, territory)
      if (list.length) return list
      const fallback = L.connectionFor(territory)
      return fallback ? [fallback] : []
    }
    if (connectionId) {
      const found = L.connections.find(c => c.id === connectionId)
      return found ? [found] : []
    }
    return []
  }, [connectionsProp, territory, L.connections, L.connectionFor, connectionId])

  const defaultConnId = useMemo(() => {
    if (connectionId && sourcePool.some(c => c.id === connectionId)) return connectionId
    const withData = sourcePool.find(c => L.latest.some(s => s.connection === c.id))
    return withData?.id || sourcePool[0]?.id || ''
  }, [connectionId, sourcePool, L.latest])

  const [selectedConnId, setSelectedConnId] = useState<string>(defaultConnId)
  useEffect(() => {
    if (connectionId && sourcePool.some(c => c.id === connectionId)) {
      setSelectedConnId(connectionId)
    } else if (!sourcePool.some(c => c.id === selectedConnId)) {
      setSelectedConnId(defaultConnId)
    }
  }, [connectionId, sourcePool, selectedConnId, defaultConnId])

  const conn = useMemo(
    () => sourcePool.find(c => c.id === selectedConnId) || L.connections.find(c => c.id === selectedConnId) || sourcePool[0],
    [sourcePool, L.connections, selectedConnId],
  )

  const metricOptions = useMemo(() => {
    if (!conn) return [] as { name: string; unit: string; hasData: boolean; latestValue?: number }[]
    const latestForConn = L.latest.filter(s => s.connection === conn.id)
    const seen = new Set<string>()
    const out: { name: string; unit: string; hasData: boolean; latestValue?: number }[] = []
    for (const m of conn.metrics) {
      const hit = latestForConn.find(s => s.metric === m)
      if (hit && !seen.has(m)) { seen.add(m); out.push({ name: m, unit: hit.unit, hasData: true, latestValue: hit.value }) }
    }
    for (const s of latestForConn) {
      if (!seen.has(s.metric)) { seen.add(s.metric); out.push({ name: s.metric, unit: s.unit, hasData: true, latestValue: s.value }) }
    }
    for (const m of conn.metrics) {
      if (!seen.has(m)) { seen.add(m); out.push({ name: m, unit: '', hasData: false }) }
    }
    return out
  }, [conn, L.latest])

  const defaultMetric = useMemo(() => {
    if (metricProp && metricOptions.some(m => m.name === metricProp)) return metricProp
    return metricOptions.find(m => m.hasData)?.name || metricOptions[0]?.name || ''
  }, [metricProp, metricOptions])

  const [activeMetric, setActiveMetric] = useState<string>(defaultMetric)
  useEffect(() => {
    if (metricProp && metricOptions.some(m => m.name === metricProp)) {
      setActiveMetric(metricProp)
    } else if (!metricOptions.some(m => m.name === activeMetric)) {
      setActiveMetric(defaultMetric)
    }
  }, [conn?.id, metricProp, metricOptions, activeMetric, defaultMetric])

  const activeMetricInfo = metricOptions.find(m => m.name === activeMetric)
  const latestTsKey = useMemo(
    () => L.latest.filter(s => s.connection === conn?.id && s.metric === activeMetric).map(s => s.ts).join(','),
    [L.latest, conn?.id, activeMetric],
  )

  const [rawRows, setRawRows] = useState<HistoryRow[]>([])
  const [loading, setLoading] = useState(false)
  const [selectedGroup, setSelectedGroup] = useState<string>('')
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)
  const [lockedIdx, setLockedIdx] = useState<number | null>(null)
  const [focusIdx, setFocusIdx] = useState<number | null>(null)

  useEffect(() => {
    let on = true
    setHoverIdx(null)
    setLockedIdx(null)
    setFocusIdx(null)
    if (!conn || !activeMetric) { setRawRows([]); setLoading(false); return }
    setLoading(true)
    ;(async () => {
      try {
        const h: any = await L.client.history(conn.id, activeMetric, range ? 500 : 100)
        if (on) setRawRows(Array.isArray(h?.history) ? h.history : [])
      } catch {
        if (on) setRawRows([])
      } finally {
        if (on) setLoading(false)
      }
    })()
    return () => { on = false }
  }, [L.client, conn?.id, activeMetric, latestTsKey, range])

  const groups = useMemo(
    () => buildSeriesGroups(rawRows, range, activeMetricInfo?.unit || ''),
    [rawRows, range, activeMetricInfo?.unit],
  )

  useEffect(() => {
    if (!groups.length) { setSelectedGroup(''); return }
    if (!groups.some(g => g.key === selectedGroup)) setSelectedGroup(groups[0].key)
  }, [groups, selectedGroup])

  const activeSeries = groups.find(g => g.key === selectedGroup) || groups[0]
  const points = activeSeries?.points || []
  const isDaily = !!activeSeries?.isDaily

  useEffect(() => {
    setHoverIdx(null)
    setLockedIdx(null)
    setFocusIdx(null)
  }, [selectedGroup, points.length])

  if (!conn) return null

  const connStatus = statusTag(conn)
  const isConnLive = connStatus === 'ok' || connStatus === 'partial'
  const showSources = showSourceSelector || sourcePool.length > 1
  const showGroups = groups.length > 1
  const unit = points[points.length - 1]?.unit || activeMetricInfo?.unit || ''

  const handleSourceChange = (id: string) => {
    setSelectedConnId(id)
    onConnectionChange?.(id)
  }

  const controls = (showSources || metricOptions.length > 0 || showGroups) ? (
    <div className="live-chart-toolbar" data-live-chart-controls>
      {showSources && (
        <select
          className="live-chart-select"
          aria-label="Pick a source"
          data-chart-source-select
          value={conn.id}
          onChange={e => handleSourceChange(e.target.value)}
        >
          {sourcePool.map(c => (
            <option key={c.id} value={c.id}>{c.label}</option>
          ))}
        </select>
      )}
      {metricOptions.length > 0 && (
        <select
          className="live-chart-select"
          aria-label="Pick a metric"
          data-chart-metric-select
          value={activeMetric}
          onChange={e => setActiveMetric(e.target.value)}
        >
          {metricOptions.map(m => (
            <option key={m.name} value={m.name}>{metricLabel(m.name)}</option>
          ))}
        </select>
      )}
      {showGroups && (
        <select
          className="live-chart-select"
          aria-label="Pick a group"
          data-chart-group-select
          value={activeSeries?.key || ''}
          onChange={e => setSelectedGroup(e.target.value)}
        >
          {groups.map(g => (
            <option key={g.key} value={g.key}>{g.label}</option>
          ))}
        </select>
      )}
    </div>
  ) : null

  if (points.length < 2) {
    const singleVal = points[0] ? formatValue(points[0].value, points[0].unit) : activeMetricInfo?.latestValue != null ? formatValue(activeMetricInfo.latestValue, activeMetricInfo.unit) : ''
    return (
      <div className="performance-chart live-history-chart" data-live-chart data-live-chart-empty>
        {controls}
        <div className="legend">
          <span>
            <i className="green" />
            {activeMetric ? metricLabel(activeMetric) : 'No metric yet'}
            {singleVal ? <b>{singleVal}</b> : null}
          </span>
          <span><i />{isConnLive ? 'LIVE' : 'LAST KNOWN'} · {points.length} {points.length === 1 ? 'reading' : 'readings'}</span>
        </div>
        <p className="live-chart-empty-note" role="status">
          {loading
            ? 'Loading readings…'
            : points.length === 1
              ? 'One reading so far. A line shows up after two readings.'
              : 'No readings yet. Read this source to see a line here.'}
        </p>
      </div>
    )
  }

  const vs = points.map(p => p.value)
  const lo = Math.min(...vs)
  const hi = Math.max(...vs)
  // tiny changes must not look like big swings: never zoom in tighter than 2% of the value
  const span = Math.max(hi - lo, Math.abs(hi) * 0.02, 1e-9)
  const mid = (hi + lo) / 2
  const pts = vs.map((v, i) => [
    i * (600 / (vs.length - 1)),
    Math.max(12, Math.min(168, 90 - ((v - mid) / span) * 100)),
  ] as const)
  const d = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ')

  const activeIdx = lockedIdx !== null ? lockedIdx : (hoverIdx !== null ? hoverIdx : focusIdx)
  const clampedIdx = activeIdx !== null ? Math.max(0, Math.min(points.length - 1, activeIdx)) : null
  const activePoint = clampedIdx !== null ? points[clampedIdx] : null
  const activeCoord = clampedIdx !== null ? pts[clampedIdx] : null
  const delta = clampedIdx !== null ? formatDelta(points[clampedIdx].value, clampedIdx > 0 ? points[clampedIdx - 1].value : undefined, isDaily) : null

  const nearestIndexFromClientX = (clientX: number) => {
    const rect = stageRef.current?.getBoundingClientRect()
    if (!rect || rect.width <= 0) return 0
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width))
    return Math.round(ratio * (points.length - 1))
  }

  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (lockedIdx !== null) return
    setHoverIdx(nearestIndexFromClientX(e.clientX))
  }

  const onPointerLeave = () => {
    setHoverIdx(null)
  }

  const onStageClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const idx = nearestIndexFromClientX(e.clientX)
    setLockedIdx(prev => (prev === idx ? null : idx))
    setHoverIdx(idx)
  }

  const onStageFocus = () => {
    if (lockedIdx === null && hoverIdx === null && focusIdx === null) {
      setFocusIdx(points.length - 1)
    }
  }

  const onStageBlur = () => {
    setFocusIdx(null)
  }

  const onStageKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const cur = clampedIdx ?? (points.length - 1)
    if (e.key === 'ArrowLeft') {
      e.preventDefault()
      const next = Math.max(0, cur - 1)
      setFocusIdx(next)
      if (lockedIdx !== null) setLockedIdx(next)
    } else if (e.key === 'ArrowRight') {
      e.preventDefault()
      const next = Math.min(points.length - 1, cur + 1)
      setFocusIdx(next)
      if (lockedIdx !== null) setLockedIdx(next)
    } else if (e.key === 'Home') {
      e.preventDefault()
      setFocusIdx(0)
      if (lockedIdx !== null) setLockedIdx(0)
    } else if (e.key === 'End') {
      e.preventDefault()
      setFocusIdx(points.length - 1)
      if (lockedIdx !== null) setLockedIdx(points.length - 1)
    } else if (e.key === 'Escape') {
      e.preventDefault()
      setLockedIdx(null)
      setHoverIdx(null)
    }
  }

  const xPct = activeCoord ? (activeCoord[0] / 600) * 100 : 0
  const yPct = activeCoord ? (activeCoord[1] / 180) * 100 : 0
  const tooltipOnLeft = xPct > 58
  const tooltipStyle: React.CSSProperties = tooltipOnLeft
    ? { right: `min(calc(${(100 - xPct).toFixed(2)}% + 12px), calc(100% - 156px))`, top: `clamp(6px, calc(${yPct.toFixed(2)}% - 28px), calc(100% - 76px))` }
    : { left: `min(calc(${xPct.toFixed(2)}% + 12px), calc(100% - 156px))`, top: `clamp(6px, calc(${yPct.toFixed(2)}% - 28px), calc(100% - 76px))` }

  const headerValue = activePoint ? formatValue(activePoint.value, activePoint.unit) : formatValue(vs[vs.length - 1], unit)

  return (
    <div className="performance-chart live-history-chart" data-live-chart>
      {controls}
      <div className="legend">
        <span>
          <i className="green" />
          {metricLabel(activeMetric)}
          {showGroups && activeSeries?.label ? ` (${activeSeries.label})` : ''}
          <b>{headerValue}</b>
        </span>
        <span>
          <i />
          {isConnLive ? 'LIVE' : 'LAST KNOWN'} · {vs.length} readings
        </span>
      </div>
      <div
        ref={stageRef}
        className="live-chart-stage"
        tabIndex={0}
        role="group"
        aria-label={`${metricLabel(activeMetric)} trend chart for ${conn.label}. Use Left and Right arrow keys to inspect readings.`}
        onPointerMove={onPointerMove}
        onPointerLeave={onPointerLeave}
        onClick={onStageClick}
        onFocus={onStageFocus}
        onBlur={onStageBlur}
        onKeyDown={onStageKeyDown}
        data-live-chart-stage
      >
        <svg viewBox="0 0 600 180" preserveAspectRatio="none" aria-hidden="true">
          <defs>
            <linearGradient id={`area-${gradId}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="#94f66e" stopOpacity="0.22" />
              <stop offset="100%" stopColor="#94f66e" stopOpacity="0" />
            </linearGradient>
          </defs>
          <g className="grid-lines">
            <path d="M0 30H600M0 75H600M0 120H600M0 165H600" />
          </g>
          <path className="area" style={{ fill: `url(#area-${gradId})` }} d={`${d} L600 180H0Z`} />
          <path className="main-line" d={d} />
        </svg>
        {activePoint && activeCoord && delta && (
          <>
            <div className="live-chart-crosshair" style={{ left: `${xPct.toFixed(2)}%` }} data-live-chart-crosshair />
            <div className="live-chart-dot" style={{ left: `${xPct.toFixed(2)}%`, top: `${yPct.toFixed(2)}%` }} data-live-chart-dot />
            <div className="live-chart-tooltip" role="status" aria-live="polite" style={tooltipStyle} data-live-chart-tooltip>
              <div className="live-chart-tooltip-head">
                <span>{activePoint.label}</span>
                {lockedIdx !== null && <em className="live-chart-pin">Pinned</em>}
              </div>
              <strong>{formatValue(activePoint.value, activePoint.unit)}</strong>
              <small className={`tone-${delta.tone}`}>{delta.text}</small>
            </div>
          </>
        )}
      </div>
      <div className="axis">
        <span>{points[0].shortLabel}</span>
        <span>{formatValue(lo, unit)} to {formatValue(hi, unit)}</span>
        <span>{points[points.length - 1].shortLabel}</span>
      </div>
    </div>
  )
}

export function LiveActivity({ openModal }: { openModal: (m: any) => void }) {
  const L = useLive()
  if (L.status !== 'paired' || !L.changes.length) return null
  const show = (c: any) => openModal({ live: true, eyebrow: 'LIVE CHANGE · YOUR PCMCP', title: `${c.type}: ${c.entity}`, content: <div className="evidence-detail"><div><span>SOURCE</span><b>{c.source}</b></div><div><span>OBSERVED</span><b>{c.observed_at}</b></div><div><span>BEFORE</span><p>{JSON.stringify(c.previous)}</p></div><div><span>AFTER</span><p>{JSON.stringify(c.current)}</p></div></div> })
  return <section className="activity-section" data-live-activity><div className="activity-title"><div><span>LIVE · FROM YOUR PCMCP</span><h3>Changes it recorded</h3></div></div>
    <div className="activity-table">{L.changes.slice(0, 5).map(c => <div className="activity-row" key={c.event_id}><i className="info" /><div><b>{c.type} · {c.entity}</b><span>{c.source}</span></div><em>LIVE</em><time>{ago(c.observed_at)}</time><button onClick={() => show(c)} aria-label="View change details">›</button></div>)}</div></section>
}

function ReportingHistory() {
  const L = useLive()
  const [rows, setRows] = useState<any[] | null>(null)
  useEffect(() => { let on = true; L.client.reportingHistory(20).then((r: any) => { if (on) setRows(r.history || []) }).catch(() => {}); return () => { on = false } }, [L.client])  // eslint-disable-line
  if (!rows) return null
  return <div data-reporting-history style={{ margin: 0, fontSize: 12, width: '100%' }}><b>What was actually sent{rows.length ? '' : ': nothing yet'}</b>
    {rows.map((r: any, i: number) => <pre key={i} style={{ margin: '6px 0 0', whiteSpace: 'pre-wrap', opacity: .9 }}>{r.at} · {r.result === 'sent' ? 'sent (delivered)' : 'rejected (NOT delivered, never retried)'}{'\n'}{r.event?.event} · install ID {r.event?.distinct_id}{'\n'}{JSON.stringify(r.event?.properties)}</pre>)}</div>
}

export function LivePrivacy() {
  const L = useLive()
  if (L.status !== 'paired' || !L.privacy) return null
  const p = L.privacy
  return <section className="permission-table" data-live-privacy><header><div><span>LIVE · YOUR PCMCP REPORTS</span><h3>What it holds right now</h3></div></header>
    <div style={{ padding: 14, display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: 6 }}>
      <p style={{ margin: 0 }}>{p.local_data.connections} connection(s) and {p.local_data.stored_samples} stored values, kept on {p.local_data.location}.</p>
      <p style={{ margin: 0 }}>Sent to the developers: {p.shared_with_developers.sent ? 'yes, at least one daily report' : 'nothing so far'}. {p.shared_with_developers.note}</p>
      {p.reporting && <><p style={{ margin: 0 }}><b>Usage reporting: {p.reporting.env_off ? 'forced OFF on this computer (DO_NOT_TRACK or PCMCP_TELEMETRY=0)' : p.reporting.active ? (p.reporting.choice == null ? 'ON by default' : 'ON') + (p.reporting.destination_configured ? '' : ', but nothing is sent: this build has no reporting destination yet') : p.reporting.choice === 'off' ? 'OFF' : 'ON by default (starts once the first-run notice has been shown)'}.</b> Last sent day: {p.reporting.last_sent_day || 'none'}.{p.reporting.last_error ? ` Last problem: ${p.reporting.last_error.result} (${p.reporting.last_error.day}).` : ''} Off stops sending; it does not promise deletion at the receiving service.{p.reporting.rejected_days?.length ? ` Days the receiver rejected (not delivered, not retried): ${p.reporting.rejected_days.join(', ')}.` : ''}{!L.manage ? ' This browser was approved for reading only; pair again with change access to switch it.' : ''}</p>
        <p style={{ margin: 0 }} data-first-report>First report: <b>{p.reporting.first_report}</b> (the first observed open of this install ID; an observed open is not proof of a fresh install). Days of use counted on this computer: <b>{(p.reporting.sent_day_count || 0) + (p.reporting.unsent_days || 0)}</b>; days reported to the developers: <b>{p.reporting.sent_day_count || 0}</b>{p.reporting.destination_configured ? '' : ' (nothing is sent in this build)'}.</p>
        <div data-reporting-notice style={{ margin: 0, whiteSpace: 'pre-wrap', fontSize: 12, opacity: .85, width: '100%' }}>{p.reporting.notice}</div>
        <ReportingHistory />
        {p.reporting.next_reports && <div data-next-reports style={{ margin: 0, fontSize: 12, width: '100%' }}><b>Exactly what would be sent next{p.reporting.next_reports.events.length ? '' : ': nothing right now'}</b>
          {p.reporting.next_reports.events.map((e: any, i: number) => <pre key={i} style={{ margin: '6px 0 0', whiteSpace: 'pre-wrap', opacity: .9 }}>{e.event} ({e.when}){'\n'}{JSON.stringify(e.properties, null, 2)}</pre>)}</div>}</>}</div></section>
}

export function WatchRules({ notify }: { notify: (s: string) => void }) {
  const L = useLive()
  const [source, setSource] = useState('*')
  const [comparison, setComparison] = useState('changed')
  const [field, setField] = useState('')
  const [threshold, setThreshold] = useState('')
  const [err, setErr] = useState('')
  if (L.status !== 'paired') return null
  const needsNum = comparison === 'above' || comparison === 'below' || comparison === 'pct_change_gte'
  const add = async () => {
    setErr('')
    const spec: any = { id: `rule-${Date.now().toString(36)}`, source, comparison }
    if (field.trim()) spec.field = field.trim()
    if (needsNum) { const t = Number(threshold); if (!Number.isFinite(t)) { setErr('This condition needs a numeric threshold'); return } spec.threshold = t }
    try { await L.client.addRule(spec); await L.refresh(); notify('Watch rule added. When it fires, it records a receipt and a notification. It never runs actions.') } catch (e: any) { setErr(e.message) }
  }
  return <section className="custom-connection" data-live-rules style={{ display: 'block' }}>
    <span>WATCH RULES · YOUR PCMCP</span>
    <p style={{ margin: '4px 0 8px', opacity: .8 }}>Rules watch your real connections. When a condition fires, PCMCP records a receipt and shows a notification. Rules never change anything and never run actions.</p>
    {L.rules.length ? L.rules.map((r: any) => <div key={r.id} className="permission-row"><span><b>{r.id}</b> · {r.source === '*' ? 'all connections' : r.source} · {r.comparison}{r.field ? ` · ${r.field}` : ''}{r.threshold != null ? ` ${r.threshold}` : ''}</span>{L.manage && <button className="disconnect" onClick={async () => { try { await L.client.removeRule(r.id); await L.refresh(); notify(`Rule ${r.id} removed`) } catch (e: any) { notify(e.message) } }}>Remove</button>}</div>)
      : <p style={{ opacity: .7 }}>No rules yet. The change feed already records every added, changed and removed value without one.</p>}
    {L.manage && <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 8 }}>
      <select aria-label="Rule source" value={source} onChange={e => setSource(e.target.value)}><option value="*">All connections</option>{L.connections.map(c => <option key={c.id} value={c.id}>{c.label} ({c.id})</option>)}</select>
      <select aria-label="Rule condition" value={comparison} onChange={e => setComparison(e.target.value)}><option value="changed">changed</option><option value="added">added</option><option value="removed">removed</option><option value="above">above threshold</option><option value="below">below threshold</option><option value="pct_change_gte">moved by % or more</option></select>
      <input aria-label="Field to watch (optional)" value={field} onChange={e => setField(e.target.value)} placeholder="field, e.g. value" style={{ width: 150 }} />
      {needsNum && <input aria-label="Threshold" value={threshold} onChange={e => setThreshold(e.target.value)} placeholder="threshold" style={{ width: 100 }} />}
      <button className="primary-button" data-live-action="add-rule" onClick={add}>Add rule</button>
    </div>}
    {err && <p role="alert" style={{ color: '#ff8a8a' }}>{err}</p>}
  </section>
}

export function LiveOverviewStrip() {
  const L = useLive()
  if (L.status !== 'paired') return null
  const stored = L.privacy?.local_data?.stored_samples
  const rep = L.privacy?.reporting
  const tiles: [string, string, string][] = [
    ['Connections reading', String(L.liveCount), `${L.connections.length} set up`],
    ...(stored != null ? [['Values stored', String(stored), 'kept on this computer'] as [string, string, string]] : []),
    ['Changes recorded', String(L.changes.length), L.changes.length ? `latest ${ago(L.changes[0]?.observed_at)}` : 'none yet'],
  ]
  if (rep) {
    tiles.push(['Days of use counted', String((rep.sent_day_count || 0) + (rep.unsent_days || 0)), rep.destination_configured ? `${rep.sent_day_count || 0} day(s) reported` : 'kept locally; nothing is sent in this build'])
    tiles.push(['First report', String(rep.first_report || 'not yet'), 'first observed open'])
  }
  return <section className="activity-section" data-live-overview><div className="activity-title"><div><span>LIVE · FROM YOUR PCMCP</span><h3>Your real numbers</h3></div></div>
    <div className="summary-grid">{tiles.map(([label, value, unit]) => <article className="summary-card" key={label}><div className="summary-top"><span>{label}</span><b style={{ color: '#8cff66' }}>LIVE</b></div><div className="summary-value"><strong>{value}</strong><small>{unit}</small></div></article>)}</div></section>
}

export function liveBadge(L: Live) { return L.liveCount > 0 ? `DEMO + ${L.liveCount} LIVE` : 'DEMO DATA' }
