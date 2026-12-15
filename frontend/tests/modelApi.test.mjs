import assert from 'node:assert/strict'
import test from 'node:test'
import { bailianAsrModel, deepseekBase, deepseekModels, modelApi, ModelError } from '../build/tests/modelApi.js'

const account = 'alice@example.com'
const connection = { version: 3, provider: 'deepseek', base_url: 'https://api.deepseek.com' }
const draft = { ...connection, enabled: true, model: 'deepseek-flash' }
const saved = { ...draft, api_key_set: true, system_configured: true, system_model: 'qwen-plus' }
const defaultConfig = { ...saved, version: 0, enabled: false, api_key_set: false }
const custom = { ...draft, provider: 'custom', base_url: 'https://api.example.com/v1', model: 'org/模型:tag' }
const key = 'private-test-value'
const asrKey = 'private-speech-value'
const speech = { model: 'whisper-1', base_url: 'https://speech.example.com/v1' }

function mockFetch(t, ...responses) {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    requests.push({ url, ...options })
    const response = responses.shift()
    if (response instanceof Error) throw response
    return response
  })
  t.after(() => {
    for (const request of requests) {
      assert.equal(request.headers.get('X-Expected-Account'), account)
      assert.equal(request.credentials, 'same-origin')
      assert.equal(request.mode, 'same-origin')
      assert.equal(request.cache, 'no-store')
      assert.equal(request.redirect, 'error')
      if (request.body) assert.equal(request.headers.get('Content-Type'), 'application/json')
    }
  })
  return requests
}

test('load defaults for this account and expose only known non-secret fields', async (t) => {
  const requests = mockFetch(t, Response.json({ ...defaultConfig, extra: key }))
  const { signal } = new AbortController()
  assert.deepEqual(await modelApi.get(account, signal), defaultConfig)
  assert.equal(deepseekBase, defaultConfig.base_url)
  assert.equal(deepseekModels[0], defaultConfig.model)
  assert.equal(requests[0].method, 'GET')
  assert.equal(requests[0].url, '/api/me/model')
  assert.equal(requests[0].body, undefined)
  assert.equal(requests[0].signal, signal)
})

test('only explicit discovery posts connection fields, using the loaded version and a personal key', async (t) => {
  const names = ['deepseek-flash', 'deepseek-v4-pro']
  const requests = mockFetch(t, Response.json({ models: [...names, names[0]] }), Response.json({ models: [custom.model] }))
  assert.deepEqual(await modelApi.models(account, saved, { ...draft, version: 19, api_key: key }, ''), names)
  assert.deepEqual(await modelApi.models(account, defaultConfig, custom, key), [custom.model])
  for (const request of requests) {
    assert.equal(request.url, '/api/me/model/models')
    assert.equal(request.method, 'POST')
  }
  assert.deepEqual(JSON.parse(requests[0].body), connection)
  assert.deepEqual(JSON.parse(requests[1].body), {
    version: 0, provider: custom.provider, base_url: custom.base_url, api_key: key,
  })
})

test('saving keeps an existing personal key on the same endpoint or replaces it explicitly', async (t) => {
  const next = { ...saved, version: 4, model: 'deepseek-v4-pro' }
  const replaced = { ...saved, ...custom, version: 5 }
  const requests = mockFetch(t, Response.json(next), Response.json(replaced))
  assert.deepEqual(await modelApi.save(account, saved, { ...next, version: 99, api_key: key }, '', false), next)
  assert.deepEqual(await modelApi.save(account, next, custom, key, false), replaced)
  for (const request of requests) {
    assert.equal(request.url, '/api/me/model')
    assert.equal(request.method, 'PUT')
  }
  assert.deepEqual(JSON.parse(requests[0].body), { ...draft, model: next.model })
  assert.deepEqual(JSON.parse(requests[1].body), { ...custom, version: next.version, api_key: key })
})

test('trim pasted keys before validation, requests and secret checks for both operations', async (t) => {
  const pasted = '\r\n\t ' + key + ' \u3000\n'
  const requests = mockFetch(t, Response.json({ models: [draft.model] }), Response.json(saved),
    Response.json({ models: ['echo-' + key] }), Response.json({ ...saved, system_model: 'echo-' + key }))
  await modelApi.models(account, defaultConfig, draft, pasted)
  await modelApi.save(account, defaultConfig, draft, pasted, false)
  const safeError = (err) => err instanceof ModelError && !err.message.includes(key)
  await assert.rejects(modelApi.models(account, saved, draft, pasted), safeError)
  await assert.rejects(modelApi.save(account, saved, draft, pasted, false), safeError)
  await assert.rejects(modelApi.save(account, saved, { ...draft, model: 'model-' + key }, pasted, false), safeError)
  await assert.rejects(modelApi.models(account, saved, { ...custom, base_url: custom.base_url + '/' + key }, pasted), safeError)
  for (const invalid of ['   ', 'with space', 'with\ttab', 'with\r\nnewline', ' ' + 'x'.repeat(513) + ' ']) {
    await assert.rejects(modelApi.models(account, saved, draft, invalid), /API Key/)
    await assert.rejects(modelApi.save(account, saved, draft, invalid, false), /API Key/)
  }
  assert.equal(requests.length, 4)
  for (const request of requests) assert.equal(JSON.parse(request.body).api_key, key)
})

test('system mode ignores hidden personal edits and clears the key only when requested', async (t) => {
  const disabled = { ...saved, enabled: false, version: 4 }
  const cleared = { ...disabled, api_key_set: false, version: 5 }
  const requests = mockFetch(t, Response.json(disabled), Response.json(cleared))
  const hidden = { ...custom, enabled: false }
  assert.deepEqual(await modelApi.save(account, saved, hidden, key, false), disabled)
  assert.deepEqual(await modelApi.save(account, disabled, hidden, key, true), cleared)
  assert.deepEqual(JSON.parse(requests[0].body), { ...draft, enabled: false })
  assert.deepEqual(JSON.parse(requests[1].body), { ...draft, version: 4, enabled: false, api_key: '' })
})

test('speech choices preserve personal text settings, use independent keys and can return to system ASR', async (t) => {
  const bailian = { model: bailianAsrModel }
  const first = { ...saved, version: 4, asr: bailian }
  const second = { ...first, version: 5, asr: speech }
  const third = { ...second, version: 6, asr: { ...speech, model: 'other' } }
  const reset = { ...saved, version: 7 }
  const requests = mockFetch(t, Response.json(first), Response.json(second), Response.json(third), Response.json(reset))
  assert.deepEqual(await modelApi.save(account, saved, first, '', false, undefined, asrKey), first)
  assert.deepEqual(await modelApi.save(account, first, second, '', false, undefined, ' ' + asrKey + ' '), second)
  assert.deepEqual(await modelApi.save(account, second, third, '', false), third)
  assert.deepEqual(await modelApi.save(account, third, reset, '', false, undefined, asrKey), reset)
  assert.deepEqual(requests.map(({ body }) => JSON.parse(body)), [
    { ...draft, asr: { ...bailian, api_key: asrKey } },
    { ...draft, version: 4, asr: { ...speech, api_key: asrKey } },
    { ...draft, version: 5, asr: third.asr },
    { ...draft, version: 6, asr: null },
  ])
})

test('custom speech model discovery never reuses a text key or a key from another provider', async (t) => {
  const current = { ...saved, asr: speech }
  const requests = mockFetch(t, Response.json({ models: [speech.model, speech.model] }), Response.json({ models: [speech.model] }))
  const changed = { ...speech, base_url: custom.base_url }
  const manual = { model: bailianAsrModel }
  for (const [before, next] of [[saved, speech], [current, changed], [current, manual], [{ ...saved, asr: manual }, speech]]) {
    await assert.rejects(modelApi.asrModels(account, before, next, ''), ModelError)
    await assert.rejects(modelApi.save(account, before, { ...draft, asr: next }, key, false), ModelError)
  }
  await assert.rejects(modelApi.asrModels(account, saved, manual, asrKey), ModelError)
  assert.deepEqual(await modelApi.asrModels(account, saved, speech, asrKey), [speech.model])
  assert.deepEqual(await modelApi.asrModels(account, current, speech, ''), [speech.model])
  const request = { version: saved.version, provider: 'custom', target: 'asr', base_url: speech.base_url }
  assert.deepEqual(requests.map(({ body }) => JSON.parse(body)), [{ ...request, api_key: asrKey }, request])
})

test('ASR form rejects malformed settings, credentials in model names and secret echoes', async (t) => {
  const bad = [null, { model: '' }, { ...speech, api_key: asrKey }, { ...speech, base_url: 'http://localhost' }]
  const requests = mockFetch(t, ...bad.map((asr) => Response.json({ ...saved, asr })),
    Response.json({ ...saved, model: asrKey }), Response.json({ ...saved, asr: { model: key } }),
    Response.json({ models: [asrKey] }))
  const safeError = (err) => err instanceof ModelError && !err.message.includes(key) && !err.message.includes(asrKey)
  for (const _ of bad) await assert.rejects(modelApi.get(account), safeError)
  const input = { ...draft, asr: speech }
  for (const changes of [
    { model: asrKey }, { asr: { model: key } }, { asr: { model: asrKey } },
    { asr: { ...speech, base_url: speech.base_url + '/' + key } }, { asr: { ...speech, base_url: '' } },
    { asr: { ...speech, base_url: speech.base_url + '/' + asrKey } }, { asr: { model: 'bad id' } },
  ]) {
    await assert.rejects(modelApi.save(account, saved, { ...input, ...changes }, key, false, undefined, asrKey), safeError)
  }
  assert.equal(requests.length, bad.length)
  await assert.rejects(modelApi.save(account, saved, input, key, false, undefined, asrKey), safeError)
  await assert.rejects(modelApi.save(account, saved, input, key, false, undefined, asrKey), safeError)
  await assert.rejects(modelApi.asrModels(account, saved, speech, asrKey), safeError)
})

test('never use system credentials, move a stored key to another service, or send malformed inputs', async (t) => {
  const requests = mockFetch(t)
  for (const [current, form, secret] of [
    [defaultConfig, draft, ''], [saved, custom, ''], [saved, { ...draft, provider: 'custom' }, ''],
    [{ ...saved, ...custom }, { ...custom, base_url: custom.base_url + '/other' }, ''],
    [saved, { ...draft, base_url: custom.base_url }, key], [saved, draft, 'with spaces'],
    [saved, draft, 'x'.repeat(513)], [saved, { ...custom, base_url: 'http://example.com' }, key],
    [saved, { ...custom, base_url: 'https://user:password@example.com' }, key],
    [saved, { ...custom, base_url: custom.base_url + '?key=' + key }, key],
    [saved, { ...custom, base_url: custom.base_url + '/' + key }, key],
  ]) {
    await assert.rejects(modelApi.save(account, current, form, secret, false), ModelError)
    await assert.rejects(modelApi.models(account, current, form, secret), ModelError)
  }
  for (const model of ['', 'bad name', key, 'x'.repeat(201)]) {
    await assert.rejects(modelApi.save(account, saved, { ...draft, model }, key, false), ModelError)
  }
  assert.equal(requests.length, 0)
})

test('handle conflicts, validation, upstream and network failures without reflecting input or server text', async (t) => {
  const statuses = [400, 401, 403, 409, 422, 429, 502, 503, 500]
  const requests = mockFetch(t, ...statuses.map((status) => Response.json({ detail: key }, { status })),
    Response.json({ detail: 'Account changed' }, { status: 409 }), new Error(key))
  for (const status of statuses) {
    await assert.rejects(modelApi.models(account, saved, draft, key), (err) => {
      assert.ok(err instanceof ModelError)
      assert.equal(err.kind, status === 401 ? 'session' : status === 409 ? 'conflict' : 'error')
      assert.ok(!err.message.includes(key))
      return true
    })
  }
  await assert.rejects(modelApi.save(account, saved, draft, key, false), { kind: 'session', message: /账号/ })
  await assert.rejects(modelApi.get(account), /无法连接/)
  assert.equal(requests.length, statuses.length + 2)
})

test('only trusted error codes on model discovery 502 responses select specific guidance', async (t) => {
  const generic = /无法获取模型/
  const cases = [
    ['auth', /鉴权失败/], ['quota', /额度/], ['endpoint', /\/models/], ['network', /无法连接模型服务/],
    ['timeout', /超时/], ['address', /公网 HTTPS/], ['invalid', /格式无效/], ['empty', /未返回可用模型/],
    ['unavailable', /暂时不可用/], ['constructor', generic], ['__proto__', generic], [key, generic], [null, generic],
  ]
  const response = (reason, status = 502) => Response.json({ detail: 'server detail ' + key }, {
    status, headers: reason ? { 'X-Model-Error': reason } : {},
  })
  mockFetch(t, ...cases.map(([reason]) => response(reason)), response('auth', 429), response('auth'), response('auth'))
  for (const [, expected] of cases) {
    await assert.rejects(modelApi.models(account, saved, draft, key), (err) => {
      assert.ok(err instanceof ModelError)
      assert.match(err.message, expected)
      assert.doesNotMatch(err.message, /server detail|private-test-value/)
      return true
    })
  }
  await assert.rejects(modelApi.models(account, saved, draft, key), /操作过于频繁/)
  await assert.rejects(modelApi.get(account), generic)
  await assert.rejects(modelApi.save(account, saved, draft, key, false), generic)
})

test('aborted requests and unexpected responses cannot populate settings or model choices', async (t) => {
  const badConfigs = [{ version: -1 }, { provider: 'unknown' }, { api_key: key }, { enabled: 1 }, { api_key_set: false }]
  const badLists = [null, { models: 'private' }, { models: [null] }, { models: ['x y'] }, { models: [key] }]
  const requests = mockFetch(t, ...badConfigs.map((fields) => Response.json({ ...saved, ...fields })),
    ...badLists.map((value) => Response.json(value)), Response.json({ ...saved, model: key }))
  const signal = AbortSignal.abort()
  await assert.rejects(modelApi.get(account, signal), { name: 'AbortError' })
  await assert.rejects(modelApi.save(account, saved, draft, key, false, signal), { name: 'AbortError' })
  await assert.rejects(modelApi.models(account, saved, draft, key, signal), { name: 'AbortError' })
  assert.equal(requests.length, 0)
  for (const _ of badConfigs) await assert.rejects(modelApi.get(account), /无法读取/)
  for (const _ of badLists) await assert.rejects(modelApi.models(account, saved, draft, key), /列表格式/)
  await assert.rejects(modelApi.save(account, saved, draft, key, false), /无法读取/)
})
