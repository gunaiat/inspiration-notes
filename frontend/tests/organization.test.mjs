import test from 'node:test'
import assert from 'node:assert/strict'
import { buildLibrary, filterLibrary, groupVersions, noFilters, selectedNote, splitTags } from '../build/tests/library.js'
import { descendants, folderOptions, organizationApi } from '../build/tests/organizationApi.js'

const folders = [
  { id: 'child', parent_id: 'root', name: '后端' },
  { id: 'leaf', parent_id: 'child', name: 'Git' },
  { id: 'other', parent_id: null, name: '生活' },
  { id: 'root', parent_id: null, name: '学习' },
]
const url = 'https://www.bilibili.com/video/BV1xx411c7mD/'
const notes = Array.from({ length: 5 }, (_, i) => ({
  id: 'n' + i, title: '同名', content: i === 3 ? '视频来源：<' + url + '?p=1>\n正文' : '正文',
  updated_at: '2026-01-0' + (i + 1) + 'T12:30:00', model: i === 0 ? 'demo' : null,
}))
const items = [
  { id: 'n0', revision: 5, folder_id: 'leaf', tags: ['读书', 'Git'], favorite: true, pinned: true, url, template_id: 'course' },
  { id: 'n1', revision: 1, folder_id: 'root', tags: ['学习'], url: url + '?p=2' },
  { id: 'n2', revision: 1, folder_id: 'other', tags: [], url: url + '?t=12&p=1' },
]
const rows = buildLibrary(notes, [], items)
const ids = entries => entries.map(entry => entry.note.id)

test('folder paths and filters include descendants but never siblings', () => {
  assert.deepEqual(folderOptions(folders).map(item => item.path), ['生活', '学习', '学习 / 后端', '学习 / 后端 / Git'])
  assert.deepEqual([...descendants(folders, 'child')], ['child', 'leaf'])
  const select = folder => ids(filterLibrary(rows, 'all', '', { ...noFilters, folder }, folders))
  assert.deepEqual(select('root'), ['n0', 'n1'])
  assert.deepEqual(select('child'), ['n0'])
  assert.deepEqual(select('unfiled'), ['n4', 'n3'])
})

test('pinning, case-insensitive tags, combined filters and local inclusive dates', () => {
  assert.deepEqual(ids(rows), ['n0', 'n4', 'n3', 'n2', 'n1'])
  assert.deepEqual(splitTags(' Git,学习 ，git、开发、 '), ['Git', '学习', '开发'])
  const options = { ...noFilters, tag: 'git', type: '课程笔记', model: 'demo', from: '2026-01-01', to: '2026-01-01' }
  assert.deepEqual(ids(filterLibrary(rows, 'favorites', '读书', options)), ['n0'])
  assert.deepEqual(filterLibrary(rows, 'all', '', { ...options, to: '2025-12-31' }), [])
  assert.deepEqual(selectedNote(rows[0]), { id: 'n0', expected_updated_at: notes[0].updated_at, revision: 5 })
  assert.equal(selectedNote(rows[1]).revision, 0)
})

test('only matching video and part are grouped, retaining all versions for bulk actions', () => {
  assert.deepEqual(groupVersions(rows, true).map(ids), [['n0', 'n3', 'n2'], ['n4'], ['n1']])
  assert.equal(groupVersions(rows, false).length, rows.length)
  assert.equal(groupVersions(rows.slice(1, 2), true)[0][0].note.id, 'n4')
})

test('organization APIs always pin the account, revisions and folder paths and never include note contents', async t => {
  const account = 'reader@example.com'
  const replies = [Response.json(folders), Response.json(folders[1]), new Response(null, { status: 204 }),
    new Response(null, { status: 204 }), Response.json({ detail: 'Note changed' }, { status: 409 })]
  const fetch = t.mock.method(globalThis, 'fetch', async () => replies.shift())
  assert.deepEqual(await organizationApi.folders(account), folders)
  const folder = { ...folders[1], id: 'x/y', version: 3 }
  await organizationApi.saveFolder(account, '改名', null, folder)
  await organizationApi.removeFolder(account, folder)
  const selected = [selectedNote(rows[0])]
  await organizationApi.change(account, selected, { favorite: false, folder_id: null })
  await assert.rejects(organizationApi.remove(account, selected), /已变更/)
  const requests = fetch.mock.calls.map(call => call.arguments)
  assert.equal(requests[1][0], '/api/organization/folders/x%2Fy')
  assert.equal(requests[2][0], '/api/organization/folders/x%2Fy?version=3')
  assert.deepEqual(JSON.parse(requests[3][1].body), { notes: selected, favorite: false, folder_id: null })
  assert.deepEqual(JSON.parse(requests[4][1].body), { notes: selected })
  for (const [, options] of requests) {
    assert.equal(options.headers.get('X-Expected-Account'), account)
    assert.equal(options.cache, 'no-store')
    assert.equal(options.credentials, 'same-origin')
  }
})
