// Who is logged in, the sidebar, and which page is shown.

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Folder, LogOut, Menu as MenuIcon, PanelLeft, Settings as Gear, SquarePen, Trash2 } from 'lucide-react'
import { ApiError, api, type SavedKey, type Session } from './api'
import { explain } from './explain'
import { Chat } from './pages/Chat'
import { Connect } from './pages/Connect'
import { Files } from './pages/Files'
import { Settings } from './pages/Settings'
import { Welcome } from './pages/Welcome'
import { go, usePlace } from './place'
import { type SettingsTab, type Shell, ShellContext } from './shell'
import { Confirm, IconButton, Menu, Option, toast, Toasts } from './ui'

export function App() {
  const [user, setUser] = useState<string | null | undefined>(undefined) // undefined: not known yet
  const [problem, setProblem] = useState('')
  const look = useCallback(() => {
    setProblem('')
    api.me().then((me) => setUser(me.username), (error) => {
      if (error instanceof ApiError && error.status === 401) setUser(null)
      else setProblem(explain(error))
    })
  }, [])
  useEffect(look, [look])

  return (
    <>
      {user === undefined && problem && <main className="center"><p>{problem}</p><button onClick={look}>重试</button></main>}
      {user === null && <Welcome onIn={(name) => { go('chat'); setUser(name) }} />}
      {user && <Inside key={user} user={user} onOut={() => setUser(null)} />}
      <Toasts />
    </>
  )
}

function Inside({ user, onOut }: { user: string; onOut: () => void }) {
  const [page, detail] = usePlace()
  const [saved, setSaved] = useState<SavedKey | null | undefined>(undefined)
  const [sessions, setSessions] = useState<Session[] | null>(null)
  const [settings, setSettings] = useState<SettingsTab | null>(null)
  const [deleting, setDeleting] = useState<Session | null>(null)
  const [wide, setWide] = useState(() => localStorage.getItem('sidebar') !== 'closed')
  const [drawer, setDrawer] = useState(false) // on a phone

  const failed = useCallback((error: unknown) => {
    if (error instanceof ApiError && error.status === 401) onOut()
    else toast(explain(error))
  }, [onOut])
  const refresh = useCallback(() => { api.sessions().then(setSessions, failed) }, [failed])

  useEffect(() => { api.key().then(setSaved, failed) }, [failed])
  const connected = !!saved
  useEffect(() => { if (connected) refresh() }, [connected, refresh])
  useEffect(() => setDrawer(false), [page, detail])
  // A task may go on while another page is shown, or be started in another window.
  const working = sessions?.some((session) => session.state !== 'idle') ?? false
  useEffect(() => {
    if (!working) return
    const timer = setInterval(refresh, 5000)
    return () => clearInterval(timer)
  }, [working, refresh])

  const shell = useMemo<Shell | null>(
    () => (saved ? { user, saved, setSaved, openSettings: setSettings, refresh } : null),
    [user, saved, refresh],
  )
  const logOut = () => { api.logout().then(onOut, onOut) }
  const toggle = () => { localStorage.setItem('sidebar', wide ? 'closed' : 'open'); setWide(!wide) }
  const remove = async (session: Session) => {
    setDeleting(null)
    try {
      await api.deleteSession(session.id)
      if (detail === session.id) go('chat')
      refresh()
    } catch (error) { failed(error) }
  }

  if (saved === undefined) return null
  if (!shell) return <Connect onDone={(key) => { setSaved(key); go('chat') }} onOut={logOut} />

  return (
    <ShellContext value={shell}>
      <div className={`frame ${wide ? '' : 'narrow'} ${drawer ? 'drawer' : ''}`}>
        <nav className="side">
          <div className="head">
            <a className="brand" href="#/chat"><img src="/icon.svg" alt="" />Seawall</a>
            <IconButton label="收起侧边栏" className="toggle" onClick={toggle}><PanelLeft size={18} /></IconButton>
          </div>
          <a className={`item ${page === 'chat' && !detail ? 'here' : ''}`} href="#/chat"><SquarePen size={16} />新对话</a>
          <a className={`item ${page === 'files' ? 'here' : ''}`} href="#/files"><Folder size={16} />文件</a>
          <div className="sessions">
            {group(sessions ?? []).map(([name, list]) => (
              <section key={name}>
                <h3>{name}</h3>
                {list.map((session) => (
                  <div key={session.id} className={`item ${page === 'chat' && detail === session.id ? 'here' : ''}`}>
                    <a href={`#/chat/${session.id}`} title={session.title ?? ''}>{session.title || '未命名'}</a>
                    {session.state !== 'idle' && <span className="dot" title="运行中" />}
                    <IconButton label="删除" onClick={() => setDeleting(session)}><Trash2 size={15} /></IconButton>
                  </div>
                ))}
              </section>
            ))}
          </div>
          <Menu className="item user" label="账号" button={<><span className="avatar">{user[0]!.toUpperCase()}</span><span className="grow">{user}</span></>}>
            {(close) => (
              <>
                <Option icon={<Gear size={16} />} title="设置" onPick={() => { close(); setSettings('model') }} />
                <Option icon={<LogOut size={16} />} title="退出登录" onPick={logOut} />
              </>
            )}
          </Menu>
        </nav>
        <div className="veil" onClick={() => setDrawer(false)} />
        <main>
          <IconButton label="打开侧边栏" className="opener" onClick={toggle}><PanelLeft size={18} /></IconButton>
          <IconButton label="菜单" className="burger" onClick={() => setDrawer(true)}><MenuIcon size={20} /></IconButton>
          {page === 'files' ? <Files key={detail} path={detail} /> : <Chat key={detail || 'new'} id={detail} />}
        </main>
      </div>
      {settings && <Settings tab={settings} onTab={setSettings} onClose={() => setSettings(null)} onOut={onOut} />}
      {deleting && <Confirm title="删除对话？" yes="删除" onYes={() => void remove(deleting)} onNo={() => setDeleting(null)}>“{deleting.title || '未命名'}”将被永久删除。</Confirm>}
    </ShellContext>
  )
}

/** The conversations by age, newest first. */
export function group(sessions: Session[], now = new Date()): [string, Session[]][] {
  const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000
  const ages: [string, number][] = [['今天', midnight], ['昨天', midnight - 86400], ['7 天内', midnight - 7 * 86400], ['更早', -Infinity]]
  const groups = new Map<string, Session[]>()
  for (const session of [...sessions].sort((a, b) => b.updated_at - a.updated_at)) {
    const name = ages.find(([, from]) => session.updated_at >= from)![0]
    groups.set(name, [...(groups.get(name) ?? []), session])
  }
  return [...groups]
}
