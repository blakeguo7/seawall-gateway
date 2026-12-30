// Where messages are written, with what goes along: files, the mode, the model.

import { type ChangeEvent, type DragEvent, type KeyboardEvent, useLayoutEffect, useRef, useState } from 'react'
import { ArrowUp, ChevronDown, FileText, Folder, Hand, Plus, Square, X, Zap } from 'lucide-react'
import { ApiError, api, type FileEntry, type Mode, upload } from '../api'
import { explain } from '../explain'
import { useShell } from '../shell'
import { withFiles } from '../transcript'
import { IconButton, Menu, Option, toast } from '../ui'

/** What was chosen last is what a new conversation starts with. Automatic, until somebody chooses otherwise. */
export const lastMode = (): Mode => (localStorage.getItem('mode') === 'default' ? 'default' : 'full_auto')
export const rememberMode = (mode: Mode) => localStorage.setItem('mode', mode)

interface Attached { name: string; path: string | null } // no path yet: still on its way

/** Stores a file under its name, or under "name-2" and so on if that is taken. */
async function store(folder: string, file: File): Promise<string> {
  const [, stem = file.name, ending = ''] = /^(.+?)(\.[^.]+)?$/.exec(file.name) ?? []
  for (let copy = 1; ; copy++) {
    const name = copy === 1 ? file.name : `${stem}-${copy}${ending}`
    try {
      await upload(folder ? `${folder}/${name}` : name, file, false)
      return name
    } catch (problem) {
      if (!(problem instanceof ApiError && problem.code === 'file_exists') || copy > 50) throw problem
    }
  }
}

export function Composer({ draft, onDraft, onSend, folder, folders, onFolder, busy, onStop, stopping, mode, onMode }: {
  draft: string; onDraft: (text: string) => void; onSend: (message: string) => void
  folder: string; folders?: FileEntry[]; onFolder?: (path: string) => void // where the conversation works
  busy: boolean; onStop?: () => void; stopping?: boolean; mode: Mode; onMode: (mode: Mode) => void
}) {
  const [files, setFiles] = useState<Attached[]>([])
  const [over, setOver] = useState(false)
  const box = useRef<HTMLTextAreaElement>(null)
  const picker = useRef<HTMLInputElement>(null)

  useLayoutEffect(() => {
    if (!box.current) return
    box.current.style.height = 'auto'
    const needed = box.current.scrollHeight + 1
    box.current.style.height = `${Math.min(needed, 220)}px`
    box.current.style.overflowY = needed > 220 ? 'auto' : 'hidden'
  }, [draft])

  const attach = (picked: File[]) => {
    for (const file of picked) {
      const entry: Attached = { name: file.name, path: null }
      setFiles((now) => [...now, entry])
      store(folder, file).then(
        (path) => setFiles((now) => now.map((other) => (other === entry ? { name: path, path } : other))),
        (problem) => { setFiles((now) => now.filter((other) => other !== entry)); toast(explain(problem)) },
      )
    }
  }
  const chosen = (event: ChangeEvent<HTMLInputElement>) => { attach([...(event.target.files ?? [])]); event.target.value = '' }
  const dropped = (event: DragEvent) => {
    event.preventDefault()
    setOver(false)
    attach([...event.dataTransfer.items].filter((i) => i.kind === 'file' && !i.webkitGetAsEntry()?.isDirectory).flatMap((i) => i.getAsFile() ?? []))
  }

  const uploading = files.some((file) => !file.path)
  const ready = !busy && !uploading && draft.trim() !== ''
  const send = () => {
    if (!ready) return
    onSend(withFiles(draft.trim(), files.map((file) => file.path!)))
    setFiles([])
  }
  const pressed = (event: KeyboardEvent) => {
    // While Chinese is being typed, Enter picks a word; it must not send the message.
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); send() }
  }

  return (
    <form className={`composer ${over ? 'over' : ''}`} onSubmit={(e) => { e.preventDefault(); send() }}
      onDragOver={(e) => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)} onDrop={dropped}>
      {files.length > 0 && (
        <div className="chips">
          {files.map((file, i) => (
            <span key={i} className={`chip ${file.path ? '' : 'loading'}`}><FileText size={15} />{file.name}
              <IconButton label={`移除 ${file.name}`} onClick={() => setFiles(files.filter((other) => other !== file))}><X size={14} /></IconButton>
            </span>
          ))}
        </div>
      )}
      <textarea ref={box} rows={1} aria-label="消息" placeholder="给 Seawall 发消息" value={draft} onChange={(e) => onDraft(e.target.value)} onKeyDown={pressed} autoFocus />
      <div className="bar">
        <IconButton label="添加文件" onClick={() => picker.current?.click()}><Plus size={18} /></IconButton>
        <input ref={picker} type="file" multiple hidden onChange={chosen} />
        <ModePicker mode={mode} onMode={onMode} />
        {folders && folders.length > 0 && onFolder && (
          <Menu label="工作文件夹" className="pill" button={<><Folder size={15} />{folder || '工作区'}<ChevronDown size={14} /></>}>
            {(close) => [{ path: '', name: '工作区' }, ...folders].map((f) => (
              <Option key={f.path} title={f.name} chosen={f.path === folder} onPick={() => { onFolder(f.path); close() }} />
            ))}
          </Menu>
        )}
        <span className="grow" />
        <ModelPicker />
        {onStop
          ? <button type="button" className="send" aria-label="停止" title="停止" onClick={onStop} disabled={stopping}><Square size={12} fill="currentColor" /></button>
          : <button className="send" aria-label="发送" title="发送" disabled={!ready}><ArrowUp size={18} /></button>}
      </div>
    </form>
  )
}

function ModePicker({ mode, onMode }: { mode: Mode; onMode: (mode: Mode) => void }) {
  const auto = mode === 'full_auto'
  return (
    <Menu label="执行方式" className="pill" button={<>{auto ? <Zap size={15} /> : <Hand size={15} />}{auto ? '自动' : '逐步确认'}<ChevronDown size={14} /></>}>
      {(close) => (
        <>
          <Option icon={<Zap size={16} />} title="自动" note="直接执行" chosen={auto} onPick={() => { onMode('full_auto'); close() }} />
          <Option icon={<Hand size={16} />} title="逐步确认" note="执行前先询问" chosen={!auto} onPick={() => { onMode('default'); close() }} />
        </>
      )}
    </Menu>
  )
}

function ModelPicker() {
  const { saved, setSaved, openSettings } = useShell()
  const [models, setModels] = useState<string[]>([])
  const pick = async (model: string) => {
    if (model === saved.model) return
    try { setSaved(await api.saveKey(saved.provider, model)) } catch (problem) { toast(explain(problem)) }
  }
  return (
    <Menu label="模型" className="pill" align="end" onOpen={() => { api.models(saved.provider).then(setModels, () => {}) }}
      button={<><span className="model">{saved.model}</span><ChevronDown size={14} /></>}>
      {(close) => (
        <>
          {[...new Set([saved.model, ...models])].map((name) => <Option key={name} title={name} chosen={name === saved.model} onPick={() => { close(); void pick(name) }} />)}
          <hr />
          <Option title="更换服务商" onPick={() => { close(); openSettings('model') }} />
        </>
      )}
    </Menu>
  )
}
