import assert from 'node:assert/strict'
import test from 'node:test'
import { matchingCues, timedCues } from '../build/tests/videoTimeline.js'
import { notesApi } from '../build/tests/notesApi.js'
import { tasksApi, taskMetrics } from '../build/tests/tasksApi.js'

const account = 'learner@example.com'
const source = 'https://www.bilibili.com/video/BV1xx411c7mD/?p=3'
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

test('generated drafts keep the model separate from the title and later edits only update text', async t => {
  const note = { id: 'note', title: '课程笔记', content: '要点', model: 'example-model', updated_at: '2026-12-12T08:30:00Z' }
  const calls = requests(t, Response.json(note), Response.json({ ...note, title: '新标题' }))
  const created = await notesApi.create(account, { title: note.title, content: note.content, model: note.model })
  assert.deepEqual(JSON.parse(calls[0].body), { title: note.title, content: note.content, model: note.model })
  const edited = await notesApi.update(account, created.id, { title: '新标题', content: note.content }, created.updated_at)
  assert.deepEqual(JSON.parse(calls[1].body), { title: '新标题', content: note.content, expected_updated_at: note.updated_at })
  assert.equal(edited.model, note.model)
})

test('resuming uses the accepted task and never submits the current form as a new job', async t => {
  const calls = requests(t, Response.json(task), Response.json(task), Response.json({ ...task, resumable: 'true' }))
  await tasksApi.generate(account, { url: source, template_id: 'course' }, 4)
  assert.deepEqual(JSON.parse(calls[0].body), { url: source, template_id: 'course' })
  await tasksApi.resume(account, task.id)
  assert.equal(calls[1].path, '/api/tasks/t%2Fx/resume')
  assert.equal(calls[1].method, 'POST')
  assert.equal(calls[1].body, undefined)
  await assert.rejects(tasksApi.resume(account, task.id), /数据无效/)
  assert.equal(taskMetrics(task), '')
  assert.equal(taskMetrics({ elapsed_seconds: 125, completed_asr: 2, completed_chapters: 1, total_tokens: 120, usage_incomplete: true }),
    '用时 2 分 5 秒 · 已转写 2 段 · 已整理 1 段 · 120 Token · 用量不完整')
})
