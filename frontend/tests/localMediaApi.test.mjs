import assert from 'node:assert/strict'
import test from 'node:test'
import { validateUpload, validateDirect, isDirectMedia, importDirect, discardMedia, uploadMedia } from '../build/tests/localMediaApi.js'

const account = 'reader@example.com'
const direct = 'https://media.example.org/lesson.mp4'
const media = { url: 'local-media://' + 'a'.repeat(64), title: '课程', duration: 30, has_audio: true, has_subtitles: false, size: 123 }

test('support known containers, rejecting paths and large uploads before sending', () => {
  assert.equal(isDirectMedia(direct), true)
  for (const ext of ['mp4', 'mkv', 'webm', 'avi', 'mov', 'WAV', 'm4a', 'mp3', 'aac', 'flac']) {
    validateUpload({ name: '示例.' + ext, size: 1024 ** 3 })
    validateDirect('https://media.example.org/files/lesson.' + ext)
  }
  for (const name of ['../lesson.mp4', 'D:\\class.mp4', 'class.m3u8', '.mp4', 'lesson\n.mp4']) {
    assert.throws(() => validateUpload({ name, size: 1 }))
  }
  assert.throws(() => validateUpload({ name: 'lesson.mp3', size: 0 }), /为空/)
  assert.throws(() => validateUpload({ name: 'lesson.mp3', size: 1024 ** 3 + 1 }), /1 GiB/)
  for (const value of [direct + '?signature=key', direct + '#part', 'http://cdn.example.org/a.mp3',
    'https://foo@cdn.example.org/a.mp3', 'https://127.0.0.1/a.mp3', 'https://host.local/a.mp3',
    'https://cdn.example.org/stream.m3u8', 'https://cdn.example.org:444/lesson.mov']) {
    assert.equal(isDirectMedia(value), false)
    assert.throws(() => validateDirect(value))
  }
})

test('import and cleanup are account-bound and invalid preview results never become file IDs', async t => {
  const calls = []
  const replies = [Response.json(media, { status: 201 }), new Response(null, { status: 204 }),
    Response.json({ ...media, url: direct }, { status: 201 }), Response.json({ detail: '不支持的文件格式。' }, { status: 422 })]
  t.mock.method(globalThis, 'fetch', async (path, request) => {
    calls.push([path, request.method, request.headers['X-Expected-Account'], JSON.parse(request.body)])
    return replies.shift()
  })
  const { signal } = new AbortController()
  assert.deepEqual(await importDirect(account, direct, signal), media)
  await discardMedia(account, direct)
  await discardMedia(account, media.url)
  assert.deepEqual(calls, [
    ['/api/local-media/direct', 'POST', account, { url: direct }],
    ['/api/local-media', 'DELETE', account, { url: media.url }],
  ])
  await assert.rejects(importDirect(account, direct, signal), /无法读取文件信息/)
  await assert.rejects(importDirect(account, direct, signal), /不支持的文件格式/)
})

test('upload sends raw bytes with an encoded filename, reports progress and supports cancellation', async t => {
  const file = new File(['sample'], '课堂 01.mp3')
  const progress = []
  const headers = {}
  let request
  const old = globalThis.XMLHttpRequest
  t.after(() => {
    if (old) globalThis.XMLHttpRequest = old
    else delete globalThis.XMLHttpRequest
  })
  globalThis.XMLHttpRequest = class {
    upload = {}
    open(method, path) { assert.equal(method, 'POST'); assert.equal(path, '/api/local-media') }
    setRequestHeader(key, value) { headers[key] = value }
    send(data) { assert.equal(data, file); request = this }
    abort() { this.onabort(); this.onloadend() }
  }
  const controller = new AbortController()
  const response = uploadMedia(account, file, controller.signal, value => progress.push(value))
  request.upload.onprogress({ lengthComputable: true, total: 4, loaded: 3 })
  request.response = media
  request.status = 201
  request.onload()
  request.onloadend()
  assert.deepEqual(await response, media)
  assert.deepEqual(progress, [75])
  assert.equal(headers['X-Expected-Account'], account)
  assert.equal(headers['X-File-Name'], encodeURIComponent(file.name))
  assert.equal(headers['Content-Type'], 'application/octet-stream')
  const interrupted = uploadMedia(account, file, controller.signal, () => {})
  controller.abort()
  await assert.rejects(interrupted, { name: 'AbortError' })
})
