import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest'
import { ApiError } from './api'
import { followRun, type SeawallEvent, SseParser } from './stream'

const sse = (seq: number, type: string, data: object = {}) =>
  `id: ${seq}\r\nevent: ${type}\r\ndata: ${JSON.stringify({ seq, ts: 0, type, data: { run_id: 'r', ...data } })}\r\n\r\n`

describe('SseParser', () => {
  const text = `: ping\r\n\r\n${sse(1, 'a', { text: '你好\n\n' })}${sse(2, 'b')}`
  test('finds the events wherever the pieces are cut', () => {
    for (let cut = 0; cut <= text.length; cut++) {
      const parser = new SseParser()
      const found = [...parser.push(text.slice(0, cut)), ...parser.push(text.slice(cut))]
      expect(found.map((e) => e.seq), `cut at ${cut}`).toEqual([1, 2])
      expect(found[0]!.data.text).toBe('你好\n\n')
    }
  })
  test('takes plain line breaks too, and waits for the end of an event', () => {
    const parser = new SseParser()
    expect(parser.push(sse(1, 'a').replaceAll('\r', '').slice(0, -1))).toEqual([])
    expect(parser.push('\n')).toHaveLength(1)
  })
})

describe('followRun', () => {
  const answers: (() => Response | Promise<Response>)[] = []
  const asked: string[] = []
  beforeEach(() => {
    vi.useFakeTimers()
    answers.length = asked.length = 0
    vi.stubGlobal('fetch', async (url: string) => {
      asked.push(url)
      const answer = answers.shift()
      if (!answer) throw new Error(`nothing prepared for ${url}`)
      return answer()
    })
  })
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

  const stream = (...parts: string[]) => () => new Response(parts.join(''))
  const cutOff = (part: string) => () => {
    let sent = false
    return new Response(new ReadableStream({
      pull(controller) {
        if (sent) controller.error(new TypeError('network error'))
        else { controller.enqueue(new TextEncoder().encode(part)); sent = true }
      },
    }))
  }
  const refused = (status: number, code: string) => () => Response.json({ error: { code, message: '' } }, { status })
  const runs = (finished_at: number | null) => () => Response.json({ runs: [{ id: 'r', finished_at }] })

  async function follow(after = 0) {
    const seen: SeawallEvent[] = []
    const connection: boolean[] = []
    const done = followRun({
      session: 's', run: 'r', after, signal: new AbortController().signal,
      onEvents: (events) => seen.push(...events), onConnection: (up) => connection.push(up),
    })
    done.catch(() => {})
    await vi.runAllTimersAsync()
    return { done, seen: seen.map((e) => e.seq), connection }
  }

  test('ends with the run', async () => {
    answers.push(stream(sse(1, 'run.started'), sse(2, 'run.finished')))
    const { done, seen } = await follow()
    await done
    expect(seen).toEqual([1, 2])
    expect(asked).toEqual(['/v1/sessions/s/events?after=0&until_run=r'])
  })

  test('goes on after the last event it saw when the connection breaks', async () => {
    answers.push(cutOff(sse(4, 'a') + sse(5, 'b')), refused(502, 'room_unavailable'), () => { throw new TypeError('offline') },
      stream(sse(5, 'b'), sse(6, 'run.finished')))
    const { done, seen, connection } = await follow(3)
    await done
    expect(seen).toEqual([4, 5, 6]) // number 5 came twice and counts once
    expect(asked.map((url) => /after=(\d+)/.exec(url)![1])).toEqual(['3', '5', '5', '5'])
    expect(connection).toEqual([true, false, false, false, true])
  })

  test('goes on when the stream was closed early while the run is still going', async () => {
    answers.push(stream(sse(1, 'a')), runs(null), stream(sse(2, 'run.finished')))
    const { done, seen } = await follow()
    await done
    expect(seen).toEqual([1, 2])
  })

  test('stops when the events of a run that ended long ago are gone', async () => {
    answers.push(stream(''), runs(1))
    const { done, seen } = await follow()
    await done
    expect(seen).toEqual([])
  })

  test('gives up on an error that waiting does not cure', async () => {
    answers.push(refused(401, 'not_logged_in'))
    const { done } = await follow()
    await expect(done).rejects.toBeInstanceOf(ApiError)
    expect(asked).toHaveLength(1)
  })
})
