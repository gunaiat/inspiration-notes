import test from 'node:test'
import assert from 'node:assert/strict'
import { buildLibrary, confirmNoteDeletion, deleteSavedNote, filterLibrary, formatDate, groupVersions, noteExcerpt } from '../build/tests/library.js'

test('private file identifiers stay out of titles, and versions group by source and video ID', () => {
  const file = 'local-media://' + 'a'.repeat(64)
  const tasks = [{ id: 'f', url: file, status: 'paused' }]
  const rows = buildLibrary([], tasks)
  assert.equal(rows[0].title, '音视频文件')
  assert.deepEqual(filterLibrary(rows, 'paused', '本地文件'), rows)
  assert.deepEqual(filterLibrary(rows, 'active', ''), [])
  const first = 'https://www.youtube.com/watch?v=AAAAAAAAAAA'
  const second = 'https://www.youtube.com/watch?v=BBBBBBBBBBB'
  const versions = [file, first, second, first, file].map((url, index) => ({
    id: String(index), note: { id: String(index) }, meta: { url },
  }))
  assert.deepEqual(groupVersions(versions, true).map(group => group.length), [2, 2, 1])
})

test('list excerpts omit the video source and common Markdown syntax, keeping timestamps', () => {
  const text = '视频来源：<https://www.bilibili.com/video/BV1DACxzEEy1/>\n\n## 行前准备\n- **目的地** [00:01:00]\n> [地图](https://example.com)'
  assert.equal(noteExcerpt(text), '行前准备 目的地 [00:01:00] 地图')
})

const saved = { id: 'n', title: '新标题', model: 'qwen-example', content: '## Fourier', updated_at: '2026-01-04T00:00:00Z' }
const manual = { ...saved, id: 'm', title: '手写', model: null, content: '', updated_at: '2026-01-02T00:00:00Z' }
const job = { id: 'j', status: 'completed', title: '原视频', note_id: 'n', note_type: '课程笔记',
  url: 'https://b23.tv/xyz', created_at: '2026-01-01T00:00:00Z' }
const running = { id: 'r', status: 'transcribing', url: 'https://b23.tv/demo', created_at: '2026-01-03T00:00:00Z' }

test('same-titled notes with and without a task delete only the selected saved version', async (t) => {
  const older = { ...manual, title: saved.title }
  const rows = buildLibrary([older, saved], [job])
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    requests.push([options.method, url, options.headers.get('X-Expected-Account')])
    return new Response(null, { status: 204 })
  })
  for (const row of rows) await deleteSavedNote('reader@example.com', row.note)
  assert.deepEqual(requests, [saved, older].map((note) => [
    'DELETE', '/api/notes/' + note.id + '?expected_updated_at=' + encodeURIComponent(note.updated_at), 'reader@example.com',
  ]))
})

test('confirmation identifies the selected copy and warns about deletion of its task and unsaved edits', (t) => {
  const prompts = []
  globalThis.window = { confirm: (text) => { prompts.push(text); return false } }
  t.after(() => { delete globalThis.window })
  assert.equal(confirmNoteDeletion(saved, true), false)
  assert.ok(prompts[0].includes(saved.title) && prompts[0].includes(formatDate(saved.updated_at)))
  assert.match(prompts[0], /关联任务.*未保存.*无法撤销/)
})

test('a stale note version fails without falling back to deleting its task', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json({ detail: 'Note has changed' }, { status: 409 }))
  await assert.rejects(deleteSavedNote('reader@example.com', saved), /其他页面修改/)
  assert.equal(fetch.mock.callCount(), 1)
  assert.match(fetch.mock.calls[0].arguments[0], /^\/api\/notes\/n\?/)
})

test('model searches follow the displayed label for tasks before a note exists', () => {
  const rows = buildLibrary([saved], [{ ...running, model: 'draft-model' }, { ...job, model: 'old-model' }])
  assert.deepEqual(filterLibrary(rows, 'active', 'DRAFT-model').map((row) => row.task.id), ['r'])
  assert.deepEqual(filterLibrary(rows, 'all', 'old-model'), [])
})

test('one row per video note with its latest title, current contents and source task', () => {
  const rows = buildLibrary([manual, saved], [running, job])
  assert.deepEqual(rows.map((r) => r.title), ['新标题', running.url, '手写'])
  assert.equal(rows[0].note, saved)
  assert.equal(rows[0].task, job)
  for (const query of ['  fourier ', 'xyz', '原视频', '课程笔记', '新标题', ' QWEN-EXAMPLE ']) {
    assert.deepEqual(filterLibrary(rows, 'all', query), [rows[0]])
  }
  assert.deepEqual(filterLibrary(rows, 'notes', ''), [rows[0], rows[2]])
  assert.deepEqual(filterLibrary(rows, 'tasks', ''), [rows[0], rows[1]])
  assert.deepEqual(filterLibrary(rows, 'active', ''), [rows[1]])
})

test('previous links and unsuccessful tasks remain available independently of notes', () => {
  const tasks = ['failed', 'cancelled', 'awaiting_integration', 'completed'].map((status) => ({
    ...job, id: status, note_id: null, status,
  }))
  const rows = buildLibrary([], tasks)
  assert.equal(filterLibrary(rows, 'tasks', '').length, 4)
  assert.equal(filterLibrary(rows, 'active', '').length, 0)
  assert.equal(filterLibrary(rows, 'notes', '').length, 0)
  const kept = buildLibrary([saved], [])
  assert.equal(kept[0].note, saved)
  assert.equal(filterLibrary(kept, 'tasks', '').length, 0)
})
