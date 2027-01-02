import test from 'node:test'
import assert from 'node:assert/strict'
import { answerNote, indexDescription, knowledgeApi, sessionScope } from '../build/tests/knowledgeApi.js'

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

test('index status and retry only send the account, without note data or an AI configuration', async t => {
  const index = { status: 'failed', model: 'bge', total: 24, ready: 20, failed: 4, message: '暂用关键词检索' }
  const pending = { ...index, status: 'indexing', failed: 0 }
  const complete = { ...pending, status: 'ready', ready: 24, message: '' }
  const requests = mock(t, Response.json(index), Response.json(pending), Response.json(complete))
  assert.deepEqual(await knowledgeApi.index(account, signal), index)
  assert.deepEqual(await knowledgeApi.index(account, signal, true), pending)
  assert.deepEqual(await knowledgeApi.index(account, signal), complete)
  assert.deepEqual(requests.map(r => [r.url, r.method]), [
    ['/api/knowledge/index', 'GET'], ['/api/knowledge/index/retry', 'POST'], ['/api/knowledge/index', 'GET'],
  ])
  for (const request of requests) {
    assert.equal(request.body, undefined)
    assert.equal(request.headers.has('X-Expected-Model-Version'), false)
  }
})

test('model diagnostics distinguish unavailable states, preserve server guidance and support older servers', async t => {
  const index = { status: 'unavailable', model: 'bge', total: 2, ready: 0, failed: 0, message: '' }
  const reasons = { missing: /未安装/, corrupt: /文件损坏/, runtime_missing: /运行依赖/, runtime_error: /运行出错/, disabled: /已关闭/ }
  const retry = { ...index, model_status: 'missing', message: '向量模型未安装，仍可用关键词查找原文。' }
  const empty = { ...index, status: 'empty', total: 0, model_status: 'corrupt' }
  mock(t, ...Object.keys(reasons).map(model_status => Response.json({ ...index, model_status })),
    Response.json(retry), Response.json(index), Response.json(empty))
  for (const pattern of Object.values(reasons)) {
    const text = indexDescription(await knowledgeApi.index(account, signal))
    assert.match(text, pattern)
    assert.match(text, /关键词/)
  }
  assert.equal(indexDescription(await knowledgeApi.index(account, signal, true)), retry.message)
  assert.match(indexDescription(await knowledgeApi.index(account, signal)), /暂不可用/)
  assert.deepEqual(await knowledgeApi.index(account, signal), empty)
})

test('a ready index can exceed the limit for one search while a narrower scope still supports hybrid retrieval', async t => {
  const index = { status: 'ready', model: 'bge', model_status: 'ready', total: 6, ready: 6, failed: 0, message: '', semantic_limit: 5 }
  const fallback = { total_notes: 2, results: [], mode: 'keyword', message: '已使用关键词检索，请缩小范围。' }
  const scoped = { total_notes: 1, results: [passage], mode: 'hybrid', message: '' }
  mock(t, Response.json(index), Response.json(fallback), Response.json(scoped))
  assert.match(indexDescription(await knowledgeApi.index(account, signal)), /已索引 6 个片段.*超过 5 个片段.*关键词/)
  assert.match(indexDescription({ ...index, semantic_limit: 6 }), /索引已就绪/)
  assert.deepEqual(await knowledgeApi.search(account, {}, '关键词', signal), fallback)
  assert.deepEqual(await knowledgeApi.search(account, { noteIds: ['n1'] }, '关键词', signal), scoped)
})

test('impossible counts, unknown states and late index results are rejected', async t => {
  const index = { status: 'ready', model: 'bge', total: 5, ready: 5, failed: 0, message: '' }
  const controller = new AbortController()
  const invalid = [{ ready: 4 }, { failed: -1 }, { failed: 2 }, { ready: 2.5 }, { status: 'other' }, { message: [] },
    { model_status: 'other' }, { model_status: 'constructor' }, { semantic_limit: 0 }, { semantic_limit: 1.5 }]
  const requests = mock(t, ...invalid.map(changes => Response.json({ ...index, ...changes })), Response.json(index))
  for (let i = 0; i < invalid.length; i++) await assert.rejects(knowledgeApi.index(account, signal), /不完整/)
  const pending = knowledgeApi.index(account, controller.signal)
  controller.abort()
  await assert.rejects(pending, { name: 'AbortError' })
  await assert.rejects(knowledgeApi.index(account, controller.signal, true), { name: 'AbortError' })
  assert.equal(requests.length, invalid.length + 1)
})

test('hybrid search, scoped answers and old conversations preserve provenance and keyword fallback', async t => {
  const subtitle = { ...passage, kind: 'transcript', seconds: 65, match: 'semantic' }
  const body = { ...passage, id: 2, match: 'hybrid' }
  const result = { total_notes: 1, mode: 'hybrid', message: '', results: [subtitle, body] }
  const fallback = { total_notes: 1, mode: 'keyword', message: '索引建立中', results: [{ ...passage, match: 'keyword' }] }
  const answer = { ...turn, mode: 'hybrid', citations: [subtitle, { ...body, match: 'sample' }] }
  const previous = { ...turn, mode: null, message: null, citations: [{ ...passage, match: null }] }
  const requests = mock(t, Response.json(result), Response.json(fallback), stream({ type: 'done', session, turn: answer }),
    Response.json([previous, answer]), Response.json({ ...result, mode: 'unsupported' }),
    Response.json({ ...result, results: [{ ...passage, match: 'unsupported' }] }))
  assert.deepEqual(await knowledgeApi.search(account, { noteIds: ['n1'] }, '换个说法', signal), result)
  assert.deepEqual(JSON.parse(requests[0].body), { question: '换个说法', note_ids: ['n1'] })
  assert.deepEqual(await knowledgeApi.search(account, {}, '关键词', signal), fallback)
  const done = await knowledgeApi.ask(account, sessionScope(session), '比较', session.id, 8, signal, () => {})
  assert.deepEqual(done.turn, answer)
  assert.deepEqual(await knowledgeApi.history(account, session.id, signal), [previous, answer])
  await assert.rejects(knowledgeApi.search(account, {}, '关键词', signal), /不完整/)
  await assert.rejects(knowledgeApi.search(account, {}, '关键词', signal), /不完整/)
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
