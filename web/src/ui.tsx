// Small pieces that several pages use.

import { type ButtonHTMLAttributes, type ReactNode, useCallback, useEffect, useRef, useState } from 'react'
import { Check, X } from 'lucide-react'
import { explain } from './explain'

export function IconButton({ label, children, className = '', ...rest }: { label: string } & ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button type="button" className={`icon ${className}`} aria-label={label} title={label} {...rest}>{children}</button>
}

/** Runs something that takes a moment, and remembers whether it is running and how it failed. */
export function useAction() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const run = useCallback(async (action: () => Promise<void>) => {
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (problem) {
      setError(explain(problem))
    } finally {
      setBusy(false)
    }
  }, [])
  return { busy, error, setError, run }
}

export const Problem = ({ children }: { children: ReactNode }) => (children ? <p className="problem" role="alert">{children}</p> : null)

// --- short notes that go away by themselves -------------------------------------------------------

let show: (text: string) => void = () => {}
export const toast = (text: string) => show(text)

export function Toasts() {
  const [text, setText] = useState('')
  useEffect(() => { show = setText }, [])
  useEffect(() => {
    if (!text) return
    const timer = setTimeout(() => setText(''), 3500)
    return () => clearTimeout(timer)
  }, [text])
  return <div className="toasts" role="status">{text && <span key={text}>{text}</span>}</div>
}

// --- a menu that opens from a button --------------------------------------------------------------

export function Menu({ button, label, children, className = '', align = 'start', side = 'top', onOpen }: {
  button: ReactNode; label: string; children: (close: () => void) => ReactNode
  className?: string; align?: 'start' | 'end'; side?: 'top' | 'bottom'; onOpen?: () => void
}) {
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const outside = (event: Event) => { if (!box.current?.contains(event.target as Node)) setOpen(false) }
    const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false) }
    addEventListener('pointerdown', outside)
    addEventListener('keydown', escape)
    return () => { removeEventListener('pointerdown', outside); removeEventListener('keydown', escape) }
  }, [open])
  return (
    <div className="menu" ref={box}>
      <button type="button" className={className} aria-label={label} aria-haspopup="menu" aria-expanded={open}
        onClick={() => { if (!open) onOpen?.(); setOpen(!open) }}>{button}</button>
      {open && <div className={`panel ${align} ${side}`} role="menu">{children(() => setOpen(false))}</div>}
    </div>
  )
}

export function Option({ icon, title, note, chosen, danger, onPick }: {
  icon?: ReactNode; title: string; note?: string; chosen?: boolean; danger?: boolean; onPick: () => void
}) {
  return (
    <button type="button" role="menuitem" className={danger ? 'option danger' : 'option'} onClick={onPick}>
      {icon}
      <span className="grow">{title}{note && <small>{note}</small>}</span>
      {chosen && <Check size={16} />}
    </button>
  )
}

// --- dialogs --------------------------------------------------------------------------------------

export function Dialog({ title, children, onClose, className = '' }: { title: string; children: ReactNode; onClose: () => void; className?: string }) {
  const box = useRef<HTMLDialogElement>(null)
  useEffect(() => { box.current?.showModal() }, [])
  return (
    <dialog ref={box} className={className} aria-label={title} onCancel={(e) => { e.preventDefault(); onClose() }}
      onPointerDown={(e) => { if (e.target === box.current) onClose() }}>
      <div className="dialog">
        <header><h2>{title}</h2><IconButton label="关闭" onClick={onClose}><X size={18} /></IconButton></header>
        {children}
      </div>
    </dialog>
  )
}

export function Confirm({ title, children, yes, onYes, onNo }: { title: string; children?: ReactNode; yes: string; onYes: () => void; onNo: () => void }) {
  return (
    <Dialog title={title} onClose={onNo} className="small">
      {children && <div className="text">{children}</div>}
      <footer>
        <button type="button" onClick={onNo}>取消</button>
        <button type="button" className="solid red" onClick={onYes}>{yes}</button>
      </footer>
    </Dialog>
  )
}

// --- numbers --------------------------------------------------------------------------------------

export const tokens = (count: number) => (count < 1000 ? `${count}` : count < 1e6 ? `${(count / 1000).toFixed(1)}k` : `${(count / 1e6).toFixed(1)}M`)

export function size(bytes: number | null): string {
  if (bytes === null) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export function when(seconds: number): string {
  const date = new Date(seconds * 1000)
  return new Date().toDateString() === date.toDateString()
    ? date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
    : date.toLocaleDateString('zh-CN', { year: 'numeric', month: 'numeric', day: 'numeric' })
}
