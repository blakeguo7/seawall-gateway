// The event stream of a run, which goes on where it stopped when the connection breaks.

import { ApiError, toError } from './api'

export interface SeawallEvent { seq: number; ts: number; type: string; data: Record<string, unknown> }

/** Cuts a stream of text into Server-Sent Events. Feed it pieces as they arrive, of any size. */
export class SseParser {
  private rest = ''

  push(piece: string): SeawallEvent[] {
    this.rest += piece
    const events: SeawallEvent[] = []
    // A blank line ends an event. A lone \r at the end may be half of a line break: leave it for later.
    for (;;) {
      const end = /\r\n\r\n|\n\n|\r\r(?!$)/.exec(this.rest)
      if (!end) return events
      const block = this.rest.slice(0, end.index)
      this.rest = this.rest.slice(end.index + end[0].length)
      const data = block
        .split(/\r\n|\n|\r/)
        .filter((line) => line.startsWith('data:'))
        .map((line) => line.slice(5).replace(/^ /, ''))
        .join('\n')
      if (data) events.push(JSON.parse(data) as SeawallEvent)
    }
  }
}

export interface Following {
  session: string
  run: string
  after: number // the number of the last event already seen
  signal: AbortSignal
  onEvents: (events: SeawallEvent[]) => void
  onConnection: (connected: boolean) => void
}

const WAITS = [500, 1000, 2000, 5000, 10000]

/** Resolves when the run has ended (or its events are gone). Rejects on an error that waiting does not cure. */
export async function followRun(f: Following): Promise<void> {
  let after = f.after
  let failures = 0
  while (!f.signal.aborted) {
    let ended = false
    try {
      const url = `/v1/sessions/${f.session}/events?after=${after}&until_run=${f.run}`
      const response = await fetch(url, { credentials: 'same-origin', signal: f.signal })
      if (!response.ok) throw await toError(response)
      f.onConnection(true)
      const parser = new SseParser()
      const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader()
      for (;;) {
        const { done, value } = await reader.read()
        if (done) break
        const events = parser.push(value).filter((event) => event.seq > after)
        if (events.length === 0) continue
        failures = 0
        after = events[events.length - 1]!.seq
        f.onEvents(events)
        ended ||= events.some((event) => event.type === 'run.finished' && event.data.run_id === f.run)
      }
      if (ended || (await isOver(f))) return
    } catch (error) {
      if (f.signal.aborted) return
      if (error instanceof ApiError && !isPassing(error)) throw error
    }
    f.onConnection(false)
    await pause(WAITS[Math.min(failures++, WAITS.length - 1)]!, f.signal)
  }
}

/** The stream closed without the run's last event: either the connection broke, or the run is long over. */
async function isOver(f: Following): Promise<boolean> {
  const response = await fetch(`/v1/sessions/${f.session}/runs?limit=20`, { credentials: 'same-origin', signal: f.signal })
  if (!response.ok) throw await toError(response)
  const { runs } = (await response.json()) as { runs: { id: string; finished_at: number | null }[] }
  const run = runs.find((candidate) => candidate.id === f.run)
  // Just ended: its last event may still be on its way, so look once more.
  return !run || (run.finished_at !== null && Date.now() / 1000 - run.finished_at > 5)
}

const isPassing = (error: ApiError) => error.status === 0 || error.status === 429 || error.status >= 500

const pause = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms)
    signal.addEventListener('abort', () => { clearTimeout(timer); resolve() }, { once: true })
  })
