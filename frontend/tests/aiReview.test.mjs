import assert from 'node:assert/strict'
import test from 'node:test'
import { readReport, applyCorrections } from '../build/tests/aiReview.js'
import { requestAnalysis } from '../build/tests/noteAnalysisApi.js'

const header = '视频来源：<https://example.org/>\r\n'
const content = header + '## 📝 团队协作\r\n旧分支。\r\n第二条。\r\n重复说明。'
const transcript = '[00:05] 从 develop 开始。\n[00:06] 先更新代码。'
const correction = { kind: 'inaccurate', original: '旧分支。', replacement: '从 develop 开始。第二条。',
  evidence: '从 develop 开始。', reason: '起点不同' }
const addition = { kind: 'missing', original: '第二条。', replacement: '先更新代码。', reason: '补充步骤', evidence: '先更新代码。' }
const remove = { ...addition, original: '重复说明。', kind: 'duplicate', replacement: '' }
const data = { suggestions: [addition, remove, correction], partial: true, discarded: 1 }

test('corrections target the initial Markdown even with emoji, CRLF and newly introduced matches', () => {
  const report = readReport(data, content, transcript)
  assert.equal(report.partial, true)
  assert.equal(report.discarded, 1)
  const { content: fixed, selection } = applyCorrections(content, [...report.suggestions].reverse())
  assert.equal(fixed, header + '## 📝 团队协作\r\n从 develop 开始。第二条。\r\n先更新代码。\r\n')
  assert.equal(fixed.slice(selection.start, selection.end), correction.replacement)
  assert.equal(applyCorrections(content, [report.suggestions[1]]).content, content.replace('第二条。', '先更新代码。'))
  assert.throws(() => applyCorrections('改' + content, report.suggestions), /变化/)
})

test('a review distinguishes no findings from untrusted, conflicting or unanchored edits', () => {
  const empty = { suggestions: [], partial: false, discarded: 0 }
  assert.deepEqual(readReport(empty, content, transcript), empty)
  for (const bad of [null, {}, { ...data, suggestions: [] }, { ...data, discarded: -1 }, { ...data, partial: 1 }])
    assert.throws(() => readReport(bad, content, transcript))
  for (const invalid of [
    { original: header }, { kind: 'constructor' }, { original: '。' }, { original: '不存在' },
    { replacement: header }, { replacement: '' }, { evidence: '虚构引文' }, { reason: [] },
  ]) assert.throws(() => readReport({ ...data, suggestions: [{ ...correction, ...invalid }] }, content, transcript))
  assert.throws(() => readReport({ ...data, suggestions: [addition, { ...addition, original: '第二' }] }, content, transcript))
})

test('empty selections, empty drafts and overlong results cannot be applied', () => {
  const report = readReport({ ...data, suggestions: [remove] }, header + remove.original, transcript)
  assert.throws(() => applyCorrections(content, []), /选择/)
  assert.throws(() => applyCorrections(header + remove.original, report.suggestions), /为空/)
  const long = 'x'.repeat(999990) + correction.original
  const oversized = readReport({ ...data, suggestions: [correction] }, long, transcript)
  assert.throws(() => applyCorrections(long, oversized.suggestions), /100 万/)
})

test('analysis sends revision checks and scope without resubmitting source text, and honours cancellation', async t => {
  const account = 'demo@example.com'
  const note = { id: 'a/b', updated_at: 'rev', content }
  const fetch = t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(url, '/api/notes/a%2Fb/review')
    assert.deepEqual(JSON.parse(init.body), { expected_updated_at: 'rev', expected_source_version: 7 })
    assert.equal(init.headers['X-Expected-Account'], account)
    assert.equal(init.headers['X-Expected-Model-Version'], '2')
    assert.equal(init.cache, 'no-store')
    return Response.json(data)
  })
  const run = signal => requestAnalysis('review', account, note, { expected_source_version: 7 }, 2, signal)
  await assert.rejects(run(AbortSignal.abort()), { name: 'AbortError' })
  assert.deepEqual(await run(new AbortController().signal), data)
  assert.equal(fetch.mock.callCount(), 1)
})

test('analysis reports model and account changes, quota and unavailable service separately', async t => {
  const cases = [[409, 'Model changed', /模型/], [409, 'Account changed', /账号/],
    [409, 'Source changed', /更新/], [429, null, /额度/], [502, 'invalid response', /无法核实/]]
  for (const [status, detail, expected] of cases) {
    t.mock.method(globalThis, 'fetch', async () => Response.json({ detail }, { status }))
    await assert.rejects(requestAnalysis('mindmap', 'a', { id: '1', updated_at: 'rev' },
      { headings: ['开场'] }, 1, new AbortController().signal), expected)
    t.mock.restoreAll()
  }
})
