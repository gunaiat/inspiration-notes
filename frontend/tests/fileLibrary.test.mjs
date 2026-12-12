import assert from 'node:assert/strict'
import test from 'node:test'
import { formatFileSize, splitFileName, validateFileName } from '../build/tests/fileLibrary.js'
import { filesApi } from '../build/tests/filesApi.js'
import { formatTranscript, readTranscriptFile } from '../build/tests/transcript.js'

const account = 'alice@example.com'
const bytes = new TextEncoder().encode('\uFEFF1\r\n00:00:03,000 --> 00:00:05,000\r\n开场白\r\n')
const version = '2026-01-01T10:00:00.000001Z'
const file = { id: 'f-1', name: '课程 01+100%.SRT', size: bytes.length, created_at: version, updated_at: version }

function mockFetch(t, ...responses) {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    requests.push({ url, method: 'GET', ...options })
    return responses.shift()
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

test('upload preserves bytes and sends the chosen UTF-8 name in a header', async (t) => {
  const requests = mockFetch(t, Response.json(file, { status: 201 }), Response.json([file]))
  const source = new File([bytes], 'original.srt')
  assert.deepEqual(await filesApi.upload(account, source, file.name), file)
  assert.deepEqual(await filesApi.list(account), { items: [file], limitMB: 4 })
  assert.deepEqual(requests.map(({ method, url }) => [method, url]), [['POST', '/api/files'], ['GET', '/api/files']])
  const { headers, body } = requests[0]
  assert.equal(headers.get('Content-Type'), 'application/octet-stream')
  assert.equal(headers.get('X-File-Name'), encodeURIComponent(file.name))
  assert.deepEqual(new Uint8Array(await new Response(body).arrayBuffer()), bytes)
})

test('the saved upload limit is reflected on load and when it changes mid-upload', async (t) => {
  mockFetch(t, Response.json([], { headers: { 'X-Upload-Limit-MB': '3' } }),
    new Response(null, { status: 413, headers: { 'X-Upload-Limit-MB': '1' } }))
  assert.deepEqual(await filesApi.list(account), { items: [], limitMB: 3 })
  await assert.rejects(filesApi.upload(account, new File([bytes], file.name), file.name), /1 MB/)
})

test('download keeps the BOM and CRLF for export and reuses the subtitle parser for drafts', async (t) => {
  const requests = mockFetch(t, new Response(bytes), new Response(bytes.slice(1)))
  const { signal } = new AbortController()
  const downloaded = await filesApi.read(account, file, signal)
  assert.equal(requests[0].url, '/api/files/f-1')
  assert.equal(requests[0].signal, signal)
  assert.equal(downloaded.name, file.name)
  assert.deepEqual(new Uint8Array(await downloaded.arrayBuffer()), bytes)
  assert.equal(formatTranscript(await readTranscriptFile(downloaded), true), '[00:00:03] 开场白')
  await assert.rejects(filesApi.read(account, file), /文件大小不符/)
})

test('rename and delete each use the version the user saw', async (t) => {
  const renamed = { ...file, name: '新标题.SRT', updated_at: '2026-01-01T10:00:00.000002Z' }
  const requests = mockFetch(t, Response.json(renamed), new Response(null, { status: 204 }))
  const saved = await filesApi.rename(account, file, renamed.name)
  assert.deepEqual(saved, renamed)
  await filesApi.remove(account, saved)
  const [patch, deletion] = requests
  assert.equal(patch.method, 'PATCH')
  assert.equal(patch.url, '/api/files/f-1')
  assert.deepEqual(JSON.parse(patch.body), { name: renamed.name, expected_updated_at: version })
  assert.equal(deletion.method, 'DELETE')
  assert.equal(deletion.url, '/api/files/f-1?expected_updated_at=' + encodeURIComponent(renamed.updated_at))
})

test('a switched account is distinguished from a stale file and an expired session', async (t) => {
  mockFetch(t,
    Response.json({ detail: 'Account changed' }, { status: 409 }),
    Response.json({ detail: 'File has changed since it was loaded' }, { status: 409 }),
    new Response(null, { status: 401 }),
    new Response(null, { status: 413 }),
  )
  await assert.rejects(filesApi.read(account, file), /切换账号/)
  await assert.rejects(filesApi.remove(account, file), /其他页面修改/)
  await assert.rejects(filesApi.list(account), /登录已失效/)
  await assert.rejects(filesApi.upload(account, new File([bytes], file.name), file.name), /4 MB/)
})

test('file names preserve the final suffix, count Unicode code points and reject unsafe names', () => {
  assert.deepEqual(splitFileName('课程.01.SRT'), { stem: '课程.01', suffix: '.SRT' })
  assert.deepEqual(splitFileName('文稿'), { stem: '文稿', suffix: '' })
  for (const name of [file.name, '字幕.vtt', '📚'.repeat(176) + '.txt']) assert.equal(validateFileName(name), '')
  for (const name of ['文稿', '.srt', 'a.pdf', '字'.repeat(177) + '.txt', ' a.txt', '../a.txt', 'a\\b.vtt',
    'a\nb.srt', 'a\u200Bb.txt', 'a\u2028b.txt', 'a\u202Eb.txt', 'a\uFEFFb.txt', 'CON.txt', 'CONOUT$.vtt', 'lpt².1.srt']) {
    assert.notEqual(validateFileName(name), '', name)
  }
})

test('file sizes change units at binary thresholds', () => {
  assert.deepEqual([0, 1023, 1024, 1536, 1024 ** 2, 4 * 1024 ** 2].map(formatFileSize),
    ['0 B', '1023 B', '1.0 KB', '1.5 KB', '1.0 MB', '4.0 MB'])
})
