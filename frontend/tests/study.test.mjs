import assert from 'node:assert/strict'
import test from 'node:test'
import { matchingCues, timedCues } from '../build/tests/videoTimeline.js'
import { framesApi, imagePath } from '../build/tests/framesApi.js'
import { placeFrames } from '../build/tests/framePlacement.js'
import { notesApi } from '../build/tests/notesApi.js'
import { tasksApi, taskMetrics } from '../build/tests/tasksApi.js'

const account = 'learner@example.com'
const source = 'https://www.bilibili.com/video/BV1xx411c7mD/?p=3'
const frame = { id: 'frame/2', seconds: 6, kind: 'manual', text: '<b>示例</b>' }
const task = { id: 't/x', url: source, status: 'generating', created_at: '2026-12-12T08:30:00Z' }

function requests(t, ...responses) {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (path, opts) => {
    calls.push({ path, ...opts })
    assert.equal(opts.headers.get('X-Expected-Account'), account)
    assert.equal(opts.credentials, 'same-origin')
    return responses.shift()
  })
  return calls
}

test('matching a caption keeps duplicate times and the index needed to edit the right row', () => {
  const cues = timedCues('[00:00:08] 结论\n[00:00:02] 第一行\n[00:00:02] A+B\n[00:00:04] 示例')
  assert.deepEqual(matchingCues(cues, ' a+b '), [{ seconds: 2, text: 'A+B', index: 1 }])
  assert.deepEqual(matchingCues(cues, '00:02').map(x => x.index), [0, 1])
  assert.equal(matchingCues(cues, '不存在').length, 0)
  assert.equal(matchingCues(cues, '').length, 4)
})

test('a caption update sends its version and index without rewriting the rest of the transcript', async t => {
  const calls = requests(t, Response.json({ version: 2 }), Response.json({ detail: 'Source changed' }, { status: 409 }))
  assert.equal((await notesApi.correct(account, 'n/2', 1, 4, '校对内容')).version, 2)
  assert.equal(calls[0].method, 'PATCH')
  assert.equal(calls[0].path, '/api/notes/n%2F2/source')
  assert.deepEqual(JSON.parse(calls[0].body), { expected_version: 1, index: 4, text: '校对内容' })
  await assert.rejects(notesApi.correct(account, 'n/2', 1, 4, '新内容'), /其他页面修改/)
})

test('timed images follow matching top-level blocks without altering heading and list content', () => {
  function block(tagName, href) {
    return { type: 'element', tagName, properties: {}, children: [
      { type: 'element', tagName: 'a', properties: { href }, children: [] },
    ] }
  }
  const heading = block('h2', source + '&t=5')
  const other = block('p', source.replace('p=3', 'p=2') + '&t=9')
  const list = block('ul', source + '&t=10')
  const root = { type: 'root', children: [heading, other, list] }
  const images = [0, 9, 10, 30].map(n => ({ ...frame, id: 'f' + n, seconds: n }))
  placeFrames(root, source, images)
  assert.deepEqual(root.children.map(x => x.properties.id || x.tagName), ['h2', 'f0', 'f9', 'p', 'ul', 'f10', 'f30'])
  assert.equal(heading.children.length, 1)
  assert.ok(!JSON.stringify(root).includes(frame.text))
  const untimed = { type: 'root', children: [other] }
  placeFrames(untimed, source, [frame])
  assert.equal(untimed.children[1].properties.id, frame.id)
})

test('frame management scopes requests to local note paths, OCR sends no arbitrary images', async t => {
  const calls = requests(t, Response.json([frame]), Response.json(frame), Response.json([frame]),
    Response.json({ model: 'demo' }), Response.json(frame), new Response(null, { status: 204 }))
  const img = new Blob(['jpg'], { type: 'image/jpeg' })
  const id = 'n/2'
  const path = '/api/notes/n%2F2/frames'
  await framesApi.list(account, id)
  await framesApi.capture(account, id, 6.9, img)
  await framesApi.scan(account, id)
  const { model } = await framesApi.model(account)
  await framesApi.recognize(account, id, frame, model)
  await framesApi.remove(account, id, frame)
  assert.equal(imagePath(id, frame), path + '/frame%2F2')
  assert.equal(calls[1].body, img)
  assert.equal(calls[1].path, path + '?seconds=6')
  assert.equal(calls[2].path, path + '/auto')
  assert.equal(calls[4].headers.get('X-Vision-Model'), model)
  assert.equal(calls[4].path, path + '/frame%2F2/recognize')
  assert.equal(calls[4].body, undefined)
  assert.equal(calls[5].method, 'DELETE')
  assert.ok(calls.every(x => x.cache === 'no-store'))
})

test('frame errors are actionable and never display arbitrary upstream messages', async t => {
  requests(t, new Response('private', { status: 413 }), Response.json({ detail: 'Frame exists' }, { status: 409 }),
    new Response('private', { status: 502 }))
  await assert.rejects(framesApi.scan(account, 'n'), /512 MiB/)
  await assert.rejects(framesApi.capture(account, 'n', 1, new Blob([])), /已有截图/)
  await assert.rejects(framesApi.recognize(account, 'n', frame, 'demo'), e => /视觉模型/.test(e.message) && !/private/.test(e.message))
})

test('resuming uses the accepted task and never submits the current form as a new job', async t => {
  const calls = requests(t, Response.json(task), Response.json(task), Response.json({ ...task, resumable: 'true' }))
  await tasksApi.generate(account, { url: source, allow_asr: true, precise_asr: true, auto_frames: true }, 4)
  assert.deepEqual(JSON.parse(calls[0].body), { url: source, allow_asr: true, precise_asr: true, auto_frames: true })
  await tasksApi.resume(account, task.id)
  assert.equal(calls[1].path, '/api/tasks/t%2Fx/resume')
  assert.equal(calls[1].method, 'POST')
  assert.equal(calls[1].body, undefined)
  await assert.rejects(tasksApi.resume(account, task.id), /数据无效/)
  assert.equal(taskMetrics(task), '')
  assert.equal(taskMetrics({ elapsed_seconds: 125, completed_asr: 2, completed_chapters: 1, total_tokens: 120, usage_incomplete: true }),
    '用时 2 分 5 秒 · 已转写 2 段 · 已整理 1 段 · 120 Token · 用量不完整')
})
