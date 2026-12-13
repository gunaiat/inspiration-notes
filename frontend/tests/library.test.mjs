import test from 'node:test'
import assert from 'node:assert/strict'
import { buildLibrary, filterLibrary, noteExcerpt } from '../build/tests/library.js'

test('list excerpts omit the video source and common Markdown syntax, keeping timestamps', () => {
  const text = '视频来源：<https://www.bilibili.com/video/BV1DACxzEEy1/>\n\n## 行前准备\n- **目的地** [00:01:00]\n> [地图](https://example.com)'
  assert.equal(noteExcerpt(text), '行前准备 目的地 [00:01:00] 地图')
})

const saved = { id: 'n', title: '新标题', model: 'qwen-example', content: '## Fourier', updated_at: '2026-01-04T00:00:00Z' }
const manual = { ...saved, id: 'm', title: '手写', model: null, content: '', updated_at: '2026-01-02T00:00:00Z' }
const job = { id: 'j', status: 'completed', title: '原视频', note_id: 'n', note_type: '课程笔记',
  url: 'https://b23.tv/xyz', created_at: '2026-01-01T00:00:00Z' }
const running = { id: 'r', status: 'transcribing', url: 'https://b23.tv/demo', created_at: '2026-01-03T00:00:00Z' }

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
