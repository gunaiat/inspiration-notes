import test from 'node:test'
import assert from 'node:assert/strict'
import { annotationsApi, describeSelection, resolveSelection } from '../build/tests/annotationsApi.js'

test('capture uses rendered UTF-16 positions, trims selection whitespace and preserves intact emoji', () => {
  const text = '😊' + '前'.repeat(46) + ' 关键词 ' + '后'.repeat(46) + '😊'
  const anchor = describeSelection(text, 48, 53)
  assert.deepEqual(anchor, {
    position: 49, quote: '关键词', prefix: '前'.repeat(46) + ' ', suffix: ' ' + '后'.repeat(46), unique_quote: true,
  })
  assert.equal(resolveSelection(text, anchor, true), 49)
  assert.equal(resolveSelection('新开头 · ' + text, anchor, false), 55)
  assert.equal(resolveSelection(text.replace('关键词', '替换文字'), anchor, false), -1)
  assert.equal(describeSelection('  ', 0, 2), undefined)
  assert.equal(describeSelection('字'.repeat(4001), 0, 4001), undefined)
})

test('repeated phrases use surrounding text after edits and never trust stale offsets', () => {
  const text = '开头讲解，正文讲解，补充资料'
  const anchor = describeSelection(text, 7, 9)
  assert.equal(anchor.quote, '讲解')
  assert.equal(anchor.unique_quote, false)
  assert.equal(resolveSelection(text, anchor, true), 7)
  assert.equal(resolveSelection('先看这个案例。' + text, anchor, false), 14)
  assert.equal(resolveSelection(text.slice(0, 7) + '讲解，新内容', anchor, false), -1)
  assert.equal(resolveSelection(text.replace('正文讲解', '正文'), anchor, false), -1)
  assert.equal(resolveSelection(text + text, anchor, false), -1)
  const overlapping = describeSelection('哈'.repeat(4), 0, 3)
  assert.equal(overlapping.unique_quote, false)
})

const account = 'x@example.com'
const anchor = { ...describeSelection('我的批注', 0, 2), note_id: 'n1', note_updated_at: 't1' }
const style = { kind: 'highlight', color: 'yellow', comment: '提醒', favorite: true }
const item = { ...anchor, ...style, title: '标题', created_at: 't1', updated_at: 't2', id: 'a1', revision: 2 }

test('private annotation requests scope revisions and never put search terms in URLs', async t => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(options.headers.get('X-Expected-Account'), account)
    assert.equal(options.cache, 'no-store')
    assert.equal(options.credentials, 'same-origin')
    calls.push([url, options.method, options.body && JSON.parse(options.body)])
    if (url.endsWith('search')) return Response.json({ total: 1, items: [item] })
    if (options.method === 'GET') return Response.json([item])
    if (options.method === 'DELETE') return new Response(null, { status: 204 })
    return Response.json(item)
  })
  const filters = { query: '提醒', color: 'yellow', filter: 'favorite', offset: 0 }
  const signal = new AbortController().signal
  await annotationsApi.save(account, anchor, style)
  await annotationsApi.save(account, item, style)
  assert.deepEqual(await annotationsApi.read(account, 'n1', signal), [item])
  assert.deepEqual(await annotationsApi.search(account, filters, signal), { items: [item], total: 1 })
  await annotationsApi.remove(account, item)
  assert.deepEqual(calls, [
    ['/api/annotations', 'POST', { ...anchor, ...style }],
    ['/api/annotations/a1', 'PUT', { ...style, revision: 2 }],
    ['/api/annotations?note_id=n1', 'GET', undefined],
    ['/api/annotations/search', 'POST', filters],
    ['/api/annotations/a1?revision=2', 'DELETE', undefined],
  ])
})

test('a stale, aborted or wrong-note response is never rendered', async t => {
  const calls = t.mock.method(globalThis, 'fetch', async (_url, options) => options.method === 'GET'
    ? Response.json([item]) : Response.json({ detail: 'Note changed' }, { status: 409 }))
  await assert.rejects(annotationsApi.read(account, 'n2', AbortSignal.abort()), { name: 'AbortError' })
  assert.equal(calls.mock.callCount(), 0)
  await assert.rejects(annotationsApi.read(account, 'n2', new AbortController().signal), /无法读取/)
  await assert.rejects(annotationsApi.save(account, anchor, style), /笔记已修改/)
})
