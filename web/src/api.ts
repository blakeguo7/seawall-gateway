// Talking to the gateway. The browser sends the login cookie by itself; scripts never see it.

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly retryAfter: number | null = null,
  ) {
    super(message)
  }
}

export async function toError(response: Response): Promise<ApiError> {
  const wait = Number(response.headers.get('retry-after')) || null
  try {
    const { error } = await response.json()
    return new ApiError(response.status, String(error.code), String(error.message), wait)
  } catch {
    return new ApiError(response.status, 'http_error', `HTTP ${response.status}`, wait)
  }
}

export async function call<T = void>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, {
      method,
      credentials: 'same-origin',
      headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new ApiError(0, 'offline', 'no connection')
  }
  if (!response.ok) throw await toError(response)
  return (response.status === 204 ? undefined : await response.json()) as T
}

export interface Me { username: string }
export interface Provider { id: string; name: string; example_model: string; key_url: string }
export interface SavedKey { provider: string; model: string; last4: string }
export interface Usage {
  input_tokens: number
  output_tokens: number
  cache_read_input_tokens?: number
  cache_creation_input_tokens?: number
}
export type Mode = 'default' | 'full_auto' // ask before each change, or just do it
export interface Session {
  id: string; title: string | null; cwd: string; state: string; updated_at: number; usage: Usage; spec: { permission_mode: string }
}
export interface Network { mode: 'open' | 'list'; hosts: string[] }
export interface Run { id: string; status: string; finished_at: number | null }
export interface FileEntry { name: string; path: string; type: 'file' | 'directory'; size: number | null; modified_at: number }
export interface Listing { path: string; entries: FileEntry[]; truncated: boolean }

const session = (id: string) => `/v1/sessions/${id}`

export const api = {
  notice: () => call<{ text: string }>('GET', '/api/notice').then((r) => r.text),
  me: () => call<Me>('GET', '/api/me'),
  login: (username: string, password: string) => call<Me>('POST', '/api/login', { username, password }),
  register: (invite: string, username: string, password: string) =>
    call<Me>('POST', '/api/register', { invite, username, password }),
  logout: () => call('POST', '/api/logout'),
  changePassword: (old: string, changed: string) => call('POST', '/api/me/password', { old, new: changed }),
  deleteAccount: (password: string) => call('DELETE', '/api/me', { password }),

  providers: () => call<{ providers: Provider[] }>('GET', '/api/providers').then((r) => r.providers),
  key: () => call<{ key: SavedKey | null }>('GET', '/api/key').then((r) => r.key),
  saveKey: (provider: string, model: string, key?: string) =>
    call<{ key: SavedKey }>('PUT', '/api/key', { provider, model, ...(key ? { key } : {}) }).then((r) => r.key),
  deleteKey: () => call('DELETE', '/api/key'),
  models: (provider: string, key?: string) =>
    call<{ models: string[] }>('POST', '/api/models', { provider, ...(key ? { key } : {}) }).then((r) => r.models),
  network: () => call<Network>('GET', '/api/network'),
  saveNetwork: (network: Network) => call<Network>('PUT', '/api/network', network),

  sessions: () => call<{ sessions: Session[] }>('GET', '/v1/sessions?limit=100').then((r) => r.sessions),
  session: (id: string) => call<Session>('GET', session(id)),
  createSession: (title: string, cwd: string, mode: Mode) =>
    call<Session>('POST', '/v1/sessions', { title, permission_mode: mode, ...(cwd ? { cwd } : {}) }),
  setMode: (id: string, mode: Mode) => call<Session>('PATCH', session(id), { permission_mode: mode }),
  deleteSession: (id: string) => call('DELETE', session(id)),
  latestRun: (id: string) => call<{ runs: Run[] }>('GET', `${session(id)}/runs?limit=1`).then((r) => r.runs[0] ?? null),
  send: (id: string, text: string) => call<{ run_id: string; events_url: string }>('POST', `${session(id)}/messages`, { text }),
  history: (id: string) => call<{ messages: StoredMessage[] }>('GET', `${session(id)}/messages`).then((r) => r.messages),
  interrupt: (id: string) => call('POST', `${session(id)}/interrupt`),
  answer: (id: string, approval: string, approved: boolean) =>
    call('POST', `${session(id)}/approvals/${approval}`, { approved }),

  files: (path: string) => call<Listing>('GET', `/v1/files?path=${encodeURIComponent(path)}`),
}

export interface StoredBlock { type: string; text?: string; name?: string; input?: Record<string, unknown>; content?: unknown; is_error?: boolean }
export interface StoredMessage { role: 'user' | 'assistant'; content: StoredBlock[] }

export const downloadUrl = (path: string) => `/v1/files/content?path=${encodeURIComponent(path)}`

export async function upload(path: string, file: Blob, overwrite: boolean): Promise<void> {
  let response: Response
  try {
    response = await fetch(`${downloadUrl(path)}${overwrite ? '&overwrite=1' : ''}`, {
      method: 'PUT', credentials: 'same-origin', body: file,
    })
  } catch {
    throw new ApiError(0, 'offline', 'no connection')
  }
  if (!response.ok) throw await toError(response)
}
