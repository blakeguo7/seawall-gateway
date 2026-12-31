// What went wrong, in few words, and the names of what the agent does.

import { ApiError } from './api'

const BY_CODE: Record<string, string> = {
  offline: '网络连接失败',
  not_logged_in: '登录已过期',
  bad_credentials: '用户名或密码错误',
  bad_invite: '邀请码无效',
  username_taken: '用户名已被使用',
  too_many_requests: '操作太频繁，请稍后再试',
  too_many_streams: '打开的窗口太多',
  no_key: '请先连接模型',
  bad_key: 'API key 格式不对',
  key_needed: '请填写 API key',
  key_refused: 'API key 无效',
  provider_unreachable: '暂时无法连接服务商，请稍后再试',
  region_refused: '服务商不支持服务器所在的地区',
  bad_host: '域名格式不对，例如 docs.python.org',
  busy: '任务运行中，请稍后再试',
  all_rooms_taken: '当前使用人数已满，请稍后再试',
  room_failed: '启动失败，请稍后再试',
  room_unavailable: '连接中断，请重试',
  overloaded: '繁忙，请稍后再试',
  message_too_long: '消息太长',
  file_too_large: '文件不能超过 50 MB',
  body_too_large: '文件不能超过 50 MB',
  disk_full: '空间已满',
  file_exists: '文件已存在',
  path_protected: '无法访问该文件',
  already_resolved: '已处理',
  session_limit: '对话数量已达上限',
  unattended_disabled: '管理员已停用自动模式',
  not_found: '内容不存在或已删除',
}

const FIELDS: Record<string, string> = {
  username: '用户名需为 3–32 位字母、数字、下划线或短横线',
  password: '密码至少 10 位',
  new: '新密码至少 10 位',
  model: '模型名称格式不对',
  hosts: '最多添加 20 个网站',
}

export function explain(error: unknown): string {
  if (!(error instanceof ApiError)) return '出错了，请刷新页面'
  if (error.code === 'invalid_request') return FIELDS[error.message.split(/[:.]/)[0] ?? ''] ?? '填写有误'
  return BY_CODE[error.code] ?? `出错了，请稍后再试（${error.code}）`
}

export interface Ending { text: string; bad?: boolean; toModel?: boolean }

/** Why a run ended. `detail` is in English and, when the model failed, in the provider's own words. */
export function explainEnding(reason: string, detail: string): Ending {
  switch (reason) {
    case 'completed': return { text: '' }
    case 'interrupted': return { text: /server/.test(detail) ? '任务中断，请重新发送' : '已停止' }
    case 'max_turns': return { text: '步骤较多，已暂停。回复“继续”接着做' }
    case 'time_limit': return { text: '运行超时，已停止' }
    case 'token_limit':
    case 'budget_exceeded': return { text: '对话用量已达上限，请新建对话' }
    case 'loop_detected': return { text: '一直在重复同一步，已停止' }
  }
  return { bad: true, ...(modelProblem(detail) ?? { text: '出错了，请重试' }) }
}

function modelProblem(detail: string): Ending | null {
  // These two are Seawall's own words, for what Claude and OpenAI report without an error.
  if (/declined to answer/.test(detail)) return { text: '模型拒绝回答，请换个说法' }
  if (/cut off after/.test(detail)) return { text: '回答太长，没有写完，请把任务拆小一些' }
  if (/country, region|request not allowed/i.test(detail)) return { text: '服务商不支持服务器所在的地区', toModel: true }
  // Balance first: some providers send it with a code that otherwise means "too many requests".
  if (/\b402\b|insufficient|balance|arrear|overdue|quota|余额|欠费|资源包|\b1113\b/i.test(detail)) return { text: '账户余额不足', toModel: true }
  if (/\b40[13]\b|authenticat|invalid.{0,20}key|unauthorized|令牌|no usable model credentials/i.test(detail)) return { text: 'API key 无效', toModel: true }
  if (/\b429\b|rate.?limit|too many requests/i.test(detail)) return { text: '服务商限流，请稍后再试' }
  if (/\b404\b|model.{0,40}(not|exist|found)|(unknown|invalid|unsupported).{0,20}model|模型不存在/i.test(detail)) return { text: '模型不可用', toModel: true }
  if (/context.{0,20}(length|window)|too long|maximum.{0,20}token/i.test(detail)) return { text: '对话太长，请新建对话' }
  if (/connect|timed? ?out|\b5\d\d\b|unavailable/i.test(detail)) return { text: '暂时无法连接服务商，请稍后再试' }
  return null
}

// --- what the agent does --------------------------------------------------------------------------

export type Act = 'run' | 'edit' | 'read' | 'search' | 'visit' | 'other'
const ACTS: Record<string, Act> = {
  bash: 'run', task_create: 'run', write_file: 'edit', edit_file: 'edit', notebook_edit: 'edit', read_file: 'read',
  grep: 'search', glob: 'search', web_search: 'search', web_fetch: 'visit',
}
const WORDS: Record<Act, { one: string; many: (count: number) => string }> = {
  run: { one: '运行', many: (n) => `运行 ${n} 条命令` },
  edit: { one: '编辑', many: (n) => `编辑 ${n} 个文件` },
  read: { one: '查看', many: (n) => `查看 ${n} 个文件` },
  search: { one: '搜索', many: (n) => `搜索 ${n} 次` },
  visit: { one: '访问', many: (n) => `访问 ${n} 个网页` },
  other: { one: '', many: (n) => `其他 ${n} 步` },
}
const OTHERS: Record<string, string> = { todo_write: '更新计划', agent: '分派子任务', task_output: '查看后台任务', task_list: '查看后台任务', task_stop: '停止后台任务' }

export const actOf = (tool: string): Act => ACTS[tool] ?? 'other'

export interface Step { name: string; input: Record<string, unknown> }

/** What a tool works on: a command, a path, an address. */
export function aim({ input }: Step): string {
  const { command, path, pattern, query, url } = input
  return ([command, path, pattern, query, url].find((value) => typeof value === 'string') as string | undefined) ?? ''
}

export function describe(step: Step): string {
  const act = actOf(step.name)
  if (act === 'other') return OTHERS[step.name] ?? step.name
  const target = aim(step).replace(/^https?:\/\//, '').replace(/\s+/g, ' ')
  return `${WORDS[act].one} ${target}`.trim()
}

/** One line for a row of steps: "运行 3 条命令，编辑 1 个文件". */
export function summarize(steps: Step[]): string {
  if (steps.length === 1) return describe(steps[0]!)
  const counts = new Map<Act, number>()
  for (const step of steps) counts.set(actOf(step.name), (counts.get(actOf(step.name)) ?? 0) + 1)
  return [...counts].map(([act, count]) => WORDS[act].many(count)).join('，')
}

export const question = (tool: string): string =>
  ({ run: '运行这条命令？', edit: '修改这个文件？', visit: '访问这个网页？', read: '查看这个文件？', search: '进行搜索？', other: `使用 ${tool}？` })[actOf(tool)]
