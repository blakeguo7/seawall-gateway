import { describe as suite, expect, test } from 'vitest'
import { ApiError } from './api'
import { describe, explain, explainEnding, question, summarize } from './explain'
import { inWorkspace, readPlace } from './place'

suite('why a run failed, from what providers really answer or document', () => {
  test.each([
    // seen with made-up keys
    ['Error code: 401 - Authentication Fails, Your api key: ****-key is invalid (request_id: 0c5692fd)', 'API key 无效'],
    ['Error code: 401 - 令牌已过期或验证不正确', 'API key 无效'],
    ['the server has no usable model credentials (see its log)', 'API key 无效'],
    // from the providers' lists of errors
    ['Error code: 402 - Insufficient Balance', '账户余额不足'],
    ["Error code: 400 - {'code': 'Arrearage', 'message': 'Access denied, please make sure your account is in good standing.'}", '账户余额不足'],
    ["Error code: 429 - {'error': {'code': '1113', 'message': '余额不足或无可用资源包,请充值。'}}", '账户余额不足'],
    ['Error code: 429 - Rate limit reached', '限流'],
    ['Error code: 400 - Model Not Exist', '模型不可用'],
    ["Error code: 404 - The model 'x' does not exist", '模型不可用'],
    ["Error code: 400 - This model's maximum context length is 65536 tokens", '对话太长'],
    ['Connection error.', '无法连接'], ['Request timed out.', '无法连接'], ['Error code: 503 - Service unavailable', '无法连接'],
    ['Error code: 502 - cannot connect to api.deepseek.com', '无法连接'], // the gate
    // Claude and OpenAI
    ["Error code: 401 - {'type': 'error', 'error': {'type': 'authentication_error', 'message': 'invalid x-api-key'}}", 'API key 无效'],
    ["Error code: 400 - {'error': {'message': 'Your credit balance is too low to access the Anthropic API.'}}", '账户余额不足'],
    ["Error code: 429 - {'error': {'message': 'You exceeded your current quota', 'code': 'insufficient_quota'}}", '账户余额不足'],
    ["Error code: 403 - {'error': {'code': 'unsupported_country_region_territory', 'message': 'Country, region, or territory not supported'}}", '地区'],
    ["Error code: 403 - {'error': {'type': 'forbidden', 'message': 'Request not allowed'}}", '地区'],
    ["Error code: 529 - {'error': {'type': 'overloaded_error', 'message': 'Overloaded'}}", '无法连接'],
    ['the model declined to answer this (cyber)', '拒绝'],
    ['the answer was cut off after 32000 output tokens', '太长'],
    ['KeyError: something odd', '请重试'],
  ])('%s', (detail, expected) => {
    const ending = explainEnding('error', detail)
    expect(ending.bad).toBe(true)
    expect(ending.text).toContain(expected)
  })
  test('what the user did or a limit did is not an error', () => {
    expect(explainEnding('completed', '').text).toBe('')
    for (const reason of ['interrupted', 'max_turns', 'time_limit', 'token_limit', 'loop_detected']) {
      expect(explainEnding(reason, '').bad).toBeUndefined()
    }
  })
})

test('errors of the gateway are explained, unknown ones too', () => {
  expect(explain(new ApiError(503, 'all_rooms_taken', ''))).toContain('已满')
  expect(explain(new ApiError(422, 'invalid_request', 'password: String should have at least 10 characters'))).toContain('10 位')
  expect(explain(new ApiError(500, 'internal', ''))).toContain('internal')
  expect(explain(new TypeError('x'))).toContain('刷新')
})

suite('what the agent does, in one line', () => {
  const step = (name: string, input: Record<string, unknown> = {}) => ({ name, input })
  test('a single step says what it works on', () => {
    expect(describe(step('bash', { command: 'python3  table.py\n' }))).toBe('运行 python3 table.py')
    expect(describe(step('web_fetch', { url: 'https://docs.python.org/3/' }))).toBe('访问 docs.python.org/3/')
    expect(describe(step('todo_write'))).toBe('更新计划')
    expect(describe(step('something_new'))).toBe('something_new')
  })
  test('several are counted', () => {
    expect(summarize([step('bash', { command: 'ls' })])).toBe('运行 ls')
    expect(summarize([step('bash'), step('write_file'), step('bash'), step('web_search'), step('x')])).toBe('运行 2 条命令，编辑 1 个文件，搜索 1 次，其他 1 步')
  })
  test('a question names what is about to happen', () => {
    expect(question('bash')).toBe('运行这条命令？')
    expect(question('mcp__x')).toBe('使用 mcp__x？')
  })
})

test('files the agent names are found in the workspace, and nowhere else', () => {
  const cwd = '/home/agent/workspace/demo'
  expect(inWorkspace('a.txt', cwd)).toBe('demo/a.txt')
  expect(inWorkspace('./x/../a.txt', cwd)).toBe('demo/a.txt')
  expect(inWorkspace('/home/agent/workspace/b.txt', cwd)).toBe('b.txt')
  expect(inWorkspace(`${cwd}/.`, cwd)).toBe('demo')
  for (const outside of ['/etc/passwd', '../../x', '/home/agent/workspace-2/x', '/home/agent/workspace']) {
    expect(inWorkspace(outside, cwd), outside).toBeNull()
  }
})

test('the address says which page is shown', () => {
  expect(readPlace('')).toEqual(['chat', ''])
  expect(readPlace('#/chat/abc')).toEqual(['chat', 'abc'])
  expect(readPlace('#/files/a%20b/%E4%B8%AD')).toEqual(['files', 'a b/中'])
  expect(readPlace('#/files/100%')).toEqual(['chat', ''])
})
