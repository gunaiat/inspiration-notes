import test from 'node:test'
import assert from 'node:assert/strict'
import { editBody, keepHeading, applyEdit, suggestEdit, editActions } from '../build/tests/aiEditApi.js'
import { noteSections } from '../build/tests/noteSections.js'

const account = 'alice@example.com'
const note = { id: 'n1', title: '私有标题', content: '未选中的段落', updated_at: 't1' }
const input = { operation: 'polish', text: '选段', section: false, instructions: ' 保留术语 ', note, sourceVersion: 9 }
const signal = new AbortController().signal
const noop = () => {}
const stream = (...events) => new Response(events.map(e => JSON.stringify(e)).join('\n'), {
  headers: { 'Content-Type': 'application/x-ndjson; charset=utf-8' },
})
const delta = text => ({ type: 'delta', text })
const done = { type: 'done', model: 'demo' }

test('chapter selection ignores fenced code, preserves Unicode offsets and ends before next sibling', () => {
  const content = ['总览', '===', '', '## 🖋 记录', '~~~txt', '## 忽略', '~~~', '### 下级', '说明', '',
    '## 第二节 ###', '\x60\x60\x60md', '忽略', '---', '\x60\x60\x60', '', '结语', '---', '内容'].join('\r\n')
  const sections = noteSections(content)
  assert.deepEqual(sections.map(x => [x.level, x.title]), [[1, '总览'], [2, '🖋 记录'], [3, '下级'], [2, '第二节'], [2, '结语']])
  assert.equal(sections[0].end, content.length)
  assert.equal(sections[1].start, content.indexOf('## 🖋'))
  assert.equal(sections[1].end, content.indexOf('## 第二节'))
  assert.equal(sections[2].end, sections[1].end)
  assert.equal(sections[4].start, content.indexOf('结语'))
})

test('chapter suggestions keep original headings, whitespace and adjacent sections intact', () => {
  const content = '# 课程\n\n## 摘要\n\n初稿\n\n## 总结\n\n收尾'
  const section = noteSections(content)[1]
  const range = editBody(content, section)
  const original = content.slice(range.start, range.end)
  for (const proposed of ['改写稿', '# 新标题\n改写稿', '## 摘要\n\n改写稿']) {
    const suggestion = keepHeading(original, proposed)
    const applied = applyEdit(content, range, suggestion, false)
    assert.equal(applied.content, content.replace('初稿', '改写稿'))
    assert.equal(applied.content.slice(applied.selection.start, applied.selection.end), suggestion)
  }
  assert.equal(keepHeading('旧标题\n---\n原文', '新标题\n---\n改写'), '旧标题\n---\n\n改写')
  assert.throws(() => keepHeading(original, '## 新标题'), /标题/)
})

test('plain note editing preserves provenance and only changes the requested selection', () => {
  const content = '视频来源：<https://example.org/>\n\n  这是原文，保留后半句。\n下一段  '
  assert.equal(editBody(content).start, content.indexOf('这是'))
  const start = content.indexOf('原文')
  const target = { start, end: start + 2 }
  assert.equal(applyEdit(content, target, '示例', false).content, content.replace('原文', '示例'))
  const inserted = applyEdit(content, target, '新 🖋', true)
  assert.equal(inserted.content, content.replace('。\n', '。\n\n新 🖋\n\n'))
  assert.equal(inserted.content.slice(inserted.selection.start, inserted.selection.end), '新 🖋')
  assert.throws(() => applyEdit('x'.repeat(1_000_000), target, '新内容', false), /超过/)
  assert.throws(() => applyEdit('测试', target, '新内容', false))
})

test('requests send only the selected draft, guard account and model, and pin captions only for rewrite', async t => {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    assert.equal(path, '/api/ai/edit')
    assert.equal(options.credentials, 'same-origin')
    assert.equal(options.cache, 'no-store')
    assert.equal(options.headers['X-Expected-Account'], account)
    assert.equal(options.headers['X-Expected-Model-Version'], '7')
    requests.push(JSON.parse(options.body))
    return stream(delta('新'), delta('建议'), done)
  })
  const previews = []
  assert.equal(await suggestEdit(account, input, 7, signal, text => previews.push(text)), '新建议')
  assert.deepEqual(previews, ['新', '新建议'])
  assert.deepEqual(requests[0], { operation: 'polish', text: '选段', instructions: '保留术语', section: false,
    note_id: 'n1', expected_updated_at: 't1' })
  const edit = { ...input, text: '## 摘要\n段落', section: true, operation: 'rewrite' }
  assert.equal(await suggestEdit(account, edit, 7, signal, noop), '## 摘要\n\n新建议')
  assert.equal(requests[1].expected_source_version, 9)
  assert.equal(requests[1].section, true)
  assert.equal(Object.keys(editActions).length, 11)
  for (const invalid of [{ text: '' }, { text: 'a'.repeat(12001) }, { operation: 'custom', instructions: ' ' },
    { operation: 'rewrite', sourceVersion: undefined }, { operation: 'rewrite', note: null }]) {
    await assert.rejects(suggestEdit(account, { ...input, ...invalid }, 7, signal, noop))
  }
  assert.equal(requests.length, 2)
})

test('an interrupted, stale, malformed or aborted stream cannot become an applicable edit', async t => {
  const replies = [
    stream(delta('半段')), stream(delta('半段'), { type: 'error', message: '生成失败' }),
    stream(delta(''), done), stream(delta('半段'), { type: 'done' }),
    Response.json({ detail: 'Source changed' }, { status: 409 }), Response.json({}, { status: 429 }),
    stream(delta('半段'), done),
  ]
  t.mock.method(globalThis, 'fetch', async () => replies.shift())
  for (const pattern of [/生成中断/, /生成失败/, /未收到有效/, /未收到有效/, /字幕/, /额度/]) {
    await assert.rejects(suggestEdit(account, input, 7, signal, noop), pattern)
  }
  const controller = new AbortController()
  await assert.rejects(suggestEdit(account, input, 7, controller.signal, () => controller.abort()), { name: 'AbortError' })
})
