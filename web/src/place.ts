// Which page is shown is in the address after "#", so that "back" and reloading work:
// #/chat/<id>, #/files/<path>, #/settings

import { useEffect, useState } from 'react'

export const go = (place: string) => { location.hash = `#/${place}` }

export function readPlace(hash: string): [page: string, detail: string] {
  const [page = '', ...rest] = hash.replace(/^#\/?/, '').split('/')
  try {
    return [page || 'chat', decodeURIComponent(rest.join('/'))]
  } catch {
    return ['chat', ''] // someone typed a stray "%" into the address
  }
}

export function usePlace() {
  const [place, setPlace] = useState(() => readPlace(location.hash))
  useEffect(() => {
    const update = () => setPlace(readPlace(location.hash))
    addEventListener('hashchange', update)
    return () => removeEventListener('hashchange', update)
  }, [])
  return place
}

const ROOT = '/home/agent/workspace'

/** Where a file the agent named lies in the workspace; null if it is somewhere else. */
export function inWorkspace(path: string, cwd: string): string | null {
  const parts: string[] = []
  for (const part of (path.startsWith('/') ? path : `${cwd}/${path}`).split('/')) {
    if (part === '..') parts.pop()
    else if (part && part !== '.') parts.push(part)
  }
  const whole = `/${parts.join('/')}`
  return whole.startsWith(`${ROOT}/`) ? whole.slice(ROOT.length + 1) : null
}
