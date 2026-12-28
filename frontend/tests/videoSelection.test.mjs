import test from 'node:test'
import assert from 'node:assert/strict'
import { parseTime, checkClips, glossaryError, selectionLabel } from '../build/tests/videoSelection.js'
import { tasksApi } from '../build/tests/tasksApi.js'

test('time fields accept short times and Chinese colons without rebasing long videos', () => {
  assert.equal(parseTime('02：03：07'), 7387)
  assert.equal(parseTime('1:07'), 67)
  assert.equal(parseTime('99:59:59'), 359999)
  for (const text of ['00:00:60','60:12','abc','-01:30','100:00:00']) assert.ok(Number.isNaN(parseTime(text)))
  assert.deepEqual(checkClips([['01:00', '02:00'], ['02:03:07', '03:00:00']], 10800),
    { ranges: [[60,120], [7387,10800]], total: 3473, error: '' })
  assert.equal(selectionLabel('[[60,120],[7387,10800]]'), '00:01:00 – 00:02:00、02:03:07 – 03:00:00')
})

test('invalid intervals never pass as a valid selection', () => {
  for (const clips of [
    [['00:00','00:00']], [['00:00','02:00:01']], [['11:00','09:00']],
    [['00:00','00:30'],['00:29','00:40']], [['00:01','00:03'],['00:04','02:00:04']],
  ]) assert.ok(checkClips(clips).error)
  assert.ok(checkClips([['00:00','05:00']], 299).error)
  assert.equal(checkClips([['01:00:00','03:00:00']], 10800).error, '')
  assert.equal(checkClips([]).error, '')
})

test('glossary accepts literal technical terms and rejects duplicate and malformed keys', () => {
  assert.equal(glossaryError('加加=C++\n点奈特=.NET\n'), '')
  for (const text of ['a=b\na=c','a=','a=b=c','x=[01:00]','没有等号']) assert.ok(glossaryError(text))
})

test('preview omits private terms and generation retains choice and time selection', async t => {
  const received = []
  t.mock.method(globalThis, 'fetch', async (path, init) => {
    received.push([path, JSON.parse(init.body)])
    return Response.json(path.endsWith('/preview') ? {
      url: 'test', title: '', author: '', cover: '', duration: 45, part: 1, offline: false, notes: [],
      parts: [{url: 'test', title: 'test', duration:45, part:1}], cache:'none', cache_model:null,
    } : { id: 'id', url: 'test', status: 'resolving', created_at: 'now' })
  })
  const input = { url: 'test', source_mode: 'asr', ranges: [[1, 5]], glossary: '代号=私人词条' }
  await tasksApi.preview('one@example.com', input, 0, new AbortController().signal)
  await tasksApi.generate('one@example.com', input, 0)
  assert.deepEqual(received[0][1], { url:'test', source_mode:'asr', ranges:[[1,5]] })
  assert.deepEqual(received[1][1], input)
})
