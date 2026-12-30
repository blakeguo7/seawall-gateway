// Choosing a provider and giving a key: on the first visit, and later in the settings.

import { type FormEvent, useEffect, useState } from 'react'
import { ArrowUpRight } from 'lucide-react'
import { api, type Provider, type SavedKey } from '../api'
import { explain } from '../explain'
import { Problem, useAction } from '../ui'

export function Connect({ onDone, onOut }: { onDone: (key: SavedKey) => void; onOut: () => void }) {
  return (
    <main className="center">
      <div className="gate">
        <img src="/icon.svg" alt="" />
        <h1>连接模型</h1>
        <KeyForm button="继续" onDone={onDone} />
        <p><button type="button" className="link" onClick={onOut}>退出登录</button></p>
      </div>
    </main>
  )
}

export function KeyForm({ button, first, onDone, onCancel }: {
  button: string; first?: string; onDone: (key: SavedKey) => void; onCancel?: () => void
}) {
  const [providers, setProviders] = useState<Provider[]>([])
  const [provider, setProvider] = useState(first ?? '')
  const [key, setKey] = useState('')
  const { busy, error, setError, run } = useAction()
  useEffect(() => {
    api.providers().then((list) => { setProviders(list); setProvider((now) => now || (list[0]?.id ?? '')) }, (problem) => setError(explain(problem)))
  }, [setError])
  const chosen = providers.find((p) => p.id === provider)

  const submit = (event: FormEvent) => {
    event.preventDefault()
    void run(async () => {
      const models = await api.models(provider, key.trim())
      const example = chosen?.example_model ?? ''
      onDone(await api.saveKey(provider, models.includes(example) ? example : (models[0] ?? example), key.trim()))
    })
  }
  return (
    <form className="key" onSubmit={submit} noValidate>
      <div className="segments" role="radiogroup" aria-label="服务商">
        {providers.map((p) => (
          <button key={p.id} type="button" role="radio" aria-checked={p.id === provider} onClick={() => { setProvider(p.id); setError('') }}>{p.name}</button>
        ))}
      </div>
      <input aria-label="API key" type="password" placeholder="API key" value={key} onChange={(e) => setKey(e.target.value)} autoComplete="off" spellCheck={false} autoFocus />
      <Problem>{error}</Problem>
      <div className="row">
        {chosen?.key_url && <a className="quiet grow" href={chosen.key_url} target="_blank" rel="noreferrer">获取 API key<ArrowUpRight size={14} /></a>}
        {onCancel && <button type="button" onClick={onCancel}>取消</button>}
        <button className="solid" disabled={busy || !key.trim() || !provider}>{busy ? '验证中…' : button}</button>
      </div>
    </form>
  )
}
