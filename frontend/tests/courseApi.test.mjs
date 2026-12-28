import test from 'node:test'
import assert from 'node:assert/strict'
import { courseApi, courseMarkdown, courseStats } from '../build/tests/courseApi.js'

const account = 'reader@example.com'
const signal = new AbortController().signal
const first = { id: 'a/1', url: null, title: '第一讲', note_id: 'n1', note_title: '概念', completed: true }
const gap = { id: 'a/2', url: 'https://www.bilibili.com/video/BV1xx411c7mD/?p=2', title: '第二讲', note_id: null, note_title: null, completed: false }
const third = { ...first, id: 'a/3', title: '练习 [数组]', note_id: 'n3', note_title: '练习', completed: false }
const course = {
  id: 'a/b', url: 'https://www.bilibili.com/video/BV1xx411c7mD/', title: '入门指南',
  updated_at: '2026-01-01', last_lesson_id: first.id, summary_note_id: null,
  sources_version: 'revision', lessons: [first, gap, third],
}

function mock(t, ...responses) {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(options.headers.get('X-Expected-Account'), account)
    assert.equal(options.credentials, 'same-origin')
    assert.equal(options.cache, 'no-store')
    calls.push({ url, ...options })
    return responses.shift()
  })
  return calls
}
const stream = (...data) => new Response(data.map(item => JSON.stringify(item)).join('\n'), {
  headers: { 'Content-Type': 'application/x-ndjson; charset=utf-8' },
})

test('study progress skips missing lessons and resumes the last unfinished one', () => {
  const stats = courseStats(course)
  assert.equal(stats.completed, 1)
  assert.equal(stats.percentage, 33)
  assert.deepEqual(stats.missing, [gap])
  assert.deepEqual(stats.noteIds, ['n1', 'n3'])
  assert.equal(stats.resume.id, third.id)
  const resumed = courseStats({ ...course, lessons: [third, { ...first, completed: false }] })
  assert.equal(resumed.resume.id, first.id)
  assert.equal(courseStats({ ...course, lessons: [gap] }).resume, undefined)
  assert.equal(courseStats({ ...course, lessons: [] }).percentage, 0)
  const many = [...Array(499).fill(first), third]
  assert.notEqual(courseStats({ ...course, lessons: many }).percentage, 100)
  assert.equal(courseStats({ ...course, lessons: [first] }).percentage, 100)
  assert.deepEqual(courseStats({ ...course, lessons: many }).noteIds, ['n1', 'n3'])
})

test('Markdown includes a linked directory, preserves missing chapters, tables and fenced headings', () => {
  const notes = [
    { id: first.note_id, content: '# 原理\n## 小结\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n~~~sh\n# example\n~~~' },
    { id: third.note_id, content: '章节\r\n====\r\n\r\n算法\n----\n实践' },
    { id: 'private', content: '无关信息' },
  ]
  const result = courseMarkdown(course, notes)
  assert.ok(result.startsWith('# 入门指南\n\n## 课程目录'))
  assert.ok(result.includes('2. [第二讲](#lesson-2)（暂无笔记）'))
  assert.ok(result.includes('<a id="lesson-2"></a>\n\n## 2. 第二讲\n\n> 暂无笔记'))
  assert.ok(result.includes('### 原理\n#### 小结\n\n| A | B |\n|---|---|\n| 1 | 2 |'))
  assert.ok(result.includes('~~~sh\n# example\n~~~'))
  assert.ok(result.includes('### 章节\n\n#### 算法\n实践'))
  assert.ok(result.includes('练习 \\[数组\\]'))
  assert.ok(!result.includes('无关信息'))
  assert.throws(() => courseMarkdown(course, [notes[0]]), /刷新/)
})

test('edit, sync, progress and removal respect the current course version and account', async t => {
  const calls = mock(t, Response.json([course]), Response.json(course), Response.json(course),
    Response.json(course), Response.json(course), new Response(null, { status: 204 }))
  assert.deepEqual(await courseApi.list(account, signal), [course])
  await courseApi.create(account, { title: course.title, note_ids: [first.note_id] })
  await courseApi.update(account, course, { order: [first.id, third.id] })
  await courseApi.sync(account, course.id)
  await courseApi.progress(account, course.id, first.id, { completed: false, current: true })
  await courseApi.remove(account, course)
  assert.deepEqual(JSON.parse(calls[1].body), { title: course.title, note_ids: [first.note_id] })
  assert.deepEqual(JSON.parse(calls[2].body), { expected_updated_at: course.updated_at, order: [first.id, third.id] })
  assert.equal(calls[3].url, '/api/courses/a%2Fb/sync')
  assert.equal(calls[4].url, '/api/courses/a%2Fb/lessons/a%2F1')
  assert.deepEqual(JSON.parse(calls[4].body), { completed: false, current: true })
  assert.equal(calls[5].method, 'DELETE')
  assert.equal(calls[5].url, '/api/courses/a%2Fb?expected_updated_at=2026-01-01')
})

test('course summaries stream once, with an explicit model version and expected sources', async t => {
  const calls = mock(t, stream({ type: 'delta', text: '# 要点' }, { type: 'delta', text: '\n正文' }, { type: 'done', note_id: 'new' }))
  const parts = []
  assert.equal(await courseApi.summarize(account, course, 17, signal, value => parts.push(value)), 'new')
  assert.deepEqual(parts, ['# 要点', '\n正文'])
  assert.equal(calls.length, 1)
  assert.equal(calls[0].headers.get('X-Expected-Model-Version'), '17')
  assert.deepEqual(JSON.parse(calls[0].body), { expected_updated_at: course.updated_at, expected_sources: course.sources_version })
  assert.equal(calls[0].url, '/api/courses/a%2Fb/summary')
})

test('bad course data, model conflicts, interrupted summaries and missing ids surface errors', async t => {
  mock(t, Response.json([{ ...course, lessons: [null] }]), Response.json({ detail: 'Model changed' }, { status: 409 }),
    stream({ type: 'delta', text: 'partial' }), stream({ type: 'done' }), stream({ type: 'error', message: '来源已变化' }))
  await assert.rejects(courseApi.list(account), /不完整/)
  for (const pattern of [/模型设置/, /中断/, /响应无效/, /来源已变化/]) {
    await assert.rejects(courseApi.summarize(account, course, 17, signal, () => {}), pattern)
  }
})
