import assert from 'node:assert/strict'
import test from 'node:test'
import { AdminError, adminApi, maxCallLimit } from '../build/tests/adminApi.js'

const account = 'admin@example.com'
const user = {
  email: account, id: 'user/1', is_admin: true, is_active: true, created_at: 1234,
  calls: 2, total_tokens: 348, ai_call_limit: null,
}
const overview = {
  users: [user], note_count: 4, file_count: 1,
  events: [{ actor: account, action: 'settings_saved', target: null, created_at: 5678 }],
}
const fields = {
  version: 4, registration_enabled: true, upload_limit_mb: 3, ai_model: 'qwen-plus', vision_model: 'qwen3-vl-plus',
  mail_backend: 'smtp', smtp_host: 'smtp.example.com', smtp_port: 587, smtp_security: 'starttls',
  smtp_from: account, smtp_username: account,
}
const saved = { ...fields, smtp_password_set: true, ai_key_set: true }
const success = () => new Response(null, { status: 204 })

function form(changes = {}) {
  const data = new FormData()
  for (const [key, value] of Object.entries({ ...fields, smtp_password: '', ai_key: '', ...changes })) {
    if (value !== false) data.set(key, value)
  }
  return data
}

function mockFetch(t, ...responses) {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    requests.push({ url, ...options })
    const next = responses.shift()
    if (next instanceof Error) throw next
    return next
  })
  t.after(() => {
    for (const request of requests) {
      assert.equal(request.headers.get('X-Expected-Account'), account)
      assert.equal(request.credentials, 'same-origin')
      assert.equal(request.mode, 'same-origin')
      assert.equal(request.redirect, 'error')
      assert.equal(request.cache, 'no-store')
    }
  })
  return requests
}

test('admin reads validate counters, log entries and secret-free settings', async (t) => {
  const requests = mockFetch(t, Response.json(overview), Response.json(saved),
    Response.json({ ...overview, users: [{ ...user, calls: -1 }] }), Response.json({ ...overview, events: [null] }),
    Response.json({ ...saved, smtp_password: 'private' }), Response.json({ ...saved, ai_key: 'private' }))
  const { signal } = new AbortController()
  assert.deepEqual(await adminApi.overview(account, signal), overview)
  assert.deepEqual(await adminApi.settings(account), saved)
  assert.equal(requests[0].url, '/api/admin/overview')
  assert.equal(requests[0].signal, signal)
  assert.equal(requests[1].url, '/api/admin/settings')
  assert.equal(requests[1].method, 'GET')
  for (const read of [adminApi.overview, adminApi.overview, adminApi.settings, adminApi.settings]) {
    await assert.rejects(read(account), /无法读取/)
  }
})

test('PUT keeps the loaded version and omits blank credentials unless clearing is explicit', async (t) => {
  const next = { ...saved, version: 5, registration_enabled: false }
  const cleared = { ...next, mail_backend: 'disabled', ai_key_set: false, smtp_password_set: false }
  const requests = mockFetch(t, Response.json(next), Response.json(cleared))
  assert.deepEqual(await adminApi.saveSettings(account, saved, form({
    registration_enabled: false, version: 99, ai_key_set: true, unexpected: 'ignore',
  })), next)
  assert.equal(requests[0].method, 'PUT')
  assert.equal(requests[0].url, '/api/admin/settings')
  assert.equal(requests[0].headers.get('Content-Type'), 'application/json')
  assert.deepEqual(JSON.parse(requests[0].body), { ...fields, registration_enabled: false })
  await adminApi.saveSettings(account, saved, form({
    mail_backend: 'disabled', clear_smtp_password: true, clear_ai_key: true, ai_key: 'ignored',
  }))
  assert.deepEqual(JSON.parse(requests[1].body), { ...fields, mail_backend: 'disabled', smtp_password: '', ai_key: '' })
})

test('changing the SMTP destination needs a new password or explicit removal', async (t) => {
  const requests = mockFetch(t, Response.json(saved), Response.json(saved))
  const changes = [{ smtp_host: 'other.example.com' }, { smtp_port: 465 }, { smtp_security: 'ssl' }, { smtp_username: 'other' }]
  for (const change of changes) {
    await assert.rejects(adminApi.saveSettings(account, saved, form(change)), /重新输入/)
  }
  await assert.rejects(adminApi.saveSettings(account, saved, form({ clear_smtp_password: true })), /同时/)
  assert.equal(requests.length, 0)
  const credentials = { smtp_host: 'other.example.com', smtp_password: 'new', ai_key: 'replacement' }
  await adminApi.saveSettings(account, saved, form(credentials))
  assert.deepEqual(JSON.parse(requests[0].body), { ...fields, ...credentials })
  await adminApi.saveSettings(account, saved, form({ smtp_username: '', clear_smtp_password: true }))
  assert.deepEqual(JSON.parse(requests[1].body), { ...fields, smtp_username: '', smtp_password: '' })
})

test('invalid settings never send or echo a credential', async (t) => {
  const requests = mockFetch(t)
  for (const change of [{ ai_key: 'private value' }, { ai_model: 'bad/model' }, { vision_model: 'bad/model' }, { smtp_host: 'https://example.com' }]) {
    await assert.rejects(adminApi.saveSettings(account, saved, form(change)), (err) =>
      err instanceof AdminError && !err.message.includes('private'))
  }
  assert.equal(requests.length, 0)
})

test('user updates preserve null vs zero and block admin deactivation and invalid quotas', async (t) => {
  const requests = mockFetch(t, success(), success())
  await assert.rejects(adminApi.updateUser(account, user, false, null), /管理员/)
  for (const limit of [-1, 1.5, maxCallLimit + 1]) {
    await assert.rejects(adminApi.updateUser(account, user, true, limit), /整数/)
  }
  assert.equal(requests.length, 0)
  await adminApi.updateUser(account, user, true, 0)
  await adminApi.updateUser(account, { ...user, is_admin: false }, false, null)
  assert.equal(requests[0].method, 'PATCH')
  assert.equal(requests[0].url, '/api/admin/users/user%2F1')
  const expected = { is_active: true, ai_call_limit: null }
  assert.deepEqual(JSON.parse(requests[0].body), { is_active: true, ai_call_limit: 0, expected })
  assert.deepEqual(JSON.parse(requests[1].body), { is_active: false, ai_call_limit: null, expected })
})

test('service tests only post to saved settings endpoints without retries or a body', async (t) => {
  const requests = mockFetch(t, success(), success(), new Response('private', { status: 502 }), Response.json({}))
  await adminApi.test(account, 'smtp')
  await adminApi.test(account, 'ai')
  await assert.rejects(adminApi.test(account, 'ai'), /模型权限/)
  await assert.rejects(adminApi.test(account, 'smtp'), /无法读取/)
  assert.equal(requests.length, 4)
  assert.equal(requests[0].url, '/api/admin/settings/test-smtp')
  assert.equal(requests[1].url, '/api/admin/settings/test-ai')
  for (const request of requests) {
    assert.equal(request.method, 'POST')
    assert.equal(request.body, undefined)
  }
})

test('network, conflict and validation failures never echo server or credential details', async (t) => {
  const failures = [400, 401, 403, 409, 422, 502, 503].map((status) => new Response('private', { status }))
  const requests = mockFetch(t, ...failures, new Response('private'), new Error('private'))
  for (let i = 0; i < failures.length + 2; i++) {
    await assert.rejects(adminApi.saveSettings(account, saved, form({ ai_key: 'private' })), (err) =>
      err instanceof AdminError && !err.message.includes('private'))
  }
  await assert.rejects(adminApi.overview(account, AbortSignal.abort()), { name: 'AbortError' })
  assert.equal(requests.length, failures.length + 2)
})
