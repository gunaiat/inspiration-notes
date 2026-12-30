import assert from 'node:assert/strict'
import test from 'node:test'
import { allowed, canRecheck, inspectionPool, inspectParts } from '../build/tests/batchApi.js'

const account = 'batch@example.com'
const url = 'https://www.bilibili.com/video/BV1xx411c7mD/'
const part = { duration: 30, existing: false, free: false }
const result = status => Response.json({ status, tracks: [], quality: {}, saved: [], audio: 'unknown', error: '' })

test('a failed source can be retried without overriding duration, skip or cache rules', () => {
  for (const status of ['restricted', 'unavailable', 'unknown']) {
    const check = { status, gaps: false }
    assert.equal(canRecheck(part, true, check), true)
    assert.equal(canRecheck({ ...part, existing: true }, true, check), false)
    assert.equal(canRecheck({ ...part, duration: 7201 }, false, check), false)
    assert.equal(canRecheck({ ...part, free: true }, false, check), false)
    assert.equal(canRecheck({ ...part, source_cached: true }, false, check), false)
  }
  assert.equal(canRecheck(part, false), false)
  assert.equal(canRecheck(part, false, { status: 'captions' }), false)
  assert.equal(canRecheck(part, false, { status: 'audio' }), false)
})

test('a single retry bypasses cache and takes the next batch slot without cancelling active checks', async t => {
  const pool = inspectionPool()
  const signal = new AbortController().signal
  const reports = new Map()
  const report = (link, check) => reports.set(link, check)
  const urls = [1, 2, 3].map(p => url + '?p=' + p)
  const requests = []
  let release
  const gate = new Promise(resolve => { release = resolve })
  t.mock.method(globalThis, 'fetch', async (_path, options) => {
    const body = JSON.parse(options.body)
    requests.push(body)
    if (body.url === url) return result(body.refresh ? 'audio' : 'restricted')
    await gate
    return result('audio')
  })
  await inspectParts(account, [url], signal, report, { pool })
  assert.equal(allowed(part, false, reports.get(url)), false)
  const remaining = inspectParts(account, urls, signal, report, { pool })
  const retry = inspectParts(account, [url], signal, report, { pool, refresh: true })
  assert.deepEqual(requests.map(r => r.url), [url, ...urls.slice(0, 2)])
  release()
  await Promise.all([remaining, retry])
  assert.equal(requests.every(r => r.preferred_only === true), true)
  assert.deepEqual(requests.map(r => [r.url, r.refresh]), [
    [url, undefined], [urls[0], undefined], [urls[1], undefined], [url, true], [urls[2], undefined],
  ])
  assert.equal(allowed(part, false, reports.get(url)), true)
  assert.equal(reports.size, 4)
})

test('cancelling a pending retry does not fetch it or interrupt other results', async t => {
  const pool = inspectionPool()
  const retry = new AbortController()
  const reports = []
  const report = link => reports.push(link)
  const urls = [1, 2, 3].map(p => url + '?p=' + p)
  const calls = t.mock.method(globalThis, 'fetch', async () => result('audio'))
  const batch = inspectParts(account, urls, new AbortController().signal, report, { pool })
  const pending = inspectParts(account, [url], retry.signal, report, { pool, refresh: true })
  retry.abort()
  await Promise.all([batch, pending])
  assert.equal(calls.mock.callCount(), urls.length)
  assert.deepEqual(reports.sort(), urls)
})
