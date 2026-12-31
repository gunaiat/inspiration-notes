import assert from 'node:assert/strict'
import test from 'node:test'
import { answerText, chooseLetter, practiceApi, submission } from '../build/tests/practiceApi.js'

const account = 'test@example.com'
const question = { id: 'q1', note_id: 'n1', title: '课程一', version: 2, kind: 'single',
  question: '选什么？', options: ['第一项', '第二项'] }
const paper = { id: 'p1', questions: [question] }
const signal = new AbortController().signal

test('multiple answers remain ordered, reversible and legible', () => {
  assert.equal(chooseLetter('BD', 'A'), 'ABD')
  assert.equal(chooseLetter('ABD', 'B'), 'AD')
  assert.equal(chooseLetter('B', 'B'), '')
  assert.equal(answerText(question, 'AB'), 'A. 第一项、B. 第二项')
  assert.equal(answerText(question, ''), '未作答')
  assert.equal(answerText({ ...question, options: [] }, 'A'), 'A')
})

test('retries only send submitted responses and the question revision, never the solution', () => {
  const retry = { id: null, questions: [{ ...question, answer: 'A', explanation: '解析' }, { ...question, id: 'q2' }] }
  assert.deepEqual(submission(retry, { q2: ' B ', q3: 'ignore' }), { paper_id: null, answers: [
    { id: 'q1', version: 2, answer: '' }, { id: 'q2', version: 2, answer: 'B' },
  ] })
})

test('creating a practice passes account and model revision, grading is an independent local request', async t => {
  const params = { count: 1, note_ids: ['n1'], difficulty: 'standard', kinds: ['single'] }
  const fetch = t.mock.method(globalThis, 'fetch', async (path, init) => {
    assert.equal(init.headers.get('X-Expected-Account'), account)
    assert.equal(init.cache, 'no-store')
    assert.equal(init.method, 'POST')
    if (path === '/api/practice') {
      assert.equal(init.headers.get('X-Expected-Model-Version'), '3')
      assert.deepEqual(JSON.parse(init.body), params)
      return Response.json(paper)
    }
    assert.equal(path, '/api/practice/submit')
    assert.equal(init.headers.has('X-Expected-Model-Version'), false)
    return Response.json([{ ...question, run_id: 'r1', answer: 'B', explanation: '第二项正确', response: 'A', correct: false, keywords: [] }])
  })
  const created = await practiceApi.create(account, params, 3, signal)
  const graded = await practiceApi.submit(account, created, { q1: 'A' }, signal)
  assert.equal(graded[0].correct, false)
  await assert.rejects(practiceApi.history(account, AbortSignal.abort()), { name: 'AbortError' })
  assert.equal(fetch.mock.callCount(), 2)
})

test('malformed questions and account conflicts are rejected', async t => {
  t.mock.method(globalThis, 'fetch', async path => path.endsWith('p1')
    ? Response.json({ ...paper, questions: [{ ...question, options: [] }] })
    : Response.json({ detail: 'Account changed' }, { status: 409 }))
  await assert.rejects(practiceApi.paper(account, 'p1', signal), /不完整/)
  await assert.rejects(practiceApi.mistakes(account, '', 0, signal), /账号状态/)
})
