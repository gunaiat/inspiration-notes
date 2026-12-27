import test from 'node:test'
import assert from 'node:assert/strict'
import { answerNote, knowledgeApi, sessionScope } from '../build/tests/knowledgeApi.js'

const account = 'reader@example.com'
const signal = new AbortController().signal
const passage = { id: 1, note_id: 'n1', title: '原始笔记', text: '原文 [示例](https://example.org)', kind: 'note', seconds: null }
const session = { id: 'a/b', title: '比较', folder_id: null, note_ids: ['n1', 'n2'], updated_at: '2026-01-01' }
const turn = { id: 'turn', question: '比较', answer: '**结论** [1]', model: 'model', citations: [passage], created_at: '2026-01-01' }
const headers = { 'Content-Type': 'application/x-ndjson; charset=utf-8' }
const stream = (...data) => new Response(data.map(item => JSON.stringify(item)).join('\n'), { headers })
function mock(t, ...responses) {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(options.headers.get('X-Expected-Account'), account)
    assert.equal(options.credentials, 'same-origin')
    assert.equal(options.cache, 'no-store')
    requests.push({url, ...options})
    return responses.shift()
  })
  return requests
}

test('folder search stays local and never posts supplied note contents or a model version', async t => {
  const result = { total_notes: 4, results: [passage] }
  const requests = mock(t, Response.json(result))
  assert.deepEqual(await knowledgeApi.search(account, { folderId: 'course', body: 'private' }, ' 比较 ', signal), result)
  assert.equal(requests[0].url, '/api/knowledge/search')
  assert.equal(requests[0].headers.has('X-Expected-Model-Version'), false)
  assert.deepEqual(JSON.parse(requests[0].body), { question: '比较', folder_id: 'course' })
})

test('missing local full text support is distinguishable from missing model configuration', async t => {
  mock(t, Response.json({ detail: '本机 SQLite 未启用 FTS5，请使用支持全文检索的 Python。' }, { status: 503 }),
    Response.json({ detail: '请先在模型设置中配置生成模型。' }, { status: 503 }))
  await assert.rejects(knowledgeApi.search(account, {}, '关键词', signal), /FTS5/)
  await assert.rejects(knowledgeApi.ask(account, {}, '问题', undefined, 1, signal, () => {}), /模型设置/)
})

test('an empty or ambiguous selection cannot fall back to the whole library', async t => {
  const requests = mock(t)
  for (const scope of [{ noteIds: [] }, {noteIds: ['a','a']}, { noteIds: ['a'], folderId: 'f' }, { folderId: '' }]) {
    await assert.rejects(knowledgeApi.ask(account, scope, '比较', undefined, 1, signal, () => {}))
    await assert.rejects(knowledgeApi.search(account, scope, '比较', signal))
  }
  assert.equal(requests.length, 0)
})

test('scoped question streams, restores history, and saves a cited Markdown note', async t => {
  const requests = mock(t, Response.json([session]), stream({type: 'delta', text: '结论'}, {type:'done',session,turn}),
    Response.json([turn]), new Response(null, {status: 204}))
  const [item] = await knowledgeApi.sessions(account, signal)
  assert.deepEqual(sessionScope(item), { noteIds: ['n1','n2'] })
  assert.deepEqual(sessionScope({...item, folder_id:'x',note_ids:[]}), { folderId:'x' })
  assert.deepEqual(sessionScope({...item, note_ids:[]}), {})
  const deltas = []
  const done = await knowledgeApi.ask(account, sessionScope(item), '比较', item.id, 8, signal, d => deltas.push(d))
  assert.deepEqual(done, { session, turn })
  assert.deepEqual(deltas, ['结论'])
  assert.deepEqual(JSON.parse(requests[1].body), { note_ids: session.note_ids, session_id: item.id, question: '比较' })
  assert.equal(requests[1].headers.get('X-Expected-Model-Version'), '8')
  assert.deepEqual(await knowledgeApi.history(account, item.id, signal), [turn])
  await knowledgeApi.remove(account, item.id, signal)
  assert.equal(requests[2].url, '/api/knowledge/sessions/a%2Fb')
  assert.equal(requests[3].method, 'DELETE')
  assert.equal(requests[3].url, requests[2].url)
  const saved = answerNote(turn)
  assert.equal(saved.model, turn.model)
  assert.equal(saved.title, turn.question)
  assert.ok(saved.content.includes(turn.answer))
  assert.ok(saved.content.includes('原始笔记'))
  assert.ok(!saved.content.includes('[示例]('))
})

test('invalid references, changed sources, a mismatched conversation and interrupted streams are rejected', async t => {
  mock(t, Response.json({ total_notes: 1, results: [{...passage,note_id:null}] }),
    Response.json({detail:'Scope changed'},{status:409}), stream({type:'done',turn,session:{...session,id:'other'}}),
    stream({type:'delta',text:'partial'}))
  await assert.rejects(knowledgeApi.search(account, {}, '关键词', signal), /不完整/)
  for (const pattern of [/范围已变化/, /不完整/, /中断/]) {
    await assert.rejects(knowledgeApi.ask(account, sessionScope(session), '比较', session.id, 8, signal, () => {}), pattern)
  }
})
