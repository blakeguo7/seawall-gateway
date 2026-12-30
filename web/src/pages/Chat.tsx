import { Fragment, type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { ChevronRight, CircleAlert, Download, FileText, FolderOpen, Globe, ListTodo, Pencil, Search, SquareTerminal } from 'lucide-react'
import { ApiError, api, downloadUrl, type FileEntry, type Mode, type Session } from '../api'
import { actOf, aim, type Act, describe, explain, explainEnding, question, summarize } from '../explain'
import { go, inWorkspace } from '../place'
import { useShell } from '../shell'
import { followRun } from '../stream'
import { CopyButton, Text } from '../Text'
import { apply, type Block, EMPTY, fromHistory, type Item, layOut, splitFiles, type ToolItem, totalTokens, type Transcript } from '../transcript'
import { toast, tokens } from '../ui'
import { Composer, lastMode, rememberMode } from './Composer'

const IDEAS: [string, string][] = [
  ['写个小工具', '用 Python 写一个小工具，把文件夹里的图片批量改名为日期加序号。先生成几个示例文件演示一下。'],
  ['做个网页', '做一个番茄钟网页，只用一个 HTML 文件，界面简洁好看。'],
  ['查资料', '查一下 Python 最新的稳定版本有哪些主要变化，整理成要点并附上来源。'],
  ['分析文件', '看看工作区里有哪些文件，简单说明每个文件的作用。'],
]

export function Chat({ id }: { id: string }) {
  return id ? <Conversation id={id} /> : <NewConversation />
}

function NewConversation() {
  const { refresh } = useShell()
  const [folders, setFolders] = useState<FileEntry[]>([])
  const [folder, setFolder] = useState('')
  const [draft, setDraft] = useState('')
  const [mode, setMode] = useState(lastMode)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api.files('').then((r) => setFolders(r.entries.filter((e) => e.type === 'directory' && !e.name.startsWith('.'))), () => {})
  }, [])

  const start = async (message: string) => {
    setBusy(true)
    let created: Session | undefined
    try {
      const title = splitFiles(message).text.replace(/\s+/g, ' ')
      created = await api.createSession(title.length > 40 ? `${title.slice(0, 40)}…` : title, folder, mode)
      await api.send(created.id, message)
      refresh()
      go(`chat/${created.id}`)
    } catch (problem) {
      if (created) api.deleteSession(created.id).catch(() => {}) // leave no empty conversation behind
      toast(explain(problem))
      setBusy(false)
    }
  }
  return (
    <div className="hello">
      <h1>有什么可以帮你？</h1>
      <Composer draft={draft} onDraft={setDraft} onSend={(message) => void start(message)} busy={busy}
        folder={folder} folders={folders} onFolder={setFolder} mode={mode} onMode={(chosen) => { rememberMode(chosen); setMode(chosen) }} />
      <div className="ideas">
        {IDEAS.map(([name, text]) => <button key={name} onClick={() => setDraft(text)}>{name}</button>)}
      </div>
    </div>
  )
}

function Conversation({ id }: { id: string }) {
  const { refresh } = useShell()
  const [session, setSession] = useState<Session | null>(null)
  const [transcript, setTranscript] = useState<Transcript>(EMPTY)
  const [older, setOlder] = useState<Item[]>([])
  const [loading, setLoading] = useState(true)
  const [run, setRun] = useState<string | null>(null) // the run that is being followed
  const [connected, setConnected] = useState(true)
  const [error, setError] = useState('')
  const [draft, setDraft] = useState('')
  const [stopping, setStopping] = useState(false)
  const seen = useRef(0)
  const stop = useRef(new AbortController())

  const follow = useCallback(async (runId: string, after: number) => {
    const { signal } = stop.current
    setRun(runId)
    try {
      await followRun({
        session: id, run: runId, after, signal, onConnection: setConnected,
        onEvents: (events) => {
          seen.current = Math.max(seen.current, events[events.length - 1]!.seq)
          setTranscript((before) => apply(before, events))
          setLoading(false)
        },
      })
    } catch (problem) {
      if (!signal.aborted) setError(explain(problem))
    }
    if (signal.aborted) return
    setRun(null)
    setConnected(true)
    setStopping(false)
    setLoading(false)
    api.session(id).then(setSession, () => {})
    refresh()
  }, [id, refresh])

  const load = useCallback(async () => {
    setError('')
    try {
      setSession(await api.session(id))
      const latest = await api.latestRun(id)
      if (!latest) return setLoading(false)
      const history = latest.finished_at ? api.history(id).catch(() => []) : Promise.resolve([])
      await follow(latest.id, seen.current)
      const messages = await history
      // Old events are deleted after a while; what was said is still there.
      setTranscript((now) => {
        if (now.items.length === 0) setOlder(fromHistory(messages))
        return now
      })
    } catch (problem) {
      if (!stop.current.signal.aborted) { setError(explain(problem)); setLoading(false) }
    }
  }, [id, follow])

  useEffect(() => {
    stop.current = new AbortController()
    void load()
    const controller = stop.current
    return () => controller.abort()
  }, [load])

  const send = async (message: string) => {
    setDraft('')
    setError('')
    try {
      const accepted = await api.send(id, message)
      const from = Number(new URLSearchParams(accepted.events_url.split('?')[1]).get('after')) || 0
      void follow(accepted.run_id, Math.max(from, seen.current))
      refresh()
    } catch (problem) {
      setDraft(splitFiles(message).text)
      // Someone sent a message from another window: show what is going on there.
      if (problem instanceof ApiError && problem.code === 'busy') void load()
      toast(explain(problem))
    }
  }
  const interrupt = async () => {
    setStopping(true)
    try { await api.interrupt(id) } catch (problem) { setStopping(false); toast(explain(problem)) }
  }
  const switchMode = async (chosen: Mode) => {
    try {
      setSession(await api.setMode(id, chosen))
      rememberMode(chosen)
    } catch (problem) { toast(explain(problem)) }
  }

  const blocks = useMemo(() => layOut([...older, ...transcript.items]), [older, transcript.items])
  const last = blocks[blocks.length - 1]
  const acting = last?.kind === 'steps' && last.steps.some((step) => step.output === null)
  const writing = last?.kind === 'assistant' && !last.done
  const cwd = session?.cwd ?? ''
  const used = totalTokens(session?.usage) + transcript.tokens
  return (
    <div className="chat">
      <header>
        <strong>{session?.title}</strong>
        {used > 0 && <span className="faint">{tokens(used)} tokens</span>}
      </header>
      <Scroller>
        {blocks.map((block) => <Shown key={block.key} block={block} cwd={cwd} live={run !== null && block === last} session={id} onAuto={() => switchMode('full_auto')} />)}
        {run && !loading && !acting && !writing && last?.kind !== 'question' && <p className="shimmer" role="status">{stopping ? '正在停止' : '思考中'}</p>}
        {!connected && <p className="faint" role="status">正在重新连接…</p>}
        {error && <p className="problem" role="alert"><CircleAlert size={16} />{error}</p>}
      </Scroller>
      <div className="foot">
        <Composer draft={draft} onDraft={setDraft} onSend={(message) => void send(message)} busy={loading || run !== null} folder={inWorkspace(`${cwd}/.`, cwd) ?? ''}
          onStop={run ? () => void interrupt() : undefined} stopping={stopping}
          mode={session?.spec.permission_mode === 'default' ? 'default' : 'full_auto'} onMode={(chosen) => void switchMode(chosen)} />
      </div>
    </div>
  )
}

/** Keeps the newest part in view, unless the reader has scrolled up. */
function Scroller({ children }: { children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null)
  const atEnd = useRef(true)
  useLayoutEffect(() => { if (atEnd.current && box.current) box.current.scrollTop = box.current.scrollHeight })
  return (
    <div className="scroll" ref={box} onScroll={(e) => {
      const { scrollHeight, scrollTop, clientHeight } = e.currentTarget
      atEnd.current = scrollHeight - scrollTop - clientHeight < 60
    }}>
      <div className="column">{children}</div>
    </div>
  )
}

function Shown({ block, cwd, live, session, onAuto }: { block: Block; cwd: string; live: boolean; session: string; onAuto: () => Promise<void> }) {
  switch (block.kind) {
    case 'user': {
      const { text, files } = splitFiles(block.text)
      return (
        <div className="user">
          {files.length > 0 && <div className="chips">{files.map((path) => <FileChip key={path} path={path} cwd={cwd} />)}</div>}
          <p>{text}</p>
        </div>
      )
    }
    case 'assistant': return <div className="answer"><Text>{block.text}</Text></div>
    case 'steps': return <Steps steps={block.steps} live={live} />
    case 'question': return <Asked block={block} session={session} onAuto={onAuto} />
    case 'notice': return <p className="faint">{block.text}</p>
    case 'end': return <End block={block} cwd={cwd} />
  }
}

const ICONS: Record<Act, typeof Globe> = { run: SquareTerminal, edit: Pencil, read: FileText, search: Search, visit: Globe, other: ListTodo }

function Steps({ steps, live }: { steps: ToolItem[]; live: boolean }) {
  const [open, setOpen] = useState(false)
  const current = live ? steps.find((step) => step.output === null) : undefined
  return (
    <div className="steps">
      <button className="line" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span className={current ? 'shimmer' : ''}>{current ? describe(current) : summarize(steps)}</span>
        <ChevronRight size={15} />
      </button>
      {open && <div className="list">{steps.map((step) => <StepRow key={step.key} step={step} />)}</div>}
    </div>
  )
}

function StepRow({ step }: { step: ToolItem }) {
  const [open, setOpen] = useState(false)
  const Icon = ICONS[actOf(step.name)]
  const target = aim(step)
  return (
    <Fragment>
      <button className="line" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Icon size={15} /><span className="clip">{actOf(step.name) === 'other' ? describe(step) : target}</span>
        {step.denied ? <em>已拒绝</em> : step.failed && <em className="red">失败</em>}
      </button>
      {open && <pre>{actOf(step.name) === 'run' && <b>$ {target}{'\n'}</b>}{step.output || (step.output === null ? '' : '（无输出）')}</pre>}
    </Fragment>
  )
}

function Asked({ block, session, onAuto }: { block: Extract<Block, { kind: 'question' }>; session: string; onAuto: () => Promise<void> }) {
  const { question: asked, step } = block
  const [sent, setSent] = useState(false)
  const answer = async (action: () => Promise<unknown>) => {
    setSent(true)
    try {
      await action()
    } catch (problem) {
      if (!(problem instanceof ApiError && problem.code === 'already_resolved')) { setSent(false); toast(explain(problem)) }
    }
  }
  const short = asked.summary.replace(/^(path|file_path|url|pattern)=/, '')
  const whole = step ? aim(step) : ''
  return (
    <section className="ask">
      <h3>{question(asked.tool)}{['high', 'critical'].includes(asked.risk) && <em className="red">高风险</em>}</h3>
      <pre>{whole.length > short.length ? whole : short}</pre>
      <div className="row end">
        <button disabled={sent} onClick={() => void answer(() => api.answer(session, asked.id, false))}>拒绝</button>
        <button disabled={sent} onClick={() => void answer(onAuto)}>始终允许</button>
        <button className="solid" disabled={sent} onClick={() => void answer(() => api.answer(session, asked.id, true))}>允许</button>
      </div>
    </section>
  )
}

function FileChip({ path, cwd }: { path: string; cwd: string }) {
  const place = inWorkspace(path, cwd)
  const name = path.split('/').pop()
  if (!place) return <span className="chip"><FileText size={15} />{name}</span>
  return <a className="chip" href={downloadUrl(place)} download title={`下载 ${name}`}><FileText size={15} />{name}<Download size={14} /></a>
}

function End({ block, cwd }: { block: Extract<Block, { kind: 'end' }>; cwd: string }) {
  const { openSettings } = useShell()
  const { text, bad, toModel } = explainEnding(block.reason, block.detail)
  const files = block.written.filter((path) => inWorkspace(path, cwd))
  return (
    <div className="after">
      {files.length > 0 && <div className="chips">{files.map((path) => <FileChip key={path} path={path} cwd={cwd} />)}</div>}
      {text && (bad
        ? (
          <div className="problem" role="alert">
            <CircleAlert size={16} />
            <div>
              {text}{toModel && <button className="link" onClick={() => openSettings('model')}>设置</button>}
              {block.detail && <details><summary>详情</summary><code>{block.detail}</code></details>}
            </div>
          </div>
        )
        : <p className="faint">{text}</p>)}
      <div className="actions">
        {block.answer && <CopyButton text={() => block.answer} />}
        {files.length > 0 && <a className="icon" href="#/files" aria-label="打开文件" title="打开文件"><FolderOpen size={15} /></a>}
      </div>
    </div>
  )
}
