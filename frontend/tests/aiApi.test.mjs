import assert from 'node:assert/strict'
import test from 'node:test'
import { aiApi } from '../build/tests/aiApi.js'

const account = 'alice@example.com'
const input = { text: '原文', template: '## 笔记\n{{content}}', instructions: '保留时间戳' }
const model = 'qwen-plus'
const usage = { prompt_tokens: 12, completion_tokens: 7, total_tokens: 19 }
const delta = (text) => JSON.stringify({ type: 'delta', text }) + '\n'
const done = JSON.stringify({ type: 'done', model, usage })
const encoder = new TextEncoder()
const stream = (body) => new Response(body, { headers: { 'Content-Type': 'application/x-ndjson; charset=utf-8' } })
const generate = (onDelta = () => {}, signal = new AbortController().signal) =>
  aiApi.generate(account, input, onDelta, signal, 7)

function mockFetch(t, ...responses) {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    requests.push({ url, ...options })
    const response = responses.shift()
    if (response instanceof Error) throw response
    return response
  })
  t.after(() => {
    for (const request of requests) {
      assert.equal(request.headers.get('X-Expected-Account'), account)
      assert.equal(request.credentials, 'same-origin')
      assert.equal(request.cache, 'no-store')
    }
  })
  return requests
}

test('status returns account usage and rejects malformed counters', async (t) => {
  const status = { configured: true, personal: true, provider_host: 'example.com', asr_configured: false,
    asr_model: 'transcribe-model', asr_host: 'example.com',
    model_version: 7, model, call_limit: null, calls: 2, metered_calls: 1, ...usage }
  const requests = mockFetch(t, Response.json(status), Response.json({ ...status, calls: -1 }),
    Response.json({ ...status, call_limit: 0 }), Response.json({ ...status, call_limit: -1 }))
  const { signal } = new AbortController()
  assert.deepEqual(await aiApi.status(account, signal), status)
  assert.equal(requests[0].url, '/api/ai/status')
  assert.equal(requests[0].method, 'GET')
  assert.equal(requests[0].signal, signal)
  await assert.rejects(aiApi.status(account), /状态/)
  assert.equal((await aiApi.status(account)).call_limit, 0)
  await assert.rejects(aiApi.status(account), /状态/)
})

test('an outdated backend needs a restart, not a new key or an automatic generation request', async (t) => {
  const old = { configured: true, personal: false, provider_host: '', asr_configured: true,
    model_version: 0, model, call_limit: null, calls: 1, metered_calls: 1, ...usage }
  const current = { ...old, asr_host: '系统百炼', asr_model: 'test-asr' }
  const requests = mockFetch(t, Response.json(old), Response.json(current),
    Response.json({ ...old, asr_host: '系统百炼' }), Response.json({ ...old, calls: -1 }))
  await assert.rejects(aiApi.status(account), /后端版本较旧.*重启后端/)
  assert.deepEqual(await aiApi.status(account), current)
  await assert.rejects(aiApi.status(account), /无法读取 AI 服务状态/)
  await assert.rejects(aiApi.status(account), /无法读取 AI 服务状态/)
  assert.equal(requests.length, 4)
  assert.ok(requests.every(({ url, method }) => url === '/api/ai/status' && method === 'GET'))
})

test('generation decodes split UTF-8 and an unterminated final line without losing whitespace', async (t) => {
  const parts = ['# 笔记🎬', '\n\n  保留空格和\u2028换行']
  const bytes = encoder.encode(parts.map(delta).join('\r\n') + done)
  const response = stream(new ReadableStream({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  }))
  const requests = mockFetch(t, response)
  const { signal } = new AbortController()
  const received = []
  assert.deepEqual(await generate((text) => received.push(text), signal), { model, usage })
  assert.deepEqual(received, parts)
  assert.equal(requests[0].url, '/api/ai/generate')
  assert.equal(requests[0].headers.get('X-Expected-Model-Version'), '7')
  assert.equal(requests[0].method, 'POST')
  assert.equal(requests[0].headers.get('Content-Type'), 'application/json')
  assert.deepEqual(JSON.parse(requests[0].body), input)
  assert.equal(requests[0].signal, signal)
})

test('warn before sending drafts to a changed provider', async (t) => {
  mockFetch(t, Response.json({ detail: 'Model changed' }, { status: 409 }))
  await assert.rejects(generate(), /模型设置已在其他页面变更/)
})

test('deltas arrive before completion, and missing metering stays null', async (t) => {
  let writer
  const body = new ReadableStream({ start(controller) { writer = controller } })
  mockFetch(t, stream(body))
  writer.enqueue(encoder.encode(delta('标题')))
  const result = await generate(() => {
    writer.enqueue(encoder.encode(JSON.stringify({ type: 'done', model, usage: null }) + '\n'))
    writer.close()
  })
  assert.deepEqual(result, { model, usage: null })
  assert.equal(body.locked, false)
})

test('partial text never counts as success after errors, malformed events or disconnects', async (t) => {
  const malformed = [
    new Response('<html>'), stream('{"type":"error","message":"private"}'),
    stream('{"private":"unclosed'), stream('{"type":"delta","text":42}\n' + done),
    stream(delta('正文') + JSON.stringify({ type: 'done', model, usage: { ...usage, total_tokens: -1 } })),
    stream(Uint8Array.of(0xe6, 0x96)),
  ]
  mockFetch(t,
    stream(delta('部分') + JSON.stringify({ type: 'error', message: '百炼请求超时，请稍后重试。' })),
    stream(delta('部分')), stream(delta('  ') + done), ...malformed,
  )
  await assert.rejects(generate(), /百炼请求超时/)
  await assert.rejects(generate(), /中断/)
  await assert.rejects(generate(), /有效内容/)
  for (const _ of malformed) await assert.rejects(generate(), /无效/)
})

test('output limits count Unicode code points across events and bound unframed data', async (t) => {
  const maximum = delta('📚'.repeat(32_000))
  mockFetch(t, stream(maximum + done), stream(maximum + delta('超') + done), stream(' '.repeat(600_000)))
  assert.deepEqual(await generate(), { model, usage })
  await assert.rejects(generate(), /32,000/)
  await assert.rejects(generate(), /无效/)
})

test('cancellation stops buffered deltas, releases the stream and skips pre-aborted requests', async (t) => {
  const controller = new AbortController()
  let cancelled = false
  const body = new ReadableStream({
    start(stream) { stream.enqueue(encoder.encode(delta('一') + delta('二') + done)) },
    cancel() { cancelled = true },
  })
  const requests = mockFetch(t, stream(body))
  const received = []
  await assert.rejects(generate((text) => {
    received.push(text)
    controller.abort()
  }, controller.signal), { name: 'AbortError' })
  assert.deepEqual(received, ['一'])
  assert.equal(cancelled, true)
  assert.equal(body.locked, false)
  await assert.rejects(generate(undefined, controller.signal), { name: 'AbortError' })
  assert.equal(requests.length, 1)
})

test('cancellation also interrupts a pending read when the server sends no more data', async (t) => {
  const controller = new AbortController()
  const body = new ReadableStream({
    pull() { setImmediate(() => controller.abort()) },
  }, { highWaterMark: 0 })
  mockFetch(t, stream(body))
  await assert.rejects(generate(undefined, controller.signal), { name: 'AbortError' })
  assert.equal(body.locked, false)
})

test('HTTP and network failures never leak provider details or retry a paid request', async (t) => {
  const cases = [[401, /登录已失效/], [403, /访问环境/], [409, /切换账号/], [422, /原文/], [429, /调用上限/], [503, /尚未配置/]]
  const requests = mockFetch(t, ...cases.map(([status]) => new Response('private', { status })), new Error('private'))
  for (const [, pattern] of cases) await assert.rejects(generate(), pattern)
  await assert.rejects(generate(), /无法连接/)
  assert.equal(requests.length, cases.length + 1)
})
