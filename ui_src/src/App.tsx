import { useEffect, useMemo, useState } from 'react'
import { useLive, LiveStatusBar, LiveCardBlock, LiveHistory, LivePrivacy, WatchRules, LiveOverviewStrip, liveBadge, ago } from './pcmcp/live'
import { RealQuestBoard, RealQuestJournal, RealBossBattles, RealGameFeed, RealGameConnections, RealCompanions, RealAchievements, RealTrophyVault, RealTerritoryDetail, RealCharacter, RealGameSetup } from './pcmcp/game-real'

type Mode = 'professional' | 'sidequest'
type TerritoryId = 'system' | 'files' | 'developer' | 'ai' | 'youtube' | 'ads' | 'github' | 'business'
type ProView = 'overview' | 'dashboards' | 'connections' | 'privacy' | 'settings'
type GameView = 'world' | 'journal' | 'bosses' | 'companions' | 'achievements' | 'vault' | 'character' | 'connections' | 'setup'

type Territory = {
  id: TerritoryId
  name: string
  proName: string
  kicker: string
  level: number
  connected: boolean
  accent: string
  metrics: [string, string][]
  position: [number, number]
  building: 'fortress' | 'vault' | 'lab' | 'arena' | 'tower' | 'empire' | 'workshop' | 'city'
  live?: boolean
}

const territories: Territory[] = [
  { id: 'system', name: 'System Fortress', proName: 'System Health', kicker: 'Core stability', level: 12, connected: true, accent: '#7dff4f', metrics: [['CPU load', '42%'], ['Memory', '68%']], position: [49, 16], building: 'fortress' },
  { id: 'files', name: 'File Dungeons', proName: 'Files & Storage', kicker: 'Storage recovery', level: 8, connected: true, accent: '#ffd23f', metrics: [['Used', '724 GB'], ['Recoverable', '4.2 GB']], position: [25, 35], building: 'vault' },
  { id: 'developer', name: 'Developer Guild', proName: 'Development', kicker: 'Build velocity', level: 10, connected: true, accent: '#b85cff', metrics: [['Build rate', '94.2%'], ['Deploys', '28']], position: [72, 34], building: 'lab' },
  { id: 'ai', name: 'AI Companion Arena', proName: 'AI Agents', kicker: 'Agent training', level: 6, connected: true, accent: '#29e7ff', metrics: [['Success', '96.4%'], ['Tokens', '1.2M']], position: [49, 49], building: 'arena' },
  { id: 'youtube', name: 'YouTube Kingdom', proName: 'YouTube', kicker: 'Audience growth', level: 9, connected: true, accent: '#ff2f9b', metrics: [['Views', '284K'], ['Watch time', '18.2K hr']], position: [18, 67], building: 'tower' },
  { id: 'ads', name: 'Advertising Empire', proName: 'Advertising', kicker: 'Campaign efficiency', level: 5, connected: true, accent: '#ff8a1f', metrics: [['ROAS', '3.8x'], ['Spend', '$12.4K']], position: [80, 65], building: 'empire' },
  { id: 'github', name: 'GitHub Workshop', proName: 'GitHub', kicker: 'Project momentum', level: 11, connected: true, accent: '#3b8cff', metrics: [['Stars', '5,284'], ['Contributors', '148']], position: [36, 82], building: 'workshop' },
  { id: 'business', name: 'Business City', proName: 'Business Analytics', kicker: 'Growth milestones', level: 7, connected: false, accent: '#c7d0d9', metrics: [['Revenue', 'Locked'], ['Growth', 'Locked']], position: [65, 83], building: 'city' },
]

type ModalState = { eyebrow?: string; title: string; content: React.ReactNode; wide?: boolean; live?: boolean } | null

function usePersistentState<T>(key: string, initial: T) {
  const [value, setValue] = useState<T>(() => {
    try {
      const stored = localStorage.getItem(key)
      return stored ? JSON.parse(stored) : initial
    } catch { return initial }
  })
  useEffect(() => {
    try { localStorage.setItem(key, JSON.stringify(value)) } catch { /* local demo persistence can be unavailable */ }
  }, [key, value])
  return [value, setValue] as const
}

function downloadDemoFile(name: string, data: unknown) {
  const blob = new Blob([typeof data === 'string' ? data : JSON.stringify(data, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  URL.revokeObjectURL(url)
}

const navIcons: Record<string, string> = {
  grid: 'M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z',
  pulse: 'M3 12h4l2.5-6 5 12 2.5-6H21',
  folder: 'M3 6h7l2 2h9v10H3z',
  code: 'M8 8l-4 4 4 4m8-8 4 4-4 4m-5-10-2 12',
  bot: 'M8 8h8a4 4 0 014 4v6H4v-6a4 4 0 014-4zm4 0V4m-3 9h.01M15 13h.01',
  github: 'M12 3a9 9 0 00-3 17.5c.5.1.7-.2.7-.5v-1.7c-2.8.6-3.4-1.2-3.4-1.2-.5-1.2-1.1-1.5-1.1-1.5-.9-.6.1-.6.1-.6 1 .1 1.5 1 1.5 1 .9 1.5 2.4 1.1 3 .8.1-.7.4-1.1.7-1.4-2.2-.3-4.5-1.1-4.5-4.7 0-1 .4-1.9 1-2.6-.1-.3-.4-1.3.1-2.6 0 0 .8-.3 2.7 1a9.5 9.5 0 014.9 0c1.9-1.3 2.7-1 2.7-1 .5 1.3.2 2.3.1 2.6.6.7 1 1.6 1 2.6 0 3.6-2.3 4.4-4.5 4.7.4.3.7.9.7 1.8V20c0 .3.2.6.7.5A9 9 0 0012 3z',
  play: 'M8 5v14l11-7z',
  target: 'M12 21a9 9 0 100-18 9 9 0 000 18zm0-4a5 5 0 100-10 5 5 0 000 10zm0-3a2 2 0 100-4 2 2 0 000 4z',
  chart: 'M4 19V9m6 10V5m6 14v-7m5 7H3',
  map: 'M4 6l5-2 6 2 5-2v14l-5 2-6-2-5 2zm5-2v14m6-12v14',
  scroll: 'M6 4h12v14H8a2 2 0 01-2-2zm0 12a2 2 0 012-2h10M9 8h6m-6 3h6',
  sword: 'M14 5l5-2-2 5-8 8-3 1 1-3zM6 15l3 3m-5 2l3-3',
  trophy: 'M8 4h8v4a4 4 0 01-8 0zm4 8v5m-4 3h8M8 6H4v2a4 4 0 004 4m8-6h4v2a4 4 0 01-4 4',
  user: 'M12 13a4 4 0 100-8 4 4 0 000 8zm-7 8a7 7 0 0114 0',
  plug: 'M8 3v5m8-5v5M6 8h12v2a6 6 0 01-12 0zM12 16v5',
  shield: 'M12 3l8 3v5c0 5-3.4 8.4-8 10-4.6-1.6-8-5-8-10V6z',
  gear: 'M12 9a3 3 0 100 6 3 3 0 000-6zm8 3l-2.1-1.2.1-2.4-2.4-1.4-2 1.3L12 6l-2-1.3-2 1.3.1 2.4L6 9.6 4 12l2 2.4 2.1 1.2L8 18l2 1.3 2-1.3 2 1.3 2-1.3-.1-2.4L18 14.4z',
  bell: 'M6 17h12l-1.5-2v-4.5a4.5 4.5 0 00-9 0V15zm4 3h4',
  search: 'M11 18a7 7 0 100-14 7 7 0 000 14zm5-2l5 5',
  spark: 'M12 2l1.5 6.5L20 12l-6.5 1.5L12 20l-1.5-6.5L4 12l6.5-3.5z',
  lock: 'M6 10h12v10H6zm3 0V7a3 3 0 016 0v3',
  eye: 'M3 12s3-5 9-5 9 5 9 5-3 5-9 5-9-5-9-5zm9 3a3 3 0 100-6 3 3 0 000 6z',
}

function Icon({ name, size = 18 }: { name: string; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={navIcons[name] || navIcons.grid} /></svg>
}

function Logo() {
  return <img className="official-logo" src="/pcmcp-official-logo.png" alt="PCMCP official logo" />
}

function BrandCopy() {
  return <div className="brand-copy"><strong>PCMCP</strong><span>Your AI’s Deterministic Driver.</span><small>Because somebody has to keep AI between the lines.</small></div>
}

function ModeSwitch({ mode, setMode }: { mode: Mode; setMode: (m: Mode) => void }) {
  return (
    <div className="mode-switch">
      <button className={mode === 'professional' ? 'active' : ''} onClick={() => setMode('professional')}>Professional</button>
      <button className={mode === 'sidequest' ? 'active' : ''} onClick={() => setMode('sidequest')}><Icon name="sword" size={14} /> SideQuest</button>
      <span className={`mode-glider ${mode}`} />
    </div>
  )
}

function Sparkline({ color = '#94f66e', values = [10, 18, 15, 26, 22, 34, 31, 42] }: { color?: string; values?: number[] }) {
  const points = values.map((v, i) => `${i * (100 / (values.length - 1))},${48 - v}`).join(' ')
  return <svg className="sparkline" viewBox="0 0 100 50" preserveAspectRatio="none"><defs><linearGradient id={`g${color.replace('#', '')}`} x1="0" y1="0" x2="0" y2="1"><stop stopColor={color} stopOpacity=".32" /><stop offset="1" stopColor={color} stopOpacity="0" /></linearGradient></defs><path d={`M${points} L100,50 L0,50Z`} fill={`url(#g${color.replace('#', '')})`} /><polyline points={points} fill="none" stroke={color} strokeWidth="2" vectorEffect="non-scaling-stroke" /></svg>
}

function App() {
  const [mode, setMode] = useState<Mode>('professional')
  const [proView, setProView] = useState<ProView>('overview')
  const [gameView, setGameView] = useState<GameView>('world')
  const [selectedTerritory, setSelectedTerritory] = useState<TerritoryId | null>(null)
  const [accepted, setAccepted] = usePersistentState<string[]>('pcmcp-accepted-real-quests', [])
  const [range, setRange] = useState('30 days')
  const [intelOpen, setIntelOpen] = useState(true)
  const [sidebarOpen, setSidebarOpen] = useState(true)
  const [searchOpen, setSearchOpen] = useState(false)
  const [xp, setXp] = usePersistentState('pcmcp-xp-real', 0)   // real XP only: 0 until a real, defined accomplishment awards some
  const [connectedIds, setConnectedIds] = usePersistentState<TerritoryId[]>('pcmcp-connections', territories.map(t => t.id))
  const [feedPaused, setFeedPaused] = usePersistentState('pcmcp-feed-paused', false)
  const [modal, setModal] = useState<ModalState>(null)
  const [notificationOpen, setNotificationOpen] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const [toast, setToast] = useState('')

  const notify = (message: string) => {
    setToast(message)
    window.setTimeout(() => setToast(''), 2600)
  }

  const acceptQuest = (id: string) => {
    if (!accepted.includes(id)) {
      setAccepted([...accepted, id])
      notify('Quest accepted. Progress and any XP come only from real, verified data; accepting awards nothing.')
    }
  }

  const connectTerritory = (id: TerritoryId) => {
    if (!connectedIds.includes(id)) {
      setConnectedIds([...connectedIds, id])
      notify(`${territories.find(t => t.id === id)?.proName} connected in demonstration mode`)
    }
  }

  const disconnectTerritory = (id: TerritoryId) => {
    setConnectedIds(connectedIds.filter(item => item !== id))
    notify(`${territories.find(t => t.id === id)?.proName} disconnected from demo synchronization`)
  }

  return (
    <div className={`app ${mode}`}>
      {mode === 'professional' ? (
        <Professional
          view={proView} setView={setProView} setMode={setMode} range={range} setRange={setRange}
          intelOpen={intelOpen} setIntelOpen={setIntelOpen} sidebarOpen={sidebarOpen}
          setSidebarOpen={setSidebarOpen} searchOpen={searchOpen} setSearchOpen={setSearchOpen}
          notify={notify} selectedTerritory={selectedTerritory} setSelectedTerritory={setSelectedTerritory}
          openModal={setModal} notificationOpen={notificationOpen} setNotificationOpen={setNotificationOpen}
          profileOpen={profileOpen} setProfileOpen={setProfileOpen} connectedIds={connectedIds} connectTerritory={connectTerritory} disconnectTerritory={disconnectTerritory}
        />
      ) : (
        <SideQuest
          view={gameView} setView={setGameView} setMode={setMode}
          selectedTerritory={selectedTerritory} setSelectedTerritory={setSelectedTerritory}
          accepted={accepted} acceptQuest={acceptQuest} xp={xp} notify={notify}
          openModal={setModal} connectedIds={connectedIds} connectTerritory={connectTerritory}
          disconnectTerritory={disconnectTerritory}
          feedPaused={feedPaused} setFeedPaused={setFeedPaused}
          openAnalytics={(id) => { setSelectedTerritory(id); setProView('overview'); setMode('professional') }}
        />
      )}
      {toast && <div className="toast"><Icon name="spark" size={16} />{toast}</div>}
      {modal && <Modal modal={modal} close={() => setModal(null)} />}
    </div>
  )
}

type ProfessionalProps = {
  view: ProView; setView: (v: ProView) => void; setMode: (m: Mode) => void
  range: string; setRange: (v: string) => void; intelOpen: boolean; setIntelOpen: (v: boolean) => void
  sidebarOpen: boolean; setSidebarOpen: (v: boolean) => void; searchOpen: boolean; setSearchOpen: (v: boolean) => void
  notify: (s: string) => void; selectedTerritory: TerritoryId | null; setSelectedTerritory: (v: TerritoryId | null) => void
  openModal: (m: ModalState) => void; notificationOpen: boolean; setNotificationOpen: (v: boolean) => void
  profileOpen: boolean; setProfileOpen: (v: boolean) => void; connectedIds: TerritoryId[]; connectTerritory: (id: TerritoryId) => void
  disconnectTerritory:(id:TerritoryId)=>void
}

function Professional(p: ProfessionalProps) {
  const live = useLive()
  const [activeNav, setActiveNav] = useState('Overview')
  const [expandedWidget, setExpandedWidget] = useState<string | null>(null)
  const [hiddenWidgets, setHiddenWidgets] = useState<string[]>([])
  const [searchQuery, setSearchQuery] = useState('')
  const [seenAt, setSeenAt] = usePersistentState<string>('pcmcp-notif-seen', '')   // unread = real notifications newer than this stored time
  const liveNotes = live.status === 'paired' ? live.notifications : []
  const unread = liveNotes.filter((n: any) => String(n.at) > seenAt).length
  const newest = liveNotes.reduce((m: string, n: any) => (String(n.at) > m ? String(n.at) : m), '')
  const proNav = [
    ['Overview', 'grid'], ['System Health', 'pulse'], ['Files & Storage', 'folder'], ['Development', 'code'],
    ['AI Agents', 'bot'], ['GitHub', 'github'], ['YouTube', 'play'], ['Advertising', 'target'],
    ['Business Analytics', 'chart'], ['Custom Dashboards', 'grid'],
  ]

  const selectNav = (name: string) => {
    if (name === 'Overview') { p.setView('overview'); setActiveNav(name); p.setSelectedTerritory(null); return }
    if (name === 'Custom Dashboards') { p.setView('dashboards'); setActiveNav(name); p.setSelectedTerritory(null); return }
    const territory = territories.find(t => t.proName === name)
    if (territory) {
      setActiveNav(name)
      p.setView('overview')
      p.setSelectedTerritory(territory.id)
      if (!p.connectedIds.includes(territory.id)) p.notify('Showing demo analytics for a disconnected service')
    }
  }

  return (
    <div className={`pro-shell ${!p.sidebarOpen ? 'sidebar-collapsed' : ''} ${!p.intelOpen ? 'intel-collapsed' : ''}`}>
      <header className="pro-topbar">
        <button className="brand" onClick={() => { p.setView('overview'); setActiveNav('Overview') }}><Logo /><BrandCopy /></button>
          <div className="mode-brand-group"><ModeSwitch mode="professional" setMode={p.setMode} /><span className="demo-data-badge">{liveBadge(live)}</span></div>
        <div className="top-actions">
          <div className={`global-search ${p.searchOpen ? 'open' : ''}`}><Icon name="search" size={16} /><input value={searchQuery} onChange={e=>setSearchQuery(e.target.value)} onFocus={() => p.setSearchOpen(true)} onClick={()=>p.setSearchOpen(true)} placeholder="Search analytics, services, actions..." /><kbd>⌘ K</kbd>{p.searchOpen&&<SearchResults query={searchQuery} select={(name)=>{selectNav(name);setSearchQuery('');p.setSearchOpen(false)}} openSystem={(view)=>{p.setView(view);setSearchQuery('');p.setSearchOpen(false)}}/>}</div>
          <select className="date-select" value={p.range} onChange={e => p.setRange(e.target.value)} aria-label="Date range">
            <option>7 days</option><option>30 days</option><option>90 days</option><option>12 months</option>
          </select>
          <div className="sync-status"><i /> {p.connectedIds.length} demo synced</div>
          <div className="top-menu-wrap"><button className={`icon-button ${unread?'has-dot':''}`} onClick={()=>{p.setNotificationOpen(!p.notificationOpen);p.setProfileOpen(false)}} aria-label="Notifications"><Icon name="bell" /></button>{p.notificationOpen&&<NotificationMenu unread={unread} markRead={()=>{ if (newest) setSeenAt(newest) }} openModal={p.openModal}/>}</div>
          <div className="top-menu-wrap"><button className="avatar small" onClick={()=>{p.setProfileOpen(!p.profileOpen);p.setNotificationOpen(false)}}>AR</button>{p.profileOpen&&<ProfileMenu openModal={p.openModal} close={()=>p.setProfileOpen(false)} connectionCount={p.connectedIds.length}/>}</div>
        </div>
      </header>

      <aside className="pro-sidebar">
        <button className="collapse-button" onClick={() => p.setSidebarOpen(!p.sidebarOpen)} aria-label="Collapse sidebar">‹</button>
        <nav>
          <span className="nav-label">COMMAND CENTER</span>
          {proNav.map(([name, icon], index) => {
            const territory = territories.find(t => t.proName === name)
            const disconnected = territory && !p.connectedIds.includes(territory.id)
            return <button key={name} className={`${activeNav === name && !['privacy','settings','connections'].includes(p.view) ? 'active' : ''} ${disconnected ? 'demo-disconnected' : ''} ${index === 9 ? 'nav-spaced' : ''}`} onClick={() => selectNav(name)} title={name}><Icon name={icon} /><span>{name}</span>{disconnected && <small>DEMO</small>}</button>
          })}
          <span className="nav-label lower">SYSTEM</span>
          <button onClick={() => p.setView('connections')} className={p.view === 'connections' ? 'active' : ''}><Icon name="plug" /><span>Add Connection</span><b>+</b></button>
          <button onClick={() => p.setView('privacy')} className={p.view === 'privacy' ? 'active' : ''}><Icon name="shield" /><span>Privacy & Permissions</span></button>
          <button onClick={() => p.setView('settings')} className={p.view === 'settings' ? 'active' : ''}><Icon name="gear" /><span>Settings</span></button>
        </nav>
        <div className="sidebar-usage"><span>DEMO DATA SOURCES</span><strong>{p.connectedIds.length} <em>/ 8</em></strong><div><i style={{ width: `${(p.connectedIds.length/8)*100}%` }} /></div><small>{8-p.connectedIds.length} disconnected</small></div>
      </aside>

      <main className="pro-main">
        {p.view === 'overview' && (
          p.selectedTerritory
            ? <ProTerritoryDetail id={p.selectedTerritory} range={p.range} onBack={() => { p.setSelectedTerritory(null); setActiveNav('Overview') }} notify={p.notify} openModal={p.openModal} />
            : <Overview range={p.range} connectionCount={p.connectedIds.length} expandedWidget={expandedWidget} setExpandedWidget={setExpandedWidget} hiddenWidgets={hiddenWidgets} setHiddenWidgets={setHiddenWidgets} openModal={p.openModal} notify={p.notify} />
        )}
        {p.view === 'dashboards' && <CustomDashboards notify={p.notify}/>}
        {p.view === 'connections' && <ConnectionManager notify={p.notify} openModal={p.openModal} connectedIds={p.connectedIds} connectTerritory={p.connectTerritory} disconnectTerritory={p.disconnectTerritory} />}
        {p.view === 'privacy' && <PrivacyDashboard notify={p.notify} openModal={p.openModal} />}
        {p.view === 'settings' && <Settings notify={p.notify} />}
      </main>

      <aside className="intel-panel">
        <button className="intel-toggle" onClick={() => p.setIntelOpen(!p.intelOpen)}>{p.intelOpen ? '›' : '‹'}</button>
        <div className="intel-content">
          <div className="panel-heading"><div><small>SIMULATED INTELLIGENCE</small><h3>Signal Center</h3></div><span className="live-pulse">DEMO</span></div>
          <div className="intel-score"><div className="score-ring"><strong>86</strong><small>/ 100</small></div><div><b>Ecosystem score</b><span>Healthy and improving</span><em>+4 this month</em></div></div>
          <section className="intel-section"><div className="section-title"><span>CRITICAL ALERTS</span><b>2</b></div>
            <Insight severity="critical" icon="pulse" title="Memory pressure rising" meta="System · 8 min ago" action="Inspect process" onOpen={()=>p.openModal({eyebrow:'SUPPORTING ANALYTICS · SIMULATED',title:'Memory pressure evidence',content:<EvidenceDetail source="System Health" metric="Memory allocation" value="82% peak" recommendation="Close or restart the renderer process after reviewing unsaved work."/>})} />
            <Insight severity="warning" icon="code" title="Build success below target" meta="Development · 24 min ago" action="View evidence" onOpen={()=>p.openModal({eyebrow:'SUPPORTING ANALYTICS · SIMULATED',title:'Build reliability evidence',content:<EvidenceDetail source="GitHub Actions" metric="Build success" value="94.2%" recommendation="Review the three failing test suites before the next deployment."/>})} />
          </section>
          <section className="intel-section"><div className="section-title"><span>OPPORTUNITIES</span><b>3</b></div>
            <Insight severity="positive" icon="folder" title="4.2 GB recoverable" meta="Files · Demo scan" action="Review safely" onOpen={()=>p.openModal({eyebrow:'RECOMMENDED ACTION · SIMULATED',title:'Duplicate file review',content:<EvidenceDetail source="Local demo storage scan" metric="Potential recovery" value="4.2 GB" recommendation="Review 1,284 simulated checksum matches. No files will be deleted automatically."/>})} />
            <Insight severity="info" icon="play" title="Retention opportunity" meta="YouTube · 3 videos" action="Explore trend" onOpen={()=>p.openModal({eyebrow:'OPPORTUNITY · SIMULATED',title:'Audience retention opportunity',content:<EvidenceDetail source="YouTube Analytics" metric="Average retention" value="47.6%" recommendation="Compare the first 30 seconds of the three latest videos against your top performer."/>})} />
          </section>
          <section className="upcoming-goal"><span>UPCOMING GOAL</span><div><b>99.9% uptime</b><em>97%</em></div><div className="progress"><i style={{ width: '97%' }} /></div><small>12 hours remaining in goal window</small></section>
          <p className="safe-note"><Icon name="shield" size={14} /> Recommendations never execute without your permission.</p>
        </div>
      </aside>
    </div>
  )
}

function Overview({ range, connectionCount, expandedWidget, setExpandedWidget, hiddenWidgets, setHiddenWidgets, openModal, notify }: { range: string; connectionCount:number; expandedWidget: string | null; setExpandedWidget: (s: string | null) => void; hiddenWidgets: string[]; setHiddenWidgets: (s: string[]) => void; openModal:(m:ModalState)=>void; notify:(s:string)=>void }) {
  const live = useLive()
  const [customizing,setCustomizing]=useState(false)
  const [layout,setLayout]=usePersistentState<'standard'|'dense'>('pcmcp-dashboard-layout','standard')
  const [widgetOrder,setWidgetOrder]=usePersistentState('pcmcp-widget-order',['performance','resources','growth','goals'])
  const summaries = [
    ['Overall health', '86', '/100', '+4.2%', '#94f66e', [12,18,15,25,21,32,29,38]],
    ['Active connections', String(connectionCount), live.liveCount?`demo + ${live.liveCount} live`:'demo services', `${connectionCount}/8`, '#55d9ff', [20,20,20,26,26,32,32,38]],
    ['Needs attention', '3', 'issues', '-2', '#f3b95f', [38,35,36,28,31,24,25,18]],
    ['Resources used', '68', '% avg', '-3.1%', '#c487ff', [33,28,35,31,25,27,20,18]],
    ['Time saved', '42.8', 'hours', '+12%', '#94f66e', [10,16,14,23,26,31,35,41]],
    ['Goals achieved', '12', 'of 16', '+3', '#ffe46b', [12,12,19,19,27,31,31,40]],
  ] as const
  const visible = (id: string) => !hiddenWidgets.includes(id)
  return (
    <div className="dashboard-page">
      <div className="page-heading"><div><span>MISSION CONTROL / OVERVIEW · DEMO DATA</span><h1>Good morning, Alex.</h1><p>Your demonstration ecosystem is healthy. Three simulated signals need your attention.</p></div><div className="heading-actions"><button className={`secondary-button ${customizing?'active-control':''}`} onClick={()=>setCustomizing(!customizing)}><Icon name="grid" size={15} /> {customizing?'Done customizing':'Customize'}</button><button className="primary-button" onClick={()=>openModal({eyebrow:'REPORT BUILDER · SIMULATED DATA',title:'Generate ecosystem report',content:<ReportBuilder range={range} connectionCount={connectionCount} notify={notify}/>})}>Generate report</button></div></div>
      <div className="summary-grid">
        {summaries.map(([label, value, unit, trend, color, values]) => <article className="summary-card" key={label}><div className="summary-top"><span>{label}</span><b style={{ color }}>{trend}</b></div><div className="summary-value"><strong>{value}</strong><small>{unit}</small></div><Sparkline color={color} values={[...values]} /></article>)}
      </div>
      <LiveOverviewStrip />
      <div className="workspace-heading"><div><span>ANALYTICS WORKSPACE</span><small>Updated just now · {range}{customizing?' · Select move or remove on each widget':''}</small></div><div><button className={layout==='dense'?'active-control':''} title="Grid layout" onClick={()=>setLayout(layout==='standard'?'dense':'standard')}><Icon name="grid" size={15} /></button><button onClick={()=>openModal({eyebrow:'WIDGET LIBRARY',title:'Add dashboard widget',content:<WidgetLibrary hidden={hiddenWidgets} add={(id)=>{setHiddenWidgets(hiddenWidgets.filter(x=>x!==id));notify('Widget added to the workspace')}}/>})}>+ Add widget</button></div></div>
      <div className={`analytics-grid ${expandedWidget ? 'has-expanded' : ''} ${layout==='dense'?'dense-grid':''} ${customizing?'customizing':''}`}>
        {widgetOrder.map(id=>visible(id)&&<ChartWidget key={id} id={id} title={id==='performance'?'Ecosystem performance':id==='resources'?'Resource consumption':id==='growth'?'Growth & engagement':'Goal progress'} meta={id==='performance'?'Composite score across connected services':id==='resources'?'Live system allocation':id==='growth'?'Audience across YouTube and GitHub':'4 active objectives'} expanded={expandedWidget===id} customizing={customizing} onMove={()=>{const index=widgetOrder.indexOf(id);const next=[...widgetOrder];next.splice(index,1);next.splice((index+1)%next.length,0,id);setWidgetOrder(next)}} onExpand={()=>setExpandedWidget(expandedWidget===id?null:id)} onRemove={()=>setHiddenWidgets([...hiddenWidgets,id])}>{id==='performance'?<PerformanceChart/>:id==='resources'?<ResourceChart/>:id==='growth'?<GrowthChart/>:<GoalBars/>}</ChartWidget>)}
      </div>
      {hiddenWidgets.length > 0 && <button className="restore-widget" onClick={() => setHiddenWidgets([])}>Restore {hiddenWidgets.length} hidden widget{hiddenWidgets.length > 1 ? 's' : ''}</button>}
      <ActivityFeed openModal={openModal} />
    </div>
  )
}

function ChartWidget({ title, meta, children, expanded, onExpand, onRemove, onMove=()=>{}, customizing=false }: { id: string; title: string; meta: string; children: React.ReactNode; expanded: boolean; onExpand: () => void; onRemove: () => void; onMove?:()=>void; customizing?:boolean }) {
  return <article className={`chart-widget ${expanded ? 'expanded' : ''}`}><header><div><h3>{title}</h3><span>{meta}</span></div><div><button className={customizing?'control-ready':''} onClick={onMove} title="Move widget">⠿</button><button onClick={onExpand} title="Expand widget">↗</button><button onClick={onRemove} title="Remove widget">×</button></div></header>{children}</article>
}

function PerformanceChart() {
  return <div className="performance-chart"><div className="legend"><span><i className="green" />Current period <b>86</b></span><span><i />Previous <b>79</b></span></div><svg viewBox="0 0 600 180" preserveAspectRatio="none"><g className="grid-lines"><path d="M0 30H600M0 75H600M0 120H600M0 165H600" /></g><defs><linearGradient id="area" x1="0" y1="0" x2="0" y2="1"><stop stopColor="#8cff66" stopOpacity=".25"/><stop offset="1" stopColor="#8cff66" stopOpacity="0"/></linearGradient></defs><path className="area" d="M0 136 C65 120 95 145 150 105 S245 110 300 75 S400 98 450 52 S550 66 600 24 L600 180H0Z"/><path className="main-line" d="M0 136 C65 120 95 145 150 105 S245 110 300 75 S400 98 450 52 S550 66 600 24"/><path className="old-line" d="M0 151 C70 135 100 150 160 126 S250 128 310 105 S405 120 455 89 S545 100 600 74"/></svg><div className="axis"><span>May 1</span><span>May 8</span><span>May 15</span><span>May 22</span><span>Today</span></div></div>
}

function ResourceChart() {
  return <div className="resource-chart"><div className="donut"><svg viewBox="0 0 120 120"><circle cx="60" cy="60" r="47" /><circle className="seg cpu" cx="60" cy="60" r="47" pathLength="100" /><circle className="seg mem" cx="60" cy="60" r="47" pathLength="100" /><circle className="seg storage" cx="60" cy="60" r="47" pathLength="100" /></svg><div><strong>68%</strong><span>allocated</span></div></div><div className="resource-legend"><div><span><i className="cpu" />CPU</span><b>42%</b><small>Normal</small></div><div><span><i className="mem" />Memory</span><b>68%</b><small className="warn">Elevated</small></div><div><span><i className="storage" />Storage</span><b>71%</b><small>Stable</small></div><div><span><i />Available</span><b>29%</b><small>312 GB</small></div></div></div>
}

function GrowthChart() {
  return <div className="growth-chart"><div className="growth-numbers"><div><span>Total audience</span><strong>289,614</strong><em>+18.4%</em></div><div><span>Engagement</span><strong>7.8%</strong><em>+1.2%</em></div></div><div className="bar-chart">{[35,46,42,55,58,62,68,65,74,81,78,88].map((h,i)=><i key={i} style={{height:`${h}%`}}><b style={{height:`${h*.62}%`}} /></i>)}</div><div className="axis"><span>Jun</span><span>Aug</span><span>Oct</span><span>Dec</span><span>Feb</span><span>Apr</span></div></div>
}

function GoalBars() {
  const goals = [['99.9% uptime',97,'System'],['5,500 GitHub stars',84,'GitHub'],['50% video retention',91,'YouTube'],['CPA below $24',62,'Advertising']]
  return <div className="goal-bars">{goals.map(([name,value,source])=><div key={name as string}><div><span><b>{name}</b><small>{source}</small></span><strong>{value}%</strong></div><div className="progress"><i style={{width:`${value}%`}} /></div></div>)}</div>
}

function ActivityFeed({openModal=()=>{}}:{openModal?:(m:ModalState)=>void}) {
  const L = useLive()
  const changes = L.status === 'paired' ? L.changes : []
  const detail = (c: any) => openModal({ live: true, eyebrow: 'ACTIVITY EVIDENCE · LIVE FROM YOUR PCMCP', title: `${c.type}: ${c.entity}`, content: <div className="evidence-detail"><div><span>SOURCE</span><b>{c.source}</b></div><div><span>OBSERVED</span><b>{c.observed_at}</b></div><div><span>BEFORE</span><p>{JSON.stringify(c.previous)}</p></div><div><span>AFTER</span><p>{JSON.stringify(c.current)}</p></div><div><span>NOTE</span><p>Recorded by your PCMCP on this computer. Read-only evidence; no action has executed.</p></div></div> })
  const empty = <div className="activity-row"><i className="info"><Icon name="pulse" size={15}/></i><div><b>No activity recorded yet</b><span>Pair your PCMCP and connect a data source; the changes it records appear here. This feed never shows made-up entries.</span></div><em>EMPTY</em><time>-</time></div>
  return <section className="activity-section"><div className="activity-title"><div><span>ACTIVITY & EVIDENCE</span><h3>Latest across your ecosystem</h3></div><button onClick={()=>openModal({live:true, eyebrow:'COMPLETE ACTIVITY LOG · LIVE FROM YOUR PCMCP',title:'Ecosystem activity',wide:true,content:<div className="modal-activity">{changes.length ? changes.map(c=><button key={c.event_id} onClick={()=>detail(c)}><b>{c.type} · {c.entity}</b><span>{c.source}</span><em>LIVE · {ago(c.observed_at)}</em></button>) : <p>No activity recorded yet. Pair your PCMCP and connect a data source; the changes it records appear here.</p>}</div>})}>View all activity →</button></div><div className="activity-table">{changes.length ? changes.slice(0,4).map(c=><div className="activity-row" key={c.event_id}><i className="info"><Icon name="pulse" size={15}/></i><div><b>{c.type} · {c.entity}</b><span>{c.source}</span></div><em>LIVE</em><time>{ago(c.observed_at)}</time><button onClick={()=>detail(c)} aria-label={`View ${c.type} details`}>›</button></div>) : empty}</div></section>
}

function Insight({ severity, icon, title, meta, action, onOpen }: { severity: string; icon: string; title: string; meta: string; action: string; onOpen:()=>void }) {
  return <button className={`insight ${severity}`} onClick={onOpen}><i><Icon name={icon} size={15}/></i><span><b>{title}</b><small>{meta}</small><em>{action} →</em></span></button>
}

function ProTerritoryDetail({ id, range, onBack, notify, openModal }: { id: TerritoryId; range: string; onBack: () => void; notify: (s: string) => void; openModal:(m:ModalState)=>void }) {
  const t = territories.find(x => x.id === id)!
  const live = useLive(), lm = live.metricsFor(id), isLive = !!live.connectionFor(id)
  const [expanded,setExpanded]=useState<string|null>(null),[hidden,setHidden]=useState<string[]>([]),[reversed,setReversed]=useState(false)
  const widgets=[<ChartWidget key="detail" id="detail" title={`${t.proName} performance`} meta={`Historical evidence · ${range}`} expanded={expanded==='detail'} onMove={()=>setReversed(!reversed)} onExpand={()=>setExpanded(expanded==='detail'?null:'detail')} onRemove={()=>setHidden([...hidden,'detail'])}>{isLive?<LiveHistory territory={id}/>:<PerformanceChart/>}</ChartWidget>,<ChartWidget key="signals" id="signals" title="Detected signals" meta="Prioritized by verified impact" expanded={expanded==='signals'} onMove={()=>setReversed(!reversed)} onExpand={()=>setExpanded(expanded==='signals'?null:'signals')} onRemove={()=>setHidden([...hidden,'signals'])}><GoalBars/></ChartWidget>]
  return <div className="dashboard-page territory-analytics" style={{'--accent':t.accent} as React.CSSProperties}><button className="back-link" onClick={onBack}>← All analytics</button><div className="page-heading"><div><span>{isLive?'LIVE + DEMO ANALYTICS':'DEMO ANALYTICS'} / {t.proName.toUpperCase()}</span><h1>{t.proName}</h1><p>{isLive?'Tiles marked LIVE are real readings from your own PCMCP (LAST KNOWN means the latest read failed).  Detected signals, level and the data window are still simulated.':`Simulated contest data from ${t.name}. No real account or credential required.`}</p></div><div className="heading-actions"><button className="secondary-button" onClick={() => {downloadDemoFile(`${t.id}-evidence.json`,{source:t.proName,range,metrics:t.metrics,simulated:true});notify('Demonstration evidence exported')}}><Icon name="eye" size={15}/> Export evidence</button><button className="primary-button" onClick={() => openModal({eyebrow:'SAFE ACTION REVIEW · SIMULATED',title:`${t.proName} recommendations`,content:<EvidenceDetail source={t.proName} metric={t.metrics[0][0]} value={t.metrics[0][1]} recommendation="Review the supporting evidence, then approve any action separately. This prototype never changes the source service."/>})}>Review actions</button></div></div><div className="detail-metrics">{(isLive?(lm||[]).map(m=>[m.label,m.value,m.stale?(m.value==='Not connected'?'NOT CONNECTED':'LAST KNOWN'):'LIVE'] as [string,string,string]):t.metrics.map(([a,b])=>[a,b,'DEMO'] as [string,string,string])).map(([label,value,tag])=><div key={label}><span>{label}</span><strong>{value}</strong><em>{tag}</em></div>)}{isLive&&!lm?.length&&<div><span>Live metrics</span><strong>None yet</strong><em>READ NOW</em></div>}<div><span>Territory level</span><strong>{t.level}</strong><em>DEMO +2</em></div><div><span>Data window</span><strong>{range}</strong><em>SIMULATED</em></div></div><div className={`analytics-grid ${expanded?'has-expanded':''}`}>{(reversed?[...widgets].reverse():widgets).filter(w=>!hidden.includes(String(w.key)))}</div>{hidden.length>0&&<button className="restore-widget" onClick={()=>setHidden([])}>Restore hidden analytics</button>}<ActivityFeed openModal={openModal}/></div>
}

function ConnectionManager({ notify, openModal, connectedIds, connectTerritory, disconnectTerritory }: { notify: (s: string) => void; openModal:(m:ModalState)=>void; connectedIds:TerritoryId[]; connectTerritory:(id:TerritoryId)=>void; disconnectTerritory:(id:TerritoryId)=>void }) {
  const [customOpen, setCustomOpen] = useState(false)
  const [endpoint,setEndpoint]=useState('')
  const [permission,setPermission]=useState('Read-only metrics')
  const testCustom=()=>{if(!endpoint.startsWith('http')){notify('Enter a valid HTTPS MCP endpoint');return}setCustomOpen(false);openModal({eyebrow:'CONNECTION TEST · SIMULATED',title:'MCP handshake successful',content:<EvidenceDetail source={endpoint} metric="Requested permission scope" value={`${permission} · 12 metrics available`} recommendation="This prototype simulated the handshake. Production credentials and network access are not configured."/>})}
  return <div className="dashboard-page"><div className="page-heading"><div><span>SYSTEM / CONNECTIONS · DEMO DATA</span><h1>Connection manager</h1><p>Simulate every service connection without credentials. Analytics remain judge-accessible when disconnected.</p></div><button className="primary-button" onClick={() => setCustomOpen(!customOpen)}>+ Custom MCP server</button></div><LiveStatusBar openModal={openModal} notify={notify} /><WatchRules notify={notify} />{customOpen && <div className="custom-connection"><div><span>CUSTOM MCP ENDPOINT</span><input value={endpoint} onChange={e=>setEndpoint(e.target.value)} placeholder="https://your-server.example/mcp" /></div><select aria-label="MCP permission level" value={permission} onChange={e=>setPermission(e.target.value)}><option>Read-only metrics</option><option>Metrics and actions</option></select><button className="primary-button" onClick={testCustom}>Test demo connection</button></div>}<div className="connection-grid">{territories.map(t=>{const connected=connectedIds.includes(t.id);return <article className={`connection-card ${connected?'connected':'disconnected'}`} key={t.id}><header><div className="service-glyph" style={{'--accent':t.accent} as React.CSSProperties}><Icon name={t.id==='files'?'folder':t.id==='developer'?'code':t.id==='ai'?'bot':t.id==='youtube'?'play':t.id==='ads'?'target':t.id==='github'?'github':t.id==='system'?'pulse':'chart'} /></div><span>{connected?'DEMO CONNECTED':'DEMO DISCONNECTED'}</span></header><h3>{t.proName}</h3><p>{connected?`${t.metrics.map(m=>m[0]).join(', ')} and 12 more demo metrics`:'Disconnected from synchronization. Demo analytics remain available for judging.'}</p><div className="permission-row"><span><Icon name="shield" size={13}/> {connected?'Simulated read-only analytics':'Demo data access only'}</span><small>{connected?'Demo sync just now':'Not synchronized'}</small></div><LiveCardBlock territory={t.id} name={t.proName} openModal={openModal} notify={notify} /><div className="connection-actions">{connected&&<button onClick={()=>openModal({eyebrow:'DEMO CONNECTION DETAILS',title:t.proName,content:<EvidenceDetail source={`${t.proName} demo source`} metric="Permission scope" value="Simulated read-only analytics" recommendation="No real account, credential, or external service is used."/>})}>Details</button>}<button className={connected?'disconnect':''} onClick={()=>connected?disconnectTerritory(t.id):connectTerritory(t.id)}>{connected?'Disconnect demo':'Connect demo'}</button></div></article>})}</div></div>
}

type SavedDashboard = { id:string; name:string; description:string; widgets:string[]; updated:string }

function CustomDashboards({notify}:{notify:(s:string)=>void}) {
  const starter:SavedDashboard[]=[{id:'executive',name:'Executive Pulse',description:'A concise view of health, growth and business outcomes.',widgets:['health','growth','goals'],updated:'Demo dashboard'}]
  const [dashboards,setDashboards]=usePersistentState<SavedDashboard[]>('pcmcp-custom-dashboards',starter)
  const [selectedId,setSelectedId]=useState(dashboards[0]?.id||'')
  const selected=dashboards.find(d=>d.id===selectedId)
  const [draft,setDraft]=useState<SavedDashboard|undefined>(selected)
  const [newName,setNewName]=useState('')
  const [deleteArmed,setDeleteArmed]=useState(false)
  useEffect(()=>{setDraft(selected);setDeleteArmed(false)},[selectedId, dashboards])
  const live = useLive()
  const liveOpts:[string,string][] = live.status==='paired' ? [['live_changes','Changes recorded · LIVE'],['live_stored','Values stored · LIVE'],['live_use_days','Days of use counted · LIVE'],['live_first','First report status · LIVE']] : []
  const widgetOptions=[['health','System health'],['resources','Resource consumption'],['growth','Growth & engagement'],['goals','Goal progress'],['activity','Activity evidence'],['business','Business analytics'],...liveOpts]
  const liveValue=(id:string)=>id==='live_changes'?String(live.changes.length):id==='live_stored'?String(live.privacy?.local_data?.stored_samples ?? 0):id==='live_use_days'?String((live.privacy?.reporting?.sent_day_count||0)+(live.privacy?.reporting?.unsent_days||0)):String(live.privacy?.reporting?.first_report||'not yet')
  const create=()=>{const name=newName.trim();if(!name){notify('Enter a dashboard name');return}const item:SavedDashboard={id:`dashboard-${Date.now()}`,name,description:'Custom demo analytics workspace.',widgets:['health','growth'],updated:'Unsaved demo'};setDashboards([...dashboards,item]);setSelectedId(item.id);setNewName('');notify('Dashboard created — choose widgets and save')}
  const save=()=>{if(!draft)return;if(!draft.name.trim()){notify('Dashboard name cannot be empty');return}setDashboards(dashboards.map(d=>d.id===draft.id?{...draft,name:draft.name.trim(),updated:'Saved just now · demo data'}:d));notify('Custom dashboard saved locally')}
  const remove=()=>{if(!draft)return;if(!deleteArmed){setDeleteArmed(true);return}const next=dashboards.filter(d=>d.id!==draft.id);setDashboards(next);setSelectedId(next[0]?.id||'');setDeleteArmed(false);notify('Custom dashboard deleted')}
  const toggleWidget=(id:string)=>draft&&setDraft({...draft,widgets:draft.widgets.includes(id)?draft.widgets.filter(w=>w!==id):[...draft.widgets,id]})
  return <div className="dashboard-page custom-dashboards-page"><div className="page-heading"><div><span>CUSTOM DASHBOARDS · DEMO DATA</span><h1>Dashboard studio</h1><p>Create and persist tailored analytics workspaces. Widgets tagged DEMO are contest demonstration data; widgets tagged LIVE read your own PCMCP on this computer.</p></div><div className="create-dashboard"><input value={newName} onChange={e=>setNewName(e.target.value)} onKeyDown={e=>e.key==='Enter'&&create()} placeholder="New dashboard name"/><button className="primary-button" onClick={create}>+ Create</button></div></div><div className="dashboard-studio"><aside><span>SAVED DASHBOARDS</span>{dashboards.map(d=><button className={d.id===selectedId?'active':''} key={d.id} onClick={()=>setSelectedId(d.id)}><Icon name="grid" size={15}/><div><b>{d.name}</b><small>{d.widgets.length} widgets · {d.updated}</small></div></button>)}{!dashboards.length&&<p>No dashboards yet. Create one above.</p>}</aside><section>{draft?<><header><div><span>EDIT DASHBOARD</span><input value={draft.name} onChange={e=>setDraft({...draft,name:e.target.value})}/><textarea value={draft.description} onChange={e=>setDraft({...draft,description:e.target.value})}/></div><div><button className="secondary-button delete-dashboard" onClick={remove}>{deleteArmed?'Confirm delete':'Delete'}</button><button className="primary-button" onClick={save}>Save dashboard</button></div></header><div className="dashboard-widget-picker"><span>VISIBLE WIDGETS</span>{widgetOptions.map(([id,label])=><button className={draft.widgets.includes(id)?'selected':''} onClick={()=>toggleWidget(id)} key={id}><i>{draft.widgets.includes(id)?'✓':''}</i>{label}</button>)}</div><div className="custom-dashboard-preview">{draft.widgets.map((id,index)=><article key={id}><span>{id.startsWith('live_')?'LIVE · YOUR PCMCP':'DEMO DATA'} · WIDGET {String(index+1).padStart(2,'0')}</span><h3>{widgetOptions.find(w=>w[0]===id)?.[1]}</h3><strong>{id.startsWith('live_')?liveValue(id):id==='health'?'86 / 100':id==='resources'?'68%':id==='growth'?'+18.4%':id==='goals'?'12 / 16':id==='activity'?'24 events':'$184K'}</strong>{id.startsWith('live_')?<small style={{opacity:.7}}>real value, no trend line yet</small>:<Sparkline color={id==='business'?'#c7d0d9':'#94f66e'}/>}</article>)}</div></>:<div className="empty-dashboard"><Icon name="grid" size={28}/><h3>Create your first dashboard</h3><p>Name a workspace above, then choose and save its demo widgets.</p></div>}</section></div></div>
}

function PrivacyDashboard({ notify, openModal }: { notify: (s: string) => void; openModal:(m:ModalState)=>void }) {
  const L = useLive()
  const [telemetry, setTelemetry] = useState(false)
  const [local, setLocal] = useState(true)
  return <div className="dashboard-page"><div className="page-heading"><div><span>SYSTEM / PRIVACY</span><h1>Privacy & permissions</h1><p>Your data boundaries are visible, explicit, and always under your control.</p></div><button className="secondary-button" onClick={()=>{downloadDemoFile('pcmcp-privacy-report.json',{generated:new Date().toISOString(),localCollection:local,telemetry,externalSources:7,writePermissions:0,simulated:true});notify('Privacy report downloaded')}}>Download privacy report</button></div><div className="privacy-hero"><Icon name="shield" size={28}/><div><strong>Your analytics stay yours</strong><p>PCMCP has no destructive permissions. Nothing is deleted, purchased, published, or modified without a separate confirmation.</p></div><span>PROTECTED</span></div><LivePrivacy /><div className="privacy-grid"><PrivacyCard title="Locally collected data" detail="System health, files and storage metadata" amount="3.8 MB" enabled={local} setEnabled={setLocal}/><PrivacyCard title="External service data" detail="GitHub, YouTube, Ads and connected MCPs" amount="7 sources" enabled={true}/>{L.status==='paired'&&L.privacy?.reporting
  ?<PrivacyCard title="PCMCP usage reporting" detail={L.privacy.reporting.env_off?'Forced off on this computer':L.privacy.reporting.destination_configured?'One small report per day of use (fields listed below). Pseudonymous, not anonymous.':'No reporting destination in this build, so nothing is sent. Fields listed below.'} amount={L.privacy.reporting.active?((L.privacy.reporting.choice==null?'On by default':'On')+(L.privacy.reporting.destination_configured?'':' · nothing sent yet')):L.privacy.reporting.choice==='off'?'Off':'On by default'} enabled={!!L.privacy.reporting.active} setEnabled={L.manage&&!L.privacy.reporting.env_off?(v)=>{L.setReporting(v?'on':'off').then(()=>notify(v?'Usage reporting on':'Usage reporting off')).catch((e:any)=>notify('Could not change it: '+(e?.message||'refused')))}:undefined}/>
  :<PrivacyCard title="Optional PCMCP telemetry" detail="Anonymous product diagnostics and crash reports" amount="Disabled" enabled={telemetry} setEnabled={setTelemetry}/>}<PrivacyCard title="Shared with developers" detail={L.privacy?.reporting?.active&&L.privacy.reporting.destination_configured?'One small usage report per day (fields listed below). Never your analytics content or account IDs':'No analytics content or account identifiers'} amount={L.privacy?.reporting?.active&&L.privacy.reporting.destination_configured?'Usage report only':'Nothing'} enabled={!!(L.privacy?.reporting?.active&&L.privacy.reporting.destination_configured)}/></div><section className="permission-table"><header><div><span>ACTIVE PERMISSIONS</span><h3>Source-level access</h3></div><small>Last reviewed today</small></header>{territories.filter(t=>t.connected).map(t=><div key={t.id}><span className="service-glyph" style={{'--accent':t.accent} as React.CSSProperties}>{t.name.charAt(0)}</span><b>{t.proName}</b><em>Read analytics</em><small>No write access</small><button onClick={()=>openModal({eyebrow:'PERMISSION REVIEW',title:`${t.proName} access`,content:<EvidenceDetail source={t.proName} metric="Granted permission" value="Read analytics only" recommendation="No delete, publish, billing, or account-management permissions are granted."/>})}>Review</button></div>)}</section></div>
}

function PrivacyCard({ title, detail, amount, enabled, setEnabled }: { title: string; detail: string; amount: string; enabled: boolean; setEnabled?: (v:boolean)=>void }) {
  return <article className="privacy-card"><div><Icon name={title.includes('Local')?'folder':title.includes('External')?'plug':title.includes('telemetry')?'pulse':'shield'}/><button className={`toggle ${enabled?'on':''}`} onClick={()=>setEnabled?.(!enabled)} disabled={!setEnabled}><i/></button></div><h3>{title}</h3><p>{detail}</p><footer><span>{amount}</span><em>{enabled?'Enabled':'Disabled'}</em></footer></article>
}

function Settings({ notify }: { notify: (s:string)=>void }) {
  const [animation,setAnimation]=usePersistentState('pcmcp-setting-animation',true), [sound,setSound]=usePersistentState('pcmcp-setting-sound',false), [humor,setHumor]=usePersistentState('pcmcp-setting-humor',true)
  const [critical,setCritical]=usePersistentState('pcmcp-setting-critical',true),[weekly,setWeekly]=usePersistentState('pcmcp-setting-weekly',true)
  return <div className="dashboard-page"><div className="page-heading"><div><span>SYSTEM / PREFERENCES</span><h1>Settings</h1><p>Shape your command center and SideQuest experience.</p></div></div><div className="settings-panel"><h3>Experience</h3><SettingRow title="Interface animations" detail="Ambient motion, map particles and chart transitions" value={animation} setValue={setAnimation}/><SettingRow title="SideQuest sounds" detail="Subtle feedback for rewards and battles" value={sound} setValue={setSound}/><SettingRow title="Humorous commentary" detail="Occasional dry observations in your activity feed" value={humor} setValue={setHumor}/><h3>Notifications</h3><SettingRow title="Critical signals" detail="Notify when verified anomalies require attention" value={critical} setValue={setCritical}/><SettingRow title="Weekly mission report" detail="A concise summary of progress and opportunities" value={weekly} setValue={setWeekly}/><button className="primary-button" onClick={()=>notify('Preferences saved locally')}>Save preferences</button></div></div>
}

function SettingRow({title,detail,value,setValue}:{title:string;detail:string;value:boolean;setValue?:(v:boolean)=>void}) {
  return <div className="setting-row"><div><b>{title}</b><span>{detail}</span></div><button className={`toggle ${value?'on':''}`} onClick={()=>setValue?.(!value)}><i/></button></div>
}

type SideProps = {
  view: GameView; setView: (v: GameView) => void; setMode: (m: Mode) => void
  selectedTerritory: TerritoryId | null; setSelectedTerritory: (t: TerritoryId | null) => void
  accepted: string[]; acceptQuest: (id: string) => void; xp: number; notify: (s: string) => void
  openModal: (m: ModalState) => void; connectedIds: TerritoryId[]; connectTerritory: (id: TerritoryId) => void
  disconnectTerritory: (id: TerritoryId) => void; openAnalytics: (id: TerritoryId) => void
  feedPaused: boolean; setFeedPaused: (v: boolean) => void
}

function SideQuest(p: SideProps) {
  const live = useLive()
  const g = live.status==='paired' ? live.game : null
  const gameNav = [['World Map','map','world'],['Quest Journal','scroll','journal'],['Boss Battles','sword','bosses'],['AI Companions','bot','companions'],['Achievements','trophy','achievements'],['Trophy Vault','trophy','vault'],['Character','user','character'],['Connections','plug','connections'],['Game Setup','gear','setup']] as const
  const liveTerritories=territories.map(t=>({...t,connected:live.liveFor(t.id),live:live.liveFor(t.id)}))
  const selected = p.selectedTerritory ? liveTerritories.find(t=>t.id===p.selectedTerritory)! : null
  return <div className="game-shell">
    <header className="game-topbar"><button className="brand game-brand" onClick={()=>{p.setView('world');p.setSelectedTerritory(null)}}><Logo/><BrandCopy /></button><div className="mode-brand-group"><ModeSwitch mode="sidequest" setMode={p.setMode}/><span className="demo-data-badge">{live.status==='paired'?`REAL ONLY · ${live.liveCount} LIVE`:'REAL ONLY · NOT CONNECTED'}</span></div><div className="player-summary"><div className="avatar game-avatar">YOU<span>—</span></div><div className="player-xp"><div><b>You <em>{g?.level ? `LEVEL ${g.level.level}` : 'LEVEL not set'}</em></b><span>{(g?.xp ?? 0).toLocaleString()} XP{g?.level ? ` · ${g.level.progress_pct}% to next` : ' · level curve not set'}</span></div><div className="xp-bar"><i style={{width:`${g?.level?.progress_pct ?? 0}%`}}/></div></div><div className="game-stat"><Icon name="trophy" size={16}/><span><b>{g?.achievements?.length ?? 0}</b> ACHIEVEMENTS DEFINED</span></div><div className="game-stat"><Icon name="scroll" size={16}/><span><b>{p.accepted.length}</b> WATCHED QUESTS</span></div><button className="icon-button" aria-label="SideQuest settings" onClick={()=>p.openModal({eyebrow:'SIDEQUEST SETTINGS',title:'Experience controls',content:<GameSettings/>})}><Icon name="gear"/></button></div></header>
    <aside className="game-sidebar"><div className="sidebar-rune"/><span className="nav-label">PLAYER HEADQUARTERS</span><nav>{gameNav.map(([name,icon,id])=><button key={id} className={p.view===id?'active':''} onClick={()=>{p.setView(id);p.setSelectedTerritory(null)}}><Icon name={icon}/><span>{name}</span>{id==='journal'&&<b>{p.accepted.length}</b>}</button>)}</nav><div className="streak-card"><span>QUEST STREAK</span><strong>{g?.streak ? `${g.streak.current_days} day${g.streak.current_days===1?'':'s'}` : 'not set'}</strong><p>{g?.streak?.goal_days ? `${g.streak.current_days} of your ${g.streak.goal_days}-day goal: days with a real completed task.` : 'Set a streak goal in Game Setup; each day with a real completed task counts.'}</p></div><p className="verified-mark"><Icon name="shield" size={14}/> REAL DATA ONLY</p></aside>
    <main className="game-main">
      {p.view==='world' && !selected && <WorldMap worldLevel={g?.level ? `LEVEL ${g.level.level}` : 'not set'} territories={liveTerritories} onSelect={(id)=>p.setSelectedTerritory(id)} />}
      {p.view==='world' && selected && <RealTerritoryDetail territory={selected} onBack={()=>p.setSelectedTerritory(null)} openAnalytics={p.openAnalytics} openModal={p.openModal}/>}
      {p.view==='journal' && <RealQuestJournal accepted={p.accepted} onAccept={p.acceptQuest}/>}
      {p.view==='bosses' && <RealBossBattles openModal={p.openModal}/>}
      {p.view==='companions' && <RealCompanions/>}
      {p.view==='achievements' && <RealAchievements/>}
      {p.view==='setup' && <RealGameSetup notify={p.notify}/>}
      {p.view==='vault' && <RealTrophyVault/>}
      {p.view==='character' && <RealCharacter notify={p.notify}/>}
      {p.view==='connections' && <RealGameConnections notify={p.notify} openModal={p.openModal}/>}
    </main>
    {p.view==='world' && !selected && <RealQuestBoard accepted={p.accepted} onAccept={p.acceptQuest} onTerritory={(id)=>p.setSelectedTerritory(id)}/>}
    <RealGameFeed paused={p.feedPaused} setPaused={p.setFeedPaused}/>
  </div>
}

function WorldMap({worldLevel,territories:mapTerritories,onSelect}:{worldLevel:string;territories:Territory[];onSelect:(id:TerritoryId)=>void}) {
  return <div className="world-screen"><div className="world-heading"><div><span>THE CONNECTED REALM · REAL CONNECTIONS</span><h1>Your digital world</h1><p>Territories unlock only with a real connection. The rest stay unexplored; nothing is simulated here.</p></div><div className="realm-stats"><span><b>{mapTerritories.filter(t=>t.connected).length}</b> CONNECTED</span><i/><span>WORLD LEVEL <b>{worldLevel}</b></span></div></div><div className="world-map isometric-world"><div className="map-sky"/><div className="map-horizon"/><div className="terrain-mass"><span className="terrain-top"/><span className="terrain-edge edge-one"/><span className="terrain-edge edge-two"/><span className="terrain-crater crater-one"/><span className="terrain-crater crater-two"/></div><svg className="map-paths" viewBox="0 0 1000 700" preserveAspectRatio="none"><defs><filter id="glow"><feGaussianBlur stdDeviation="5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs><path className="lane-bed" d="M490 105L250 238L490 330L720 228M250 238L170 462L360 572L490 330M720 228L800 452L650 578L490 330M360 572L650 578" /><g className="territory-routes" filter="url(#glow)"><path className="route-system" d="M490 105L250 238M490 105L720 228"/><path className="route-files" d="M250 238L490 330M250 238L170 462"/><path className="route-developer" d="M720 228L490 330"/><path className="route-ai" d="M490 330L360 572M490 330L800 452"/><path className="route-youtube" d="M170 462L360 572"/><path className="route-ads" d="M800 452L650 578"/><path className="route-github" d="M360 572L650 578"/><path className={mapTerritories.find(t=>t.id==='business')?.connected?'route-business connected':'route-business'} d="M650 578L490 330"/></g><path className="energy-flow flow-a" d="M490 105L250 238L170 462L360 572L650 578"/><path className="energy-flow flow-b" d="M720 228L490 330L360 572"/><path className="energy-flow flow-c" d="M800 452L490 330L250 238"/></svg><div className="energy-orb orb-one"/><div className="energy-orb orb-two"/><div className="energy-orb orb-three"/>{mapTerritories.map(t=><TerritoryNode territory={t} key={t.id} onClick={()=>onSelect(t.id)}/>)}
      <div className="map-command"><span>TACTICAL VIEW · REAL</span><b>REAL CONNECTIONS ONLY</b><i/></div><div className="territory-legend">{mapTerritories.map(t=><span className={!t.connected?'offline':''} key={t.id}><i style={{background:t.connected?t.accent:'#68706b'}}/>{t.name.replace('AI Companion ','AI ').replace('Advertising ','Ad ')}</span>)}<span className="hostile"><i/>THREAT</span></div>
    </div></div>
}

function TerritoryNode({territory:t,onClick}:{territory:Territory;onClick:()=>void}) {
  const hasThreat=t.id==='system'   // only the Memory Hydra has a real metric; no fabricated enemies
  return <button className={`territory-node iso-territory ${t.building} ${!t.connected?'unexplored':''}`} style={{left:`${t.position[0]}%`,top:`${t.position[1]}%`,'--accent':t.accent} as React.CSSProperties} onClick={onClick}><span className="district-shadow"/><span className="district-platform"><i/><i/><i/></span><TerritoryEnvironment type={t.building}/>{hasThreat&&<EnemySprite type={t.id}/>}<span className="territory-label"><small>{t.connected?t.kicker:'UNEXPLORED'}</small><strong>{t.name}</strong>{t.connected?<b><i className="status-pip"/> REAL CONNECTION</b>:<b>NOT CONNECTED</b>}</span></button>
}

function TerritoryEnvironment({type}:{type:Territory['building']}) {
  if(type==='fortress') return <span className="iso-scene fortress-scene"><i className="fortress-core"/><i className="fortress-wing left"/><i className="fortress-wing right"/><i className="fortress-spire"/><i className="shield-ring"/></span>
  if(type==='vault') return <span className="iso-scene vault-scene"><i className="vault-pit"/><i className="vault-door"/><i className="vault-pipe pipe-a"/><i className="vault-pipe pipe-b"/><i className="data-crate c1"/><i className="data-crate c2"/></span>
  if(type==='lab') return <span className="iso-scene lab-scene"><i className="lab-block"/><i className="lab-tower"/><i className="lab-dome"/><i className="lab-bridge"/><i className="holo-screen"/></span>
  if(type==='arena') return <span className="iso-scene arena-scene"><i className="arena-bowl"/><i className="arena-ring"/><i className="robot r1"/><i className="robot r2"/><i className="arena-beacon"/></span>
  if(type==='tower') return <span className="iso-scene media-scene"><i className="media-tower"/><i className="media-screen s1"/><i className="media-screen s2"/><i className="media-dome"/><i className="neon-crowd"/></span>
  if(type==='empire') return <span className="iso-scene empire-scene"><i className="empire-stack tall"/><i className="empire-stack short"/><i className="credit-ring"/><i className="market-screen"/><i className="sky-rail"/></span>
  if(type==='workshop') return <span className="iso-scene workshop-scene"><i className="factory-main"/><i className="factory-bay"/><i className="factory-stack f1"/><i className="factory-stack f2"/><i className="crane"/><i className="crane-arm"/></span>
  return <span className="iso-scene city-scene"><i className="city-tower t1"/><i className="city-tower t2"/><i className="city-tower t3"/><i className="city-grid"/></span>
}

function EnemySprite({type}:{type:TerritoryId}) {
  return <span className={`map-enemy enemy-${type}`}><i className="enemy-head"/><i className="enemy-body"/><i className="enemy-arm a1"/><i className="enemy-arm a2"/><em>HYDRA</em></span>
}

function GamePage({eyebrow,title,sub,children}:{eyebrow:string;title:string;sub:string;children:React.ReactNode}) {
  return <div className="game-page"><div className="game-page-heading"><span>{eyebrow}</span><h1>{title}</h1><p>{sub}</p></div>{children}</div>
}

function Modal({modal,close}:{modal:NonNullable<ModalState>;close:()=>void}) {
  return <div className="modal-backdrop" role="presentation" onMouseDown={e=>{if(e.target===e.currentTarget)close()}}><section className={`app-modal ${modal.wide?'wide':''}`} role="dialog" aria-modal="true" aria-label={modal.title}><header><div><span>{modal.eyebrow||'PCMCP · DEMONSTRATION'}</span><h2>{modal.title}</h2></div><button onClick={close} aria-label="Close dialog">×</button></header><div className="modal-content">{modal.content}</div><footer><span><Icon name="shield" size={13}/> {modal.live?'Live data from your own PCMCP. It stays on this computer.':'Simulated demo data — not real verified analytics'}</span><button onClick={close}>CLOSE</button></footer></section></div>
}

function EvidenceDetail({source,metric,value,recommendation}:{source:string;metric:string;value:string;recommendation:string}) {
  return <div className="evidence-detail"><div><span>SOURCE</span><b>{source}</b></div><div><span>OBSERVATION</span><b>{metric}</b><strong>{value}</strong></div><div><span>RECOMMENDED NEXT STEP</span><p>{recommendation}</p></div><small><Icon name="shield" size={13}/> Read-only demonstration evidence. No external action has been executed.</small></div>
}

function SearchResults({query,select,openSystem}:{query:string;select:(s:string)=>void;openSystem:(v:ProView)=>void}) {
  const options=[...territories.map(t=>({name:t.proName,detail:t.name,action:()=>select(t.proName)})),{name:'Connection manager',detail:'Sources and custom MCP servers',action:()=>openSystem('connections')},{name:'Privacy & permissions',detail:'Data boundaries and telemetry',action:()=>openSystem('privacy')},{name:'Settings',detail:'Experience and notifications',action:()=>openSystem('settings')}]
  const matches=options.filter(x=>!query||`${x.name} ${x.detail}`.toLowerCase().includes(query.toLowerCase())).slice(0,6)
  return <div className="search-results"><span>{query?'SEARCH RESULTS':'QUICK NAVIGATION'}</span>{matches.map(x=><button key={x.name} onMouseDown={e=>e.preventDefault()} onClick={x.action}><Icon name={x.name.includes('Privacy')?'shield':x.name.includes('Connection')?'plug':'search'} size={14}/><div><b>{x.name}</b><small>{x.detail}</small></div><em>↵</em></button>)}{!matches.length&&<p>No matching analytics or actions.</p>}</div>
}

function NotificationMenu({unread,markRead,openModal}:{unread:number;markRead:()=>void;openModal:(m:ModalState)=>void}) {
  const live = useLive()
  const notes = live.status === 'paired' ? live.notifications : []
  return <div className="floating-menu notification-menu"><header><b>Notifications</b><span>{unread} unread</span></header>
    {notes.length
      ? <div style={{padding:'12px 14px',display:'grid',gap:10}}>{notes.map((n:any)=><div key={n.id}><b>{n.title}</b><small style={{display:'block',opacity:.75,marginTop:2}}>{n.detail}</small><small style={{opacity:.6}}>{ago(n.at)} · LIVE</small></div>)}</div>
      : <div style={{padding:'12px 14px'}}><b>No notifications right now</b><small style={{display:'block',opacity:.75,marginTop:4}}>When a watch rule fires or a connection can't be read, it is listed here. Nothing is simulated in this menu.</small></div>}
    <footer><button onClick={markRead}>Mark all read</button></footer></div>
}

function ProfileMenu({openModal,close,connectionCount}:{openModal:(m:ModalState)=>void;close:()=>void;connectionCount:number}) {
  return <div className="floating-menu profile-menu"><header><div className="avatar small">AR</div><div><b>Alex Rowan</b><span>alex@pcmcp.demo</span></div></header><button onClick={()=>{openModal({eyebrow:'DEMONSTRATION PROFILE',title:'Account profile',content:<EvidenceDetail source="Local prototype profile" metric="Workspace role" value="Demo owner" recommendation="Account editing and authentication require a production backend and are not connected in this prototype."/>});close()}}><Icon name="user" size={14}/> View profile</button><button onClick={()=>{openModal({eyebrow:'WORKSPACE · DEMO DATA',title:'PCMCP Command',content:<EvidenceDetail source="Local demonstration workspace" metric="Simulated connections" value={`${connectionCount} active demo sources`} recommendation="Workspace switching is simulated because multi-account authentication is not configured."/>});close()}}><Icon name="grid" size={14}/> Workspace details</button><button onClick={()=>{openModal({eyebrow:'SESSION CONTROL · SIMULATED',title:'Sign out unavailable',content:<p className="modal-copy">Authentication is not connected in this frontend prototype, so there is no live session to terminate.</p>});close()}}><Icon name="lock" size={14}/> Sign out</button></div>
}

function ReportBuilder({range,connectionCount,notify}:{range:string;connectionCount:number;notify:(s:string)=>void}) {
  const [sections,setSections]=useState(['health','resources','growth','goals'])
  const toggle=(id:string)=>setSections(sections.includes(id)?sections.filter(x=>x!==id):[...sections,id])
  const generate=()=>{downloadDemoFile('pcmcp-ecosystem-report.json',{title:'PCMCP Ecosystem Report',range,generated:new Date().toISOString(),sections,summary:{health:86,connections:connectionCount,issues:3,timeSavedHours:42.8},disclaimer:'Simulated demonstration report — not verified real-world analytics'});notify('Demonstration report downloaded')}
  return <div className="report-builder"><p>Select the evidence sections to include. The downloaded JSON report is generated from current demonstration data.</p>{[['health','Health summary'],['resources','Resource consumption'],['growth','Growth and engagement'],['goals','Goal progress']].map(([id,label])=><button className={sections.includes(id)?'selected':''} key={id} onClick={()=>toggle(id)}><i>{sections.includes(id)?'✓':''}</i><span>{label}</span></button>)}<button className="primary-button" disabled={!sections.length} onClick={generate}>Generate and download report</button></div>
}

function WidgetLibrary({hidden,add}:{hidden:string[];add:(id:string)=>void}) {
  const labels:Record<string,string>={performance:'Ecosystem performance',resources:'Resource consumption',growth:'Growth & engagement',goals:'Goal progress'}
  return <div className="widget-library">{Object.entries(labels).map(([id,label])=><button key={id} disabled={!hidden.includes(id)} onClick={()=>add(id)}><Icon name={id==='goals'?'target':'chart'}/><div><b>{label}</b><span>{hidden.includes(id)?'Available to add':'Already on dashboard'}</span></div><em>{hidden.includes(id)?'+':'✓'}</em></button>)}</div>
}

function NotificationList() {
  return <div className="modal-activity">{[['Territory under pressure','Memory Hydra gained 4% health','System Fortress · 8m'],['Quest progress verified','Build Destroyer streak reached 7 of 10','Developer Guild · 24m'],['New milestone','Repository crossed 5,000 stars','GitHub Workshop · 42m']].map(x=><div key={x[0]}><b>{x[0]}</b><span>{x[1]}</span><em>{x[2]}</em></div>)}</div>
}

function GameSettings() {
  const [animations,setAnimations]=usePersistentState('pcmcp-setting-animation',true),[sounds,setSounds]=usePersistentState('pcmcp-setting-sound',false),[humor,setHumor]=usePersistentState('pcmcp-setting-humor',true)
  return <div className="modal-settings"><SettingRow title="World animations" detail="Energy flows, ambient enemies and holograms" value={animations} setValue={setAnimations}/><SettingRow title="Realm sounds" detail="Reward and battle feedback" value={sounds} setValue={setSounds}/><SettingRow title="Humorous commentary" detail="Dry observations in the realm feed" value={humor} setValue={setHumor}/></div>
}

export default App
