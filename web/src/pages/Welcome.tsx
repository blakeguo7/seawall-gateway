import { type FormEvent, useEffect, useState } from 'react'
import { api } from '../api'
import { Text } from '../Text'
import { Dialog, Problem, useAction } from '../ui'

export function Welcome({ onIn }: { onIn: (username: string) => void }) {
  const [isNew, setIsNew] = useState(false)
  const [invite, setInvite] = useState('')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [notice, setNotice] = useState('')
  const [reading, setReading] = useState(false)
  const { busy, error, setError, run } = useAction()
  useEffect(() => { api.notice().then(setNotice, () => {}) }, [])

  const submit = (event: FormEvent) => {
    event.preventDefault()
    void run(async () => {
      if (isNew) await api.register(invite.trim(), username, password)
      onIn((await api.login(username, password)).username)
    })
  }

  return (
    <main className="center">
      <form className="gate" onSubmit={submit} noValidate>
        <img src="/icon.svg" alt="" />
        <h1>{isNew ? '创建账号' : '登录 Seawall'}</h1>
        {isNew && <input aria-label="邀请码" placeholder="邀请码" value={invite} onChange={(e) => setInvite(e.target.value)} autoComplete="off" autoFocus />}
        <input aria-label="用户名" placeholder="用户名" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" autoCapitalize="none" spellCheck={false} autoFocus={!isNew} />
        <input aria-label="密码" type="password" placeholder={isNew ? '密码（至少 10 位）' : '密码'} value={password} onChange={(e) => setPassword(e.target.value)} autoComplete={isNew ? 'new-password' : 'current-password'} />
        <Problem>{error}</Problem>
        <button className="solid" disabled={busy || !username.trim() || !password || (isNew && !invite.trim())}>{isNew ? '注册' : '登录'}</button>
        {isNew && notice && <p>注册即表示同意<button type="button" className="link" onClick={() => setReading(true)}>使用说明</button></p>}
        <p>{isNew ? '已有账号？' : '还没有账号？'}<button type="button" className="link" onClick={() => { setIsNew(!isNew); setError('') }}>{isNew ? '登录' : '注册'}</button></p>
      </form>
      {reading && <Dialog title="使用说明" onClose={() => setReading(false)}><div className="text answer"><Text>{notice}</Text></div></Dialog>}
    </main>
  )
}
