import assert from 'node:assert/strict'
import test from 'node:test'
import { generationLink, isRunning, stageProgress, tasksApi } from '../build/tests/tasksApi.js'
import { notesApi } from '../build/tests/notesApi.js'
import { defaults, preferencesApi } from '../build/tests/generationPreferences.js'

const account = 'alice@example.com'
const input = {
  url: 'https://www.bilibili.com/video/BV1234567890?p=2',
  note_type: '课程笔记', template_id: 'course', template: '按知识点整理。', instructions: '保留例题',
}
const task = { id: 'a/b', url: input.url, status: 'resolving', created_at: '2026-12-12T08:30:00Z' }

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

const page = { part: 2, title: '第二集', duration: 708, url: input.url }

test('pause preserves the account and progress and never resubmits the job', async t => {
  const stages = [{ stage: 'transcribe', seconds: 12, done: 2, total: 6 }]
  const paused = { ...task, stages, status: 'paused', needs_file: true, resumable: true }
  const calls = mockFetch(t, Response.json(paused), Response.json({ ...paused, stages: [{ stage: 'other', seconds: 2 }] }))
  assert.deepEqual(await tasksApi.pause(account, task.id), paused)
  assert.equal(isRunning(paused), false)
  assert.equal(calls[0].url, '/api/tasks/a%2Fb/pause')
  assert.equal(calls[0].method, 'POST')
  assert.equal(calls.length, 1)
  await assert.rejects(tasksApi.get(account, task.id), /数据无效/)
})

test('stage estimates require live, measurable work', () => {
  const stage = { stage: 'write', seconds: 20, done: 2, total: 5 }
  assert.deepEqual(stageProgress(stage, true), { count: '2 段 / 5 段', percent: 40, remaining: 30 })
  assert.equal(stageProgress(stage, false).remaining, undefined)
  assert.equal(stageProgress({ ...stage, done: 0 }, true).remaining, undefined)
  assert.equal(stageProgress({ ...stage, seconds: 1 }, true).remaining, undefined)
  assert.deepEqual(stageProgress({ stage: 'download', seconds: 5, done: 1048576 }, true), { count: '1.0 MiB' })
  assert.deepEqual(stageProgress({ stage: 'resolve', seconds: 2 }, true), {})
})
const preview = {
  ...page, author: '作者', cover: '', parts: [page], notes: [], offline: false, cache: 'full', cache_model: 'demo',
}

test('V3 preferences are scoped to the account, version checked and shared by preview and generation', async t => {
  const signal = new AbortController().signal
  const inputPrefs = { ...defaults, detail: 'detailed', writing: { ...defaults.writing, tables: 'avoid', layout: 'textbook' } }
  const saved = { ...inputPrefs, revision: 1 }
  const requests = mockFetch(t, Response.json(defaults), Response.json(saved),
    Response.json({ detail: 'Preferences changed' }, { status: 409 }),
    Response.json({ ...saved, writing: { ...saved.writing, timestamps: 'false' } }),
    Response.json(preview), Response.json(task))
  assert.deepEqual(await preferencesApi.get(account, signal), defaults)
  assert.deepEqual(await preferencesApi.save(account, inputPrefs), saved)
  assert.equal(requests[0].url, '/api/video-preferences')
  assert.equal(requests[1].method, 'PUT')
  assert.deepEqual(JSON.parse(requests[1].body), inputPrefs)
  await assert.rejects(preferencesApi.save(account, inputPrefs), /其他页面/)
  await assert.rejects(preferencesApi.get(account, signal), /偏好/)
  const options = { ...input, prompt_version: 3, ...saved }
  await tasksApi.preview(account, options, 12, signal)
  await tasksApi.generate(account, options, 12)
  for (const request of requests.slice(-2)) {
    const body = JSON.parse(request.body)
    assert.deepEqual(body.writing, inputPrefs.writing)
    assert.equal(body.prompt_version, 3)
    assert.equal(body.detail, 'detailed')
    assert.ok(!('revision' in body))
  }
})

test('preview and generation share the model version, part, prompt and detail without implicit paid retries', async t => {
  const options = { ...input, url: 'https://b23.tv/abc', instructions: '', model_mode: 'system', detail: 'deep', prompt_version: 2 }
  const requests = mockFetch(t, Response.json(preview), Response.json({detail: 'Cache unavailable'}, {status: 409}), Response.json(task))
  const { signal } = new AbortController()
  const data = await tasksApi.preview(account, { ...options, cache_mode: 'refresh', source_note_id: 'private' }, 12, signal)
  assert.deepEqual(data, preview)
  assert.equal(requests[0].url, '/api/tasks/preview')
  assert.equal(requests[0].method, 'POST')
  assert.equal(requests[0].signal, signal)
  assert.deepEqual(JSON.parse(requests[0].body), options)
  assert.equal(generationLink(options.url, { ...data, cache: 'none' }), options.url)
  assert.equal(generationLink(options.url, data), page.url)
  const free = { ...options, url: page.url, cache_mode: 'only' }
  await assert.rejects(tasksApi.generate(account, free, 12), /缓存已不可用，本次未扣额度/)
  assert.equal(requests.length, 2)
  assert.deepEqual(JSON.parse(requests[1].body), free)
  const refresh = { ...free, cache_mode: 'refresh' }
  await tasksApi.generate(account, refresh, 12)
  assert.deepEqual(JSON.parse(requests[2].body), refresh)
  assert.ok(requests.every(request => request.headers.get('X-Expected-Model-Version') === '12'))
})

test('reject invalid preview part, duration, cache state and malformed note references', async t => {
  const bad = [{part: 1}, {duration: -1}, {cache: 'maybe'}, {notes: [{id: 1}]}]
  mockFetch(t, ...bad.map(value => Response.json({ ...preview, ...value })))
  for (const _ of bad) {
    await assert.rejects(tasksApi.preview(account, input, 0, new AbortController().signal), /数据无效/)
  }
})

test('legacy bookmarks and finished jobs do not need polling', async (t) => {
  const states = ['awaiting_integration', 'resolving', 'transcribing', 'generating', 'completed', 'failed', 'cancelled']
  const jobs = states.map((status) => ({ ...task, status }))
  const requests = mockFetch(t, Response.json(jobs))
  const { signal } = new AbortController()
  const items = await tasksApi.list(account, signal)
  assert.deepEqual(items, jobs)
  assert.deepEqual(items.filter(isRunning).map((item) => item.status), ['resolving', 'transcribing', 'generating'])
  assert.equal(requests[0].method, 'GET')
  assert.equal(requests[0].url, '/api/tasks')
  assert.equal(requests[0].signal, signal)
})

test('recent tasks preserve the recorded model and omit deleted-note placeholders', async (t) => {
  const complete = { ...task, status: 'completed', title: '课程', model: 'school/model:v2', note_id: 'n1' }
  const failed = { ...task, status: 'failed', model: 'model-v1', resumable: true }
  const removed = { ...task, status: 'completed', message: '笔记已删除' }
  mockFetch(t, Response.json([removed, complete, failed, task]), Response.json([{ ...task, model: {} }]))
  assert.deepEqual(await tasksApi.list(account), [complete, failed, task])
  await assert.rejects(tasksApi.list(account), /数据无效/)
})

test('submit only the video job fields, then fetch, cancel and remove by encoded task ID', async (t) => {
  const progress = { ...task, status: 'generating', message: '正在生成课程笔记' }
  const stopped = { ...task, status: 'cancelled' }
  const requests = mockFetch(t, Response.json(task, { status: 202 }), Response.json(progress),
    Response.json(stopped), new Response(null, { status: 204 }))
  const { signal } = new AbortController()
  assert.deepEqual(await tasksApi.generate(account, { ...input, text: 'private' }, 2), task)
  assert.deepEqual(await tasksApi.get(account, task.id, signal), progress)
  assert.deepEqual(await tasksApi.cancel(account, task.id), stopped)
  await tasksApi.remove(account, task.id)
  assert.deepEqual(requests.map(({ method, url }) => [method, url]), [
    ['POST', '/api/tasks/generate'],
    ['GET', '/api/tasks/a%2Fb'],
    ['POST', '/api/tasks/a%2Fb/cancel'],
    ['DELETE', '/api/tasks/a%2Fb'],
  ])
  assert.equal(requests[0].headers.get('Content-Type'), 'application/json')
  assert.equal(requests[0].headers.get('X-Expected-Model-Version'), '2')
  assert.deepEqual(JSON.parse(requests[0].body), input)
  assert.equal(requests[1].signal, signal)
  assert.ok(requests.slice(1).every((request) => !request.body))
})

test('transcript requests are account-bound and reuse sends a note reference only', async (t) => {
  const source = { url: input.url, kind: 'captions', transcript: '[00:00:00] 示例字幕' }
  const requests = mockFetch(t, Response.json(source), Response.json(null), Response.json(task, { status: 202 }),
    Response.json({ detail: 'Source unavailable' }, { status: 409 }), new Response(null, { status: 404 }))
  const { signal } = new AbortController()
  assert.deepEqual(await notesApi.source(account, 'a/b', signal), source)
  assert.equal(requests[0].url, '/api/notes/a%2Fb/source')
  assert.equal(requests[0].signal, signal)
  assert.equal(await notesApi.source(account, 'manual'), null)
  const reuse = { ...input, source_note_id: 'original' }
  await tasksApi.generate(account, { ...reuse, transcript: 'spoof' }, 3)
  assert.deepEqual(JSON.parse(requests[2].body), reuse)
  await assert.rejects(tasksApi.generate(account, reuse, 3), /原文不可用/)
  await assert.rejects(tasksApi.generate(account, reuse, 3), /未找到原笔记/)
  assert.equal(requests.length, 5)
})

test('video jobs distinguish changed model settings from other conflicts', async (t) => {
  mockFetch(t, Response.json({ detail: 'Model changed' }, { status: 409 }))
  await assert.rejects(tasksApi.generate(account, input, 1), /模型设置已在其他页面变更/)
})

test('job errors distinguish account conflicts, active jobs and quota without exposing submitted content', async (t) => {
  const cases = [[409, /任务/], [422, /链接/], [429, /上限/], [503, /配置/], [500, /请求失败/]]
  const details = { detail: input.url + input.template + input.instructions }
  mockFetch(t, ...cases.map(([status]) => Response.json(details, { status })),
    Response.json({ detail: 'Account changed' }, { status: 409 }), new Error(details.detail))
  for (const [, expected] of cases) {
    await assert.rejects(tasksApi.generate(account, input), (err) => {
      assert.match(err.message, expected)
      assert.doesNotMatch(err.message, /bilibili|知识点|例题/)
      return true
    })
  }
  await assert.rejects(tasksApi.get(account, task.id), /账号/)
  await assert.rejects(tasksApi.generate(account, input), /无法连接/)
})

test('skip aborted polls and reject invalid task data without exposing server output', async (t) => {
  const requests = mockFetch(t, new Response('private'), Response.json([{ ...task, status: 'unknown' }]),
    Response.json({ ...task, message: { private: true } }))
  const signal = AbortSignal.abort()
  await assert.rejects(tasksApi.get(account, task.id, signal), { name: 'AbortError' })
  await assert.rejects(tasksApi.list(account, signal), { name: 'AbortError' })
  assert.equal(requests.length, 0)
  await assert.rejects(tasksApi.get(account, task.id), /数据无效/)
  await assert.rejects(tasksApi.list(account), /数据无效/)
  await assert.rejects(tasksApi.get(account, task.id), /数据无效/)
})
