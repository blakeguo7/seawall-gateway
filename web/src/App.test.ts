import { expect, test } from 'vitest'
import type { Session } from './api'
import { group } from './App'

test('conversations are grouped by age, newest first', () => {
  const now = new Date(2026, 11, 30, 9, 0)
  const at = (id: string, ...when: [number, number, number, number]) => ({ id, updated_at: new Date(...when).getTime() / 1000 }) as Session
  const groups = group([at('old', 2026, 9, 1, 0), at('morning', 2026, 11, 30, 1), at('week', 2026, 11, 25, 0), at('evening', 2026, 11, 29, 23), at('now', 2026, 11, 30, 8)], now)
  expect(groups.map(([name, list]) => [name, list.map((s) => s.id)])).toEqual([
    ['今天', ['now', 'morning']], ['昨天', ['evening']], ['7 天内', ['week']], ['更早', ['old']],
  ])
  expect(group([], now)).toEqual([])
})
