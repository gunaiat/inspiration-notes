import assert from 'node:assert/strict'
import test from 'node:test'
import { appendAnswer, chatApi } from '../build/tests/chatApi.js'

const account = 'qa@example.com'
const note = { id: 'n/x', updated_at: '2026-01-01T00:00:00Z', content: '整篇笔记不应重复传输' }
const input = { question: '为什么？', selection: '正文片段' }
const turn = {
  id: 'turn1', ...input, model: 'example', created_at: note.updated_at, answer: '因为如此 [3]。',
  citations: [{ id: 3, kind: 'transcript', text: '讲者的证据', seconds: 0 }],
}
const delta = { type: 'delta', text: turn.answer }
const headers = { 'Content-Type': 'application/x-ndjson; charset=utf-8' }
const lines = (...items) => items.map(item => JSON.stringify(item)).join('\n')
const reader = new AbortController().signal

test('read, stream and clear only one note, passing account, saved revision and model guards', async t => {
  const bytes = new TextEncoder().encode(lines(delta, { type: 'done', turn }))
  const stream = new ReadableStream({ start(controller) {
    // Split a UTF-8 code point and leave the last NDJSON item without a newline.
    const cut = bytes.indexOf(0xe5) + 1
    controller.enqueue(bytes.slice(0, cut))
    controller.enqueue(bytes.slice(cut))
    controller.close()
  } })
  const responses = [Response.json([turn]), new Response(stream, { headers }), new Response(null, { status: 204 })]
  const fetch = t.mock.method(globalThis, 'fetch', async () => responses.shift())
  assert.deepEqual(await chatApi.history(account, note.id, reader), [turn])
  const deltas = []
  const done = await chatApi.ask(account, note, { ...input, private: 'ignore' }, 7, reader, text => deltas.push(text), 0)
  assert.deepEqual(done, turn)
  assert.deepEqual(deltas, [turn.answer])
  await chatApi.clear(account, note.id, reader)
  const requests = fetch.mock.calls.map(({ arguments: [url, opts] }) => {
    assert.equal(url, '/api/notes/n%2Fx/chat')
    assert.equal(opts.cache, 'no-store')
    assert.equal(opts.credentials, 'same-origin')
    assert.equal(opts.headers.get('X-Expected-Account'), account)
    return opts
  })
  assert.deepEqual(requests.map(req => req.method), ['GET', 'POST', 'DELETE'])
  assert.equal(requests[1].headers.get('X-Expected-Model-Version'), '7')
  assert.deepEqual(JSON.parse(requests[1].body), { ...input, expected_updated_at: note.updated_at, expected_source_version: 0 })
})

test('interrupted and malformed replies cannot become saved answers', async t => {
  const responses = [
    new Response(lines(delta), { headers }),
    new Response(lines(delta, { type: 'done', turn: { ...turn, citations: [{}] } }), { headers }),
    new Response(lines({ type: 'error', message: '模型服务不可用' }), { headers }),
    Response.json([{ ...turn, citations: [{ ...turn.citations[0], seconds: -1 }] }]),
  ]
  t.mock.method(globalThis, 'fetch', async () => responses.shift())
  for (const pattern of [/中断/, /格式无效/, /模型服务不可用/]) {
    await assert.rejects(chatApi.ask(account, note, input, 0, reader, () => {}), pattern)
  }
  await assert.rejects(chatApi.history(account, note.id, reader), /问答记录格式无效/)
})

test('stop aborts the open stream without making another paid request', async t => {
  const stop = new AbortController()
  let cancelled = false
  const stream = new ReadableStream({
    start(controller) { controller.enqueue(new TextEncoder().encode(lines(delta) + '\n')) },
    cancel() { cancelled = true },
  })
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response(stream, { headers }))
  await assert.rejects(chatApi.ask(account, note, input, 0, stop.signal, () => stop.abort()), { name: 'AbortError' })
  assert.equal(cancelled, true)
  assert.equal(fetch.mock.callCount(), 1)
})

test('conflicts require explicit action without leaking arbitrary server details or retrying', async t => {
  const conflicts = ['Model changed', 'Account changed', 'Note changed', 'Chat in progress', 'private']
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ detail: conflicts.shift() }, { status: 409 }))
  for (const pattern of [/模型设置已变更/, /当前账号已切换/, /笔记或字幕已在其他页面修改/, /其他回答正在生成/, /问答服务暂时不可用/]) {
    await assert.rejects(chatApi.ask(account, note, input, 0, reader, () => {}), pattern)
  }
  assert.equal(fetch.mock.callCount(), 5)
})

test('append preserves the original body, the answer and its evidence, and prevents duplicate insertions', () => {
  const content = '原文  \n'
  const updated = appendAnswer(content, turn)
  assert.ok(updated.startsWith(content))
  assert.ok(updated.includes(turn.answer))
  assert.ok(updated.includes('> [3] 原文　讲者的证据'))
  assert.equal(appendAnswer(updated, turn), updated)
  assert.throws(() => appendAnswer('a'.repeat(1_000_000), turn), /字数上限/)
})
