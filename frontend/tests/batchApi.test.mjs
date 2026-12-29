import assert from 'node:assert/strict'
import test from 'node:test'
import { batchLinks, mergeParts, allowed, estimate, pending, batchApi } from '../build/tests/batchApi.js'

const url = 'https://www.bilibili.com/video/BV1xx411c7mD'
const source = { url, part: 1, title: '课程', duration: 42, free: true, existing: false, selected: true }
const second = { ...source, url: url + '/?p=2', part: 2, free: false }
const input = { url: '', template_id: 'course', note_type: '课程笔记', model_mode: 'system', instructions: '', template: '复习' }

test('batch link parsing accepts share text, plain IDs and multiple URLs, reporting invalid lines', () => {
  const batch = batchLinks('BV1xx411c7mD\n【分享】 ' + url + ' https://b23.tv/AB12\n\nhttps://example.com/bad\nav123')
  assert.deepEqual(batch.urls, [url, 'https://b23.tv/AB12', 'https://www.bilibili.com/video/av123'])
  assert.deepEqual(batch.invalid, [4])
})

test('an overlapping preview merges selected parts without charging duplicates or existing notes', () => {
  const parts = mergeParts([[source, { ...second, selected: false }], [{ ...source, selected: false }, second]])
  assert.deepEqual(parts, [source, second])
  assert.ok(!allowed({ ...source, existing: true }, true))
  assert.ok(allowed({ ...source, existing: true }, false))
  assert.ok(!allowed({ ...source, duration: 7201 }, false))
  assert.deepEqual(estimate(parts), { free: 1, paid: 1 })
  assert.equal(pending({ items: [{ status: 'queued' }], paused: true }), true)
  assert.equal(pending({ items: [{ status: 'cancelled' }, { status: 'failed' }] }), false)
})

test('a mixed-platform queue preserves distinct YouTube queries and excludes private files', () => {
  const first = 'https://www.youtube.com/watch?v=abcdefgh_12'
  const next = first.replace('12', '34')
  const urls = [url, first, next, 'https://v.douyin.com/abc/', 'https://xhslink.com/a/def', 'https://www.ixigua.com/12345/']
  const batch = batchLinks([...urls, first, 'local-media://' + 'a'.repeat(64)].join('\n'))
  assert.deepEqual(batch, { urls, invalid: [8] })
  const parts = mergeParts([urls.map(url => ({ ...source, url })), [{ ...source, url: first }]])
  assert.deepEqual(parts.map(p => p.url), urls)
})

test('batch requests preserve the expected account and lock free choices to previewed URLs', async t => {
  const batch = { id: 'a/b', paused: false, items: [{ ...source, id: 't1', status: 'queued' }] }
  const calls = []
  const replies = [[source], batch, batch, batch, { ...batch, items: [{}] }]
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    calls.push({ path, ...options })
    return Response.json(replies.shift())
  })
  const account = 'reader@example.com'
  const signal = new AbortController().signal
  const parts = await batchApi.preview(account, { ...input, url }, 4, signal)
  const created = await batchApi.create(account, input, parts, 4, 'folder')
  assert.deepEqual(created, batch)
  assert.deepEqual(await batchApi.latest(account, signal), batch)
  await batchApi.control(account, batch.id, 'pause')
  assert.deepEqual(JSON.parse(calls[1].body), {
    options: { ...input, url }, items: [{ url, title: source.title, free: true, existing: false }], folder_id: 'folder',
  })
  assert.equal(calls[3].path, '/api/video-batches/a%2Fb/pause')
  assert.equal(calls[0].headers.get('X-Expected-Model-Version'), '4')
  assert.equal(calls[1].headers.get('X-Expected-Model-Version'), '4')
  await assert.rejects(batchApi.latest(account, signal), /队列数据无效/)
  assert.ok(calls.every(r => r.headers.get('X-Expected-Account') === account && r.cache === 'no-store'))
})
