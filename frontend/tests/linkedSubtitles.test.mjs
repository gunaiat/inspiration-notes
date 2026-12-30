import assert from 'node:assert/strict'
import test from 'node:test'
import { tasksApi } from '../build/tests/tasksApi.js'
import { videoUrl } from '../build/tests/videoLink.js'

const account = 'alice@example.com'
const text = '[00:00:15] 示例'
const ranges = [[10, 120]]
const result = {
  duration: 120, sample: text,
  quality: {
    count: 1, duplicates: 0, out_of_order: 0, out_of_bounds: 0, sparse: true, last_second: 15,
    gaps: [{ kind: 'tail', start: 20, end: 120 }],
  },
}

test('subtitle inspection posts only canonical text and timing to the signed-in account', async t => {
  const { signal } = new AbortController()
  const call = t.mock.method(globalThis, 'fetch', async () => Response.json(result))
  assert.deepEqual(await tasksApi.inspectSubtitle(account, text, 120, ranges, signal), result)
  assert.equal(call.mock.callCount(), 1)
  const [url, options] = call.mock.calls[0].arguments
  assert.equal(url, '/api/tasks/inspect-subtitle')
  assert.equal(options.method, 'POST')
  assert.equal(options.headers.get('X-Expected-Account'), account)
  assert.equal(options.cache, 'no-store')
  assert.equal(options.signal, signal)
  assert.deepEqual(JSON.parse(options.body), { text, duration: 120, ranges })
})

test('subtitle inspection rejects malformed quality reports and cancels stale requests', async t => {
  const responses = [
    Response.json({ ...result, quality: { ...result.quality, gaps: [{ kind: 'head', start: 5, end: 1 }] } }),
    Response.json({ detail: '所选范围内没有可用字幕' }, { status: 422 }),
  ]
  const call = t.mock.method(globalThis, 'fetch', async () => responses.shift())
  const controller = new AbortController()
  const check = () => tasksApi.inspectSubtitle(account, text, 0, [], controller.signal)
  await assert.rejects(check(), /数据无效/)
  await assert.rejects(check(), /所选范围/)
  controller.abort()
  await assert.rejects(check(), { name: 'AbortError' })
  assert.equal(call.mock.callCount(), 2)
})

test('only generation receives the private attachment and confirmed repairs', async t => {
  const url = 'https://www.bilibili.com/video/BV1xx411c7mD/'
  const supplement = { title: '我的课程', media_url: 'local-media://' + 'a'.repeat(64), subtitle: text, duration: 120 }
  const repair_ranges = [[20, 120]]
  const input = { url, template_id: 'course', note_type: '课程', template: '整理', instructions: '', supplement, repair_ranges }
  const task = { id: 'abc', status: 'resolving', url, created_at: '2025-01-01' }
  const call = t.mock.method(globalThis, 'fetch', async path => Response.json(path.endsWith('/preview')
    ? { url, title: '视频', author: '', cover: '', duration: 120, part: 1, cache: 'none', cache_model: null,
        parts: [{ url, title: '视频', duration: 120, part: 1 }], notes: [], offline: false } : task))
  await tasksApi.preview(account, input, 0, new AbortController().signal)
  const preview = JSON.parse(call.mock.calls[0].arguments[1].body)
  assert.equal(preview.supplement, undefined)
  assert.equal(preview.repair_ranges, undefined)
  await tasksApi.generate(account, input, 0)
  assert.deepEqual(JSON.parse(call.mock.calls[1].arguments[1].body), input)
  await tasksApi.resume(account, task.id, supplement.media_url)
  assert.deepEqual(JSON.parse(call.mock.calls[2].arguments[1].body), { attachment: supplement.media_url })
})

test('linked private notes preserve strict public share links without adding playback times', () => {
  for (const url of ['https://b23.tv/demo?p=2', 'https://v.douyin.com/demo/', 'https://xhslink.com/a/demo']) {
    assert.equal(videoUrl(url), url)
    assert.equal(videoUrl(url, 3), undefined)
    assert.equal(videoUrl(url + '&token=secret'), undefined)
  }
})
