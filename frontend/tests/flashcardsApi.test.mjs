import assert from 'node:assert/strict'
import test from 'node:test'
import { flashcardsApi, reviewDelay } from '../build/tests/flashcardsApi.js'

const account = 'example@invalid.local'
const card = {
  id: 'a/b', revision: 7, front: '问题', back: '答案', model: null, note_id: null, note_title: null,
  due: '2026-05-01T07:45:00.000000+00:00', stage: 'learning', reviews: 2,
}
const signal = new AbortController().signal

test('FSRS intervals keep short steps distinct and show longer delays in days', () => {
  assert.deepEqual([60, 330, 600, 86400 * 8].map(reviewDelay), ['1 分钟', '5 分钟 30 秒', '10 分钟', '8 天'])
})

test('manual card, AI generation and reviews send only their own payloads', async t => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (path, init) => {
    const { headers, body, method } = init
    assert.equal(headers.get('X-Expected-Account'), account)
    assert.equal(init.credentials, 'same-origin')
    assert.equal(init.cache, 'no-store')
    calls.push([method, path, body && JSON.parse(body), headers.get('X-Expected-Model-Version')])
    if (method === 'DELETE') return new Response(null, { status: 204 })
    return Response.json(path.endsWith('/generate') ? [card] : card)
  })
  const faces = { front: '问', back: '答' }
  const study = { count: 1, note_ids: ['n'], expected_revisions: ['v1'] }
  await flashcardsApi.create(account, faces, 'n')
  await flashcardsApi.generate(account, study, 4, signal)
  await flashcardsApi.edit(account, card, faces)
  await flashcardsApi.rate(account, card, 3)
  await flashcardsApi.remove(account, card)
  assert.deepEqual(calls, [
    ['POST', '/api/flashcards', { ...faces, note_id: 'n' }, null],
    ['POST', '/api/flashcards/generate', study, '4'],
    ['PUT', '/api/flashcards/a%2Fb', { ...faces, revision: 7 }, null],
    ['POST', '/api/flashcards/a%2Fb/review', { revision: 7, rating: 3 }, null],
    ['DELETE', '/api/flashcards/a%2Fb?revision=7', undefined, null],
  ])
})

test('validate the next card, its four intervals, and stale model requests', async t => {
  let result = Response.json(null)
  const fetch = t.mock.method(globalThis, 'fetch', async () => result)
  assert.equal(await flashcardsApi.next(account, signal), null)
  const intervals = [60, 330, 600, 691200]
  result = Response.json({ card, intervals })
  assert.deepEqual(await flashcardsApi.next(account, signal), { card, intervals })
  for (const invalid of [{ intervals: [0] }, { intervals: [1, 2, 3, -4] },
    { card: { ...card, due: 'yesterday' } }, { card: { ...card, stage: 'constructor' } }]) {
    result = Response.json({ card, intervals, ...invalid })
    await assert.rejects(flashcardsApi.next(account, signal), /数据不完整/)
  }
  result = Response.json({ detail: 'Model changed' }, { status: 409 })
  await assert.rejects(flashcardsApi.generate(account, { count: 1, course_id: 'c' }, 2, signal), /模型已更新/)
  const count = fetch.mock.callCount()
  await assert.rejects(flashcardsApi.next(account, AbortSignal.abort()), { name: 'AbortError' })
  assert.equal(fetch.mock.callCount(), count)
})
