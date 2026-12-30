import assert from 'node:assert/strict'
import test from 'node:test'
import { tasksApi } from '../build/tests/tasksApi.js'
import { blockedVerdict, isInspection, sourceVerdict, toggleGap } from '../build/tests/sourceInspection.js'
import { inspectParts, allowed } from '../build/tests/batchApi.js'

const account = 'tester@example.com'
const url = 'https://www.bilibili.com/video/BV1xx411c7mD'
const gaps = [{ start: 40, end: 120, kind: 'middle' }, { start: 210, end: 300, kind: 'tail' }]
const quality = { count: 17, duplicates: 1, out_of_order: 2, out_of_bounds: 0, sparse: false, gaps, last_second: 205 }
const inspection = {
  tracks: [{ id: 'a', language: '中文', automatic: false, sample: '示例' }],
  status: 'captions', audio: 'available', quality: { a: quality }, error: '',
  saved: [{ note_id: 'n1', version: 2, title: '我的笔记', sample: '我的原文', kind: 'captions' }],
}

test('an inspection sends only the source and ranges, with no generation request', async t => {
  const { signal } = new AbortController()
  const ranges = [[5, 405]]
  const calls = t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, '/api/tasks/inspect')
    assert.equal(options.method, 'POST')
    assert.equal(options.signal, signal)
    assert.equal(options.headers.get('X-Expected-Account'), account)
    assert.equal(options.cache, 'no-store')
    assert.deepEqual(JSON.parse(options.body), { url, ranges })
    return Response.json(inspection)
  })
  assert.deepEqual(await tasksApi.inspect(account, url, ranges, signal), inspection)
  await assert.rejects(tasksApi.inspect(account, url, [], AbortSignal.abort()), { name: 'AbortError' })
  assert.equal(calls.mock.callCount(), 1)
})

test('manual recheck refreshes just this range and still requests every track', async t => {
  const signal = new AbortController().signal
  const ranges = [[12, 89]]
  const calls = t.mock.method(globalThis, 'fetch', async () => Response.json(inspection))
  await tasksApi.inspect(account, url, ranges, signal, { refresh: true })
  await tasksApi.inspect(account, url, [], signal)
  assert.deepEqual(calls.mock.calls.map(call => JSON.parse(call.arguments[1].body)), [
    { url, ranges, refresh: true }, { url, ranges: [] },
  ])
})

test('reject malformed statuses, tracks and inconsistent repair intervals', () => {
  for (const invalid of [{ status: 'ok' }, { audio: false }, { tracks: [null] }, { saved: [null] }, { quality: null }]) {
    assert.equal(isInspection({ ...inspection, ...invalid }), false)
  }
  for (const invalid of [{ count: -1 }, { sparse: 'false' }, { gaps: [...gaps].reverse() }, { gaps: [null] },
    { gaps: [{ start: 2, end: 2, kind: 'middle' }] }, { gaps: [{ ...gaps[0], kind: 'other' }] }]) {
    assert.equal(isInspection({ ...inspection, quality: { a: { ...quality, ...invalid } } }), false)
  }
})

test('saved or cached material takes priority over live platform restrictions', () => {
  const restricted = { ...inspection, status: 'restricted', audio: 'unknown', tracks: [], quality: {} }
  assert.equal(sourceVerdict(restricted, 'auto', 'full', false), 'cache')
  assert.equal(sourceVerdict(restricted, 'auto', 'source', false), 'source')
  assert.equal(sourceVerdict(restricted, 'note:n1', 'none', false), 'saved')
  assert.equal(blockedVerdict(sourceVerdict(restricted, 'auto', 'none', false)), true)
  assert.equal(blockedVerdict(sourceVerdict({ ...restricted, status: 'unknown' }, 'auto', 'none', false)), false)
  assert.equal(sourceVerdict(inspection, 'auto', 'none', false), 'captions')
  assert.equal(sourceVerdict(inspection, 'asr', 'none', false), 'audio')
  assert.equal(sourceVerdict(inspection, 'a', 'none', true), 'repair')
  assert.equal(sourceVerdict(inspection, 'gone', 'none', false), 'missing')
  assert.equal(sourceVerdict({ ...inspection, audio: 'unavailable' }, 'a', 'none', true), 'noAudio')
})

test('repair selection is chronological, reversible and limited to ten gaps', () => {
  const tail = toggleGap([], gaps[1])
  const both = toggleGap(tail, gaps[0])
  assert.deepEqual(tail, [[210, 300]])
  assert.deepEqual(both, [[40, 120], [210, 300]])
  assert.deepEqual(toggleGap(both, gaps[1]), [[40, 120]])
  const ten = Array.from({ length: 10 }, (_, i) => [i * 2, i * 2 + 1])
  assert.deepEqual(toggleGap(ten, gaps[0]), ten)
})

test('batch skips known failures but keeps uncertain, cached and reusable items', () => {
  const part = { duration: 30, existing: false, free: false }
  for (const status of ['restricted', 'unavailable']) {
    assert.equal(allowed(part, false, { status }), false)
    assert.equal(allowed({ ...part, free: true }, false, { status }), true)
    assert.equal(allowed({ ...part, source_cached: true }, false, { status }), true)
  }
  assert.equal(allowed(part, false, { status: 'unknown' }), true)
  assert.equal(allowed({ ...part, existing: true }, true, { status: 'audio' }), false)
})

test('batch inspection de-duplicates parts, keeps two requests in flight and never propagates samples', async t => {
  let concurrent = 0, max = 0
  const urls = Array.from({ length: 5 }, (_, i) => url + '/?p=' + (i + 1))
  const reports = new Map()
  const calls = t.mock.method(globalThis, 'fetch', async (_path, { body }) => {
    max = Math.max(max, ++concurrent)
    await Promise.resolve()
    concurrent--
    if (JSON.parse(body).url === urls[3]) throw new Error('timeout')
    return Response.json(inspection)
  })
  const signal = new AbortController().signal
  await inspectParts(account, [...urls, ...urls], signal, (url, report) => reports.set(url, report))
  assert.equal(max, 2)
  assert.equal(calls.mock.callCount(), urls.length)
  assert.equal(reports.size, urls.length)
  assert.deepEqual(reports.get(urls[3]), { status: 'unknown', gaps: false })
  assert.deepEqual(reports.get(urls[1]), { status: 'captions', gaps: true })
  await inspectParts(account, urls, AbortSignal.abort(), () => assert.fail('aborted'))
  assert.equal(calls.mock.callCount(), urls.length)
})
