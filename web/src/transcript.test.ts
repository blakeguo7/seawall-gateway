import { describe, expect, test } from 'vitest'
import type { SeawallEvent } from './stream'
import { apply, EMPTY, fromHistory, type Item, layOut, splitFiles, withFiles } from './transcript'

/** Events numbered from 1, as Seawall sends them. */
const events = (...list: [string, Record<string, unknown>][]): SeawallEvent[] =>
  list.map(([type, data], i) => ({ seq: i + 1, ts: 0, type, data: { run_id: 'r1', ...data } }))
const brief = (items: Item[]) => items.map((item) => [item.kind, 'text' in item ? item.text : 'status' in item ? item.status : ''])

const RUN = events(
  ['run.started', { text: 'hi' }],
  ['assistant.delta', { text: 'Let me ' }],
  ['assistant.delta', { text: 'look.' }],
  ['assistant.message', { text: 'Let me look.' }],
  ['tool.started', { tool_name: 'bash', tool_input: { command: 'ls' } }],
  ['approval.requested', { id: 'a1', tool_name: 'bash', summary: 'ls', risk: 'low', risk_reasons: ['x'], created_at: 5 }],
  ['approval.resolved', { id: 'a1', status: 'approved' }],
  ['tool.completed', { tool_name: 'bash', output: 'a.txt', is_error: false, denied: false }],
  ['assistant.delta', { text: 'One file.' }],
  ['assistant.message', { text: 'One file.' }],
  ['run.finished', { stop_reason: 'completed', detail: '', duration_seconds: 2, usage: { input_tokens: 10, output_tokens: 5, cache_read_input_tokens: 85 } }],
)

describe('a run', () => {
  test('becomes a conversation', () => {
    const { items, running, lastSeq } = apply(EMPTY, RUN)
    expect(brief(items)).toEqual([
      ['user', 'hi'], ['assistant', 'Let me look.'], ['tool', ''], ['approval', 'approved'], ['assistant', 'One file.'], ['end', ''],
    ])
    expect(items[2]).toMatchObject({ name: 'bash', output: 'a.txt', failed: false })
    expect(items[5]).toMatchObject({ reason: 'completed', tokens: 100 })
    expect([running, lastSeq]).toEqual([null, 11])
  })

  test('looks the same however its events arrive, and when some arrive twice', () => {
    const whole = apply(EMPTY, RUN)
    expect(RUN.reduce((t, event) => apply(t, [event]), EMPTY)).toEqual(whole)
    expect(apply(apply(EMPTY, RUN.slice(0, 6)), RUN.slice(2))).toEqual(whole)
  })

  test('shows what is being written before it is finished', () => {
    const { items, running } = apply(EMPTY, RUN.slice(0, 3))
    expect(items[1]).toMatchObject({ kind: 'assistant', text: 'Let me look.', done: false })
    expect(running).toBe('r1')
  })

  test('counts the tokens as they are used', () => {
    const usage = { input_tokens: 10, output_tokens: 5 }
    const going = events(['run.started', { text: 'hi' }], ['assistant.message', { text: 'a', usage }], ['assistant.message', { text: 'b', usage }])
    expect(apply(EMPTY, going).tokens).toBe(30)
    expect(apply(EMPTY, RUN).tokens).toBe(0) // from then on, the session's total has them
  })

  test('leaves nothing open when it is stopped half way', () => {
    const { items } = apply(EMPTY, events(
      ['run.started', { text: 'hi' }], ['assistant.delta', { text: 'I wi' }],
      ['tool.started', { tool_name: 'bash', tool_input: {} }], ['approval.requested', { id: 'a1', tool_name: 'bash' }],
      ['run.finished', { stop_reason: 'interrupted' }],
    ))
    expect(items[1]).toMatchObject({ done: true })
    expect(items[2]).toMatchObject({ output: '', failed: true })
    expect(items[3]).toMatchObject({ status: 'cancelled' })
  })

  test('says an error once', () => {
    const { items } = apply(EMPTY, events(
      ['error', { message: 'API error: Error code: 402 - Insufficient Balance' }],
      ['run.finished', { stop_reason: 'error', detail: 'Error code: 402 - Insufficient Balance' }],
    ))
    expect(brief(items)).toEqual([['end', '']])
    const other = apply(EMPTY, events(['error', { message: 'something else' }], ['run.finished', { stop_reason: 'error', detail: 'x y' }]))
    expect(brief(other.items)).toEqual([['notice', 'something else'], ['end', '']])
  })

  test('two tools of one name are told apart by their order', () => {
    const { items } = apply(EMPTY, events(
      ['tool.started', { tool_name: 'read_file', tool_input: { path: 'a' } }], ['tool.started', { tool_name: 'read_file', tool_input: { path: 'b' } }],
      ['tool.completed', { tool_name: 'read_file', output: 'A' }], ['tool.completed', { tool_name: 'read_file', output: 'B' }],
    ))
    expect(items.map((item) => item.kind === 'tool' && [item.input.path, item.output])).toEqual([['a', 'A'], ['b', 'B']])
  })

  test('a turn that only calls tools leaves no empty bubble', () => {
    expect(apply(EMPTY, events(['assistant.delta', { text: ' ' }], ['assistant.message', { text: '' }])).items).toEqual([])
  })
})

test('an old conversation is rebuilt from what the model remembers', () => {
  const items = fromHistory([
    { role: 'user', content: [{ type: 'text', text: 'hi' }] },
    { role: 'assistant', content: [{ type: 'text', text: 'look' }, { type: 'tool_use', name: 'bash', input: { command: 'ls' } }] },
    { role: 'user', content: [{ type: 'tool_result', content: 'a.txt' }] },
  ])
  expect(brief(items)).toEqual([['user', 'hi'], ['assistant', 'look'], ['tool', '']])
  expect(items[2]).toMatchObject({ output: 'a.txt' })
})

describe('the layout', () => {
  const kinds = (list: SeawallEvent[]) => layOut(apply(EMPTY, list).items).map((block) => block.kind)
  const tool = (name: string, input: object, output?: object): [string, Record<string, unknown>][] => [
    ['tool.started', { tool_name: name, tool_input: input }],
    ...(output ? [['tool.completed', { tool_name: name, output: '', ...output }] as [string, Record<string, unknown>]] : []),
  ]

  test('shows tools in a row as one line, and answered questions not at all', () => {
    expect(kinds(RUN)).toEqual(['user', 'assistant', 'steps', 'assistant', 'end'])
    const [, , steps] = layOut(apply(EMPTY, events(
      ['run.started', { text: 'hi' }], ['assistant.message', { text: 'a' }], ...tool('bash', { command: '1' }, {}), ...tool('bash', { command: '2' }, {}),
    )).items)
    expect(steps).toMatchObject({ kind: 'steps', steps: [{ input: { command: '1' } }, { input: { command: '2' } }] })
  })

  test('shows a question as long as it waits, with the whole command', () => {
    const blocks = layOut(apply(EMPTY, RUN.slice(0, 6)).items)
    expect(blocks.map((block) => block.kind)).toEqual(['user', 'assistant', 'question'])
    expect(blocks[2]).toMatchObject({ step: { input: { command: 'ls' } } })
  })

  test('ends a run with its answer and the files it wrote', () => {
    const blocks = layOut(apply(EMPTY, events(
      ['run.started', { text: 'hi' }],
      ...tool('write_file', { path: 'a.txt' }, {}), ...tool('edit_file', { path: 'a.txt' }, {}), ...tool('write_file', { path: 'no.txt' }, { denied: true }),
      ...tool('write_file', { path: 'b.txt' }, {}), ...tool('read_file', { path: 'c.txt' }, {}),
      ['assistant.message', { text: 'done' }], ['run.finished', { stop_reason: 'completed' }],
      ['run.started', { text: 'and now' }], ['run.finished', { stop_reason: 'completed' }],
    )).items)
    const ends = blocks.filter((block) => block.kind === 'end')
    expect(ends).toMatchObject([{ answer: 'done', written: ['a.txt', 'b.txt'] }, { answer: '', written: [] }])
  })
})

test('files travel inside the message and are taken out again for display', () => {
  expect(splitFiles(withFiles('look at this', ['a b.txt', '数据.csv']))).toEqual({ text: 'look at this', files: ['a b.txt', '数据.csv'] })
  expect(withFiles('hi', [])).toBe('hi')
  for (const plain of ['hi', 'hi\n\n附件：none', '附件：`a`']) expect(splitFiles(plain)).toEqual({ text: plain, files: [] })
})
