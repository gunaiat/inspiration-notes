import assert from 'node:assert/strict'
import test from 'node:test'
import { authApi } from '../build/tests/authApi.js'

test('login needs only email and password, registration also submits a code', async (t) => {
  const email = 'member@example.com'
  const password = ' keep spaces '
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(options.credentials, 'same-origin')
    assert.equal(options.cache, 'no-store')
    assert.equal(options.method, 'POST')
    requests.push([url, JSON.parse(options.body)])
    if (url.endsWith('request-code')) return new Response(null, { status: 204, headers: { 'X-Code-Delivery': 'console' } })
    return Response.json({ email, is_admin: url.endsWith('setup-admin') })
  })
  assert.equal(await authApi.requestCode(email), 'console')
  assert.equal((await authApi.register(email, '012345', password)).is_admin, false)
  assert.equal((await authApi.login(email, password)).email, email)
  assert.equal((await authApi.setupAdmin(email, password, 'local-test')).is_admin, true)
  assert.deepEqual(requests, [
    ['/api/auth/request-code', { email }],
    ['/api/auth/register', { email, code: '012345', password }],
    ['/api/auth/login', { email, password }],
    ['/api/auth/setup-admin', { email, password, token: 'local-test' }],
  ])
})

test('auth errors never display response data or submitted credentials', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail: 'sensitive input' }, { status: 401 }))
  await assert.rejects(authApi.login('user@example.com', 'sensitive input'), (error) =>
    error.status === 401 && error.message.includes('邮箱或密码错误') && !error.message.includes('sensitive'))
})
