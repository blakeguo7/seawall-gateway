// Turns Seawall's events into what the page shows. One event at a time, and nothing but the events
// decides: a page that was reloaded or reconnected ends up showing the same.

import type { StoredMessage, Usage } from './api'
import type { SeawallEvent } from './stream'

export type Item =
  | { kind: 'user'; key: string; text: string }
  | { kind: 'assistant'; key: string; text: string; done: boolean }
  | {
      kind: 'tool'; key: string; name: string; input: Record<string, unknown>
      output: string | null; failed: boolean; denied: boolean
    }
  | {
      kind: 'approval'; key: string; id: string; tool: string; summary: string
      risk: string; reasons: string[]; status: string; askedAt: number
    }
  | { kind: 'notice'; key: string; text: string }
  | { kind: 'end'; key: string; reason: string; detail: string; tokens: number; seconds: number }

export interface Transcript {
  items: Item[]
  lastSeq: number
  firstSeq: number | null
  running: string | null // the run going on now
  tokens: number // used by it so far
}

export const EMPTY: Transcript = { items: [], lastSeq: 0, firstSeq: null, running: null, tokens: 0 }

const text = (value: unknown) => (typeof value === 'string' ? value : '')
const number = (value: unknown) => (typeof value === 'number' ? value : 0)

export function totalTokens(usage: Partial<Usage> | null | undefined): number {
  if (!usage) return 0
  return (
    number(usage.input_tokens) + number(usage.output_tokens) +
    number(usage.cache_read_input_tokens) + number(usage.cache_creation_input_tokens)
  )
}

export const apply = (before: Transcript, events: SeawallEvent[]): Transcript => events.reduce(applyOne, before)

function applyOne(before: Transcript, event: SeawallEvent): Transcript {
  if (event.seq <= before.lastSeq) return before // seen already
  const items = [...before.items]
  const after: Transcript = { ...before, items, lastSeq: event.seq, firstSeq: before.firstSeq ?? event.seq }
  const data = event.data
  const key = String(event.seq)
  const last = items[items.length - 1]

  switch (event.type) {
    case 'run.started':
      after.running = text(data.run_id)
      after.tokens = 0
      items.push({ kind: 'user', key, text: text(data.text) })
      break
    case 'assistant.delta':
      if (last?.kind === 'assistant' && !last.done) items[items.length - 1] = { ...last, text: last.text + text(data.text) }
      else items.push({ kind: 'assistant', key, text: text(data.text), done: false })
      break
    case 'assistant.message': {
      after.tokens += totalTokens(data.usage as Partial<Usage>)
      // The whole text of the turn; the pieces before it were only a preview.
      const whole = text(data.text)
      const preview = last?.kind === 'assistant' && !last.done ? last : null
      if (preview) items.pop()
      if (whole.trim()) items.push({ kind: 'assistant', key: preview?.key ?? key, text: whole, done: true })
      break
    }
    case 'tool.started':
      items.push({
        kind: 'tool', key, name: text(data.tool_name), input: (data.tool_input ?? {}) as Record<string, unknown>,
        output: null, failed: false, denied: false,
      })
      break
    case 'tool.completed': {
      // Tools that run side by side finish in any order; of two with one name, the first is meant.
      const at = items.findIndex((item) => item.kind === 'tool' && item.output === null && item.name === data.tool_name)
      const tool = items[at]
      if (tool?.kind === 'tool') {
        items[at] = { ...tool, output: text(data.output), failed: data.is_error === true, denied: data.denied === true }
      }
      break
    }
    case 'approval.requested':
      items.push({
        kind: 'approval', key, id: text(data.id), tool: text(data.tool_name), summary: text(data.summary), risk: text(data.risk),
        reasons: Array.isArray(data.risk_reasons) ? data.risk_reasons.map(String) : [], status: 'pending', askedAt: number(data.created_at),
      })
      break
    case 'approval.resolved':
      items.forEach((item, at) => {
        if (item.kind === 'approval' && item.id === data.id) items[at] = { ...item, status: text(data.status) }
      })
      break
    case 'error':
      items.push({ kind: 'notice', key, text: text(data.message) })
      break
    case 'compact':
      if (data.phase === 'compact_end') items.push({ kind: 'notice', key, text: '已压缩较早的对话' })
      break
    case 'run.finished':
      after.running = null
      after.tokens = 0
      // The same error, once raw and once as the reason of the end: the end explains it better.
      if (last?.kind === 'notice' && data.stop_reason === 'error' && text(data.detail) && last.text.includes(text(data.detail))) items.pop()
      items.forEach((item, at) => {
        if (item.kind === 'assistant' && !item.done) items[at] = { ...item, done: true }
        if (item.kind === 'approval' && item.status === 'pending') items[at] = { ...item, status: 'cancelled' }
        if (item.kind === 'tool' && item.output === null) items[at] = { ...item, output: '', failed: true }
      })
      items.push({
        kind: 'end', key, reason: text(data.stop_reason), detail: text(data.detail),
        tokens: totalTokens(data.usage as Partial<Usage>), seconds: number(data.duration_seconds),
      })
      break
  }
  return after
}

/** A conversation whose events were deleted after a while, from what the model remembers of it. */
export function fromHistory(messages: StoredMessage[]): Item[] {
  const items: Item[] = []
  messages.forEach((message, m) =>
    message.content.forEach((block, b) => {
      const key = `old-${m}-${b}`
      if (block.type === 'text' && block.text?.trim()) {
        items.push(message.role === 'user' ? { kind: 'user', key, text: block.text } : { kind: 'assistant', key, text: block.text, done: true })
      } else if (block.type === 'tool_use') {
        items.push({ kind: 'tool', key, name: block.name ?? '', input: block.input ?? {}, output: null, failed: false, denied: false })
      } else if (block.type === 'tool_result') {
        const at = items.findIndex((item) => item.kind === 'tool' && item.output === null)
        const tool = items[at]
        if (tool?.kind === 'tool') items[at] = { ...tool, output: text(block.content), failed: block.is_error === true }
      }
    }),
  )
  return items
}

// --- how it is laid out ---------------------------------------------------------------------------

export type ToolItem = Extract<Item, { kind: 'tool' }>
export type Question = Extract<Item, { kind: 'approval' }>
export type Block =
  | Extract<Item, { kind: 'user' | 'assistant' | 'notice' }>
  | { kind: 'steps'; key: string; steps: ToolItem[] }
  | { kind: 'question'; key: string; question: Question; step: ToolItem | null }
  | (Extract<Item, { kind: 'end' }> & { answer: string; written: string[] })

/**
 * Tools that follow each other become one block, which the page shows as a single line. A question is a
 * block of its own as long as it waits; afterwards the tool itself shows how it went.
 */
export function layOut(items: Item[]): Block[] {
  const blocks: Block[] = []
  let answer = ''
  let written: string[] = []
  for (const item of items) {
    const last = blocks[blocks.length - 1]
    if (item.kind === 'tool') {
      if (last?.kind === 'steps') last.steps.push(item)
      else blocks.push({ kind: 'steps', key: item.key, steps: [item] })
      const { path } = item.input
      if (['write_file', 'edit_file'].includes(item.name) && item.output !== null && !item.failed && !item.denied && typeof path === 'string') {
        written = [...written.filter((other) => other !== path), path]
      }
    } else if (item.kind === 'approval') {
      if (item.status !== 'pending') continue
      const step = items.findLast((other): other is ToolItem => other.kind === 'tool' && other.output === null && other.name === item.tool)
      if (step && last?.kind === 'steps') { // the question shows it; it joins the others once it is answered
        last.steps = last.steps.filter((other) => other !== step)
        if (last.steps.length === 0) blocks.pop()
      }
      blocks.push({ kind: 'question', key: item.key, question: item, step: step ?? null })
    } else if (item.kind === 'end') {
      blocks.push({ ...item, answer, written })
      answer = ''
      written = []
    } else {
      if (item.kind === 'user') { answer = ''; written = [] }
      if (item.kind === 'assistant') answer = item.text
      blocks.push(item)
    }
  }
  return blocks
}

// --- files sent along with a message --------------------------------------------------------------

/** Files are uploaded to the workspace, and the message says where they are. */
export const withFiles = (text: string, paths: string[]) => (paths.length ? `${text}\n\n附件：${paths.map((path) => `\`${path}\``).join(' ')}` : text)

export function splitFiles(message: string): { text: string; files: string[] } {
  const found = /\n\n附件：((?:`[^`\n]+` ?)+)$/.exec(message)
  if (!found) return { text: message, files: [] }
  return { text: message.slice(0, found.index), files: [...found[1]!.matchAll(/`([^`]+)`/g)].map((match) => match[1]!) }
}
