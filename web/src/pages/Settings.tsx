import { type FormEvent, useEffect, useState } from 'react'
import { Globe, KeyRound, UserRound, X } from 'lucide-react'
import { api, type Network } from '../api'
import { explain } from '../explain'
import { type SettingsTab, useShell } from '../shell'
import { Dialog, IconButton, Problem, toast, useAction } from '../ui'
import { KeyForm } from './Connect'

const TABS = [['model', '模型', KeyRound], ['network', '网络', Globe], ['account', '账号', UserRound]] as const

export function Settings({ tab, onTab, onClose, onOut }: {
  tab: SettingsTab; onTab: (tab: SettingsTab) => void; onClose: () => void; onOut: () => void
}) {
  return (
    <Dialog title="设置" onClose={onClose} className="settings">
      <div className="tabs" role="tablist">
        {TABS.map(([id, name, Icon]) => (
          <button key={id} role="tab" aria-selected={id === tab} className={`item ${id === tab ? 'here' : ''}`} onClick={() => onTab(id)}><Icon size={16} />{name}</button>
        ))}
      </div>
      <div className="pane" role="tabpanel">
        {tab === 'model' && <Model />}
        {tab === 'network' && <Web />}
        {tab === 'account' && <Account onOut={onOut} />}
      </div>
    </Dialog>
  )
}

const Row = ({ name, note, children }: { name: string; note?: string; children: React.ReactNode }) => (
  <div className="setting"><span className="grow">{name}{note && <small>{note}</small>}</span>{children}</div>
)

function Model() {
  const { saved, setSaved } = useShell()
  const [changing, setChanging] = useState(false)
  const [names, setNames] = useState<Record<string, string>>({})
  const [models, setModels] = useState<string[]>([])
  const { busy, error, setError, run } = useAction()
  useEffect(() => { api.providers().then((list) => setNames(Object.fromEntries(list.map((p) => [p.id, p.name]))), () => {}) }, [])
  useEffect(() => { api.models(saved.provider).then(setModels, (problem) => setError(explain(problem))) }, [saved.provider, saved.last4, setError])

  if (changing) return <KeyForm button="保存" first={saved.provider} onCancel={() => setChanging(false)} onDone={(key) => { setSaved(key); setChanging(false); toast('已保存') }} />
  return (
    <>
      <Row name="API key"><span className="faint">{names[saved.provider] ?? saved.provider} ···· {saved.last4}</span><button onClick={() => setChanging(true)}>更换</button></Row>
      <Row name="模型">
        <select aria-label="模型" value={saved.model} disabled={busy}
          onChange={(e) => { const model = e.target.value; void run(async () => setSaved(await api.saveKey(saved.provider, model))) }}>
          {[...new Set([saved.model, ...models])].map((name) => <option key={name}>{name}</option>)}
        </select>
      </Row>
      <Problem>{error}</Problem>
    </>
  )
}

function Web() {
  const [network, setNetwork] = useState<Network | null>(null)
  const [added, setAdded] = useState('')
  const { busy, error, setError, run } = useAction()
  useEffect(() => { api.network().then(setNetwork, (problem) => setError(explain(problem))) }, [setError])
  const save = (changed: Network) => run(async () => { setNetwork(await api.saveNetwork(changed)); setAdded('') })
  if (!network) return <Problem>{error}</Problem>
  const add = (event: FormEvent) => { event.preventDefault(); void save({ ...network, hosts: [...network.hosts, added] }) }
  return (
    <>
      <Row name="网络访问">
        <select aria-label="网络访问" value={network.mode} disabled={busy} onChange={(e) => void save({ ...network, mode: e.target.value as Network['mode'] })}>
          <option value="open">所有网站</option>
          <option value="list">仅指定网站</option>
        </select>
      </Row>
      {network.mode === 'list' && (
        <>
          <form className="row" onSubmit={add} noValidate>
            <input aria-label="域名" className="grow" placeholder="docs.python.org" value={added} onChange={(e) => setAdded(e.target.value)} spellCheck={false} autoCapitalize="none" />
            <button disabled={busy || !added.trim()}>添加</button>
          </form>
          <ul className="hosts">
            {network.hosts.map((host) => (
              <li key={host}>{host}<IconButton label={`移除 ${host}`} disabled={busy} onClick={() => void save({ ...network, hosts: network.hosts.filter((h) => h !== host) })}><X size={14} /></IconButton></li>
            ))}
          </ul>
          <p className="faint">PyPI、npm 和模型服务商始终可用</p>
        </>
      )}
      <Problem>{error}</Problem>
    </>
  )
}

function Account({ onOut }: { onOut: () => void }) {
  const { user } = useShell()
  const [open, setOpen] = useState<'password' | 'delete' | null>(null)
  const [old, setOld] = useState('')
  const [changed, setChanged] = useState('')
  const { busy, error, setError, run } = useAction()
  const show = (what: typeof open) => { setOpen(what); setOld(''); setChanged(''); setError('') }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    void run(async () => {
      if (open === 'delete') { await api.deleteAccount(old); onOut() }
      else { await api.changePassword(old, changed); show(null); toast('密码已修改') }
    })
  }
  return (
    <>
      <Row name="用户名"><span className="faint">{user}</span></Row>
      <Row name="密码">{open !== 'password' && <button onClick={() => show('password')}>修改</button>}</Row>
      {open === 'password' && (
        <form className="sub" onSubmit={submit} noValidate>
          <input aria-label="当前密码" type="password" placeholder="当前密码" value={old} onChange={(e) => setOld(e.target.value)} autoComplete="current-password" autoFocus />
          <input aria-label="新密码" type="password" placeholder="新密码（至少 10 位）" value={changed} onChange={(e) => setChanged(e.target.value)} autoComplete="new-password" />
          <Problem>{error}</Problem>
          <div className="row end"><button type="button" onClick={() => show(null)}>取消</button><button className="solid" disabled={busy || !old || !changed}>保存</button></div>
        </form>
      )}
      <Row name="删除账号" note={open === 'delete' ? '所有文件和对话将永久删除' : undefined}>{open !== 'delete' && <button className="red" onClick={() => show('delete')}>删除</button>}</Row>
      {open === 'delete' && (
        <form className="sub" onSubmit={submit} noValidate>
          <input aria-label="密码" type="password" placeholder="输入密码确认" value={old} onChange={(e) => setOld(e.target.value)} autoComplete="current-password" autoFocus />
          <Problem>{error}</Problem>
          <div className="row end"><button type="button" onClick={() => show(null)}>取消</button><button className="solid red" disabled={busy || !old}>永久删除</button></div>
        </form>
      )}
    </>
  )
}
