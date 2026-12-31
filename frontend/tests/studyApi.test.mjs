import assert from 'node:assert/strict'
import test from 'node:test'
import { studyInput, studySources } from '../build/tests/studyApi.js'

const notes = [{ id: 'a', title: '第一课', updated_at: 'yesterday' }, { id: 'b', title: '第二课', updated_at: 'today' }]

test('study selection preserves explicit order and revisions without including content', () => {
  assert.deepEqual(studyInput(4, notes, ['b', 'a']), {
    count: 4, note_ids: ['b', 'a'], expected_revisions: ['today', 'yesterday'],
  })
  for (const ids of [[], ['c'], ['b', 'b']]) assert.throws(() => studyInput(5, notes, ids))
  for (const count of [0, 0.5, NaN, 21]) assert.throws(() => studyInput(count, notes, ['a']))
})

test('course selection does not also send a previously selected note', () => {
  const course = { id: 'course', sources_version: 'version', lessons: [{ note_id: 'b' }] }
  assert.deepEqual(studyInput(1, notes, ['a'], course), {
    count: 1, course_id: 'course', expected_sources: 'version',
  })
  assert.throws(() => studyInput(1, notes, ['a'], { ...course, lessons: [] }))
})

test('study catalog checks account, errors and response shape', async t => {
  const signal = new AbortController().signal
  const request = t.mock.method(globalThis, 'fetch', async () => Response.json(notes))
  assert.deepEqual(await studySources('me', signal), notes)
  const [path, options] = request.mock.calls[0].arguments
  assert.equal(path, '/api/study/sources')
  assert.equal(options.headers['X-Expected-Account'], 'me')
  assert.equal(options.cache, 'no-store')
  request.mock.mockImplementation(async () => Response.json([{ id: 'a' }]))
  await assert.rejects(studySources('me', signal), /读取笔记/)
  request.mock.mockImplementation(async () => Response.json({}, { status: 409 }))
  await assert.rejects(studySources('me', signal), /登录状态/)
})
