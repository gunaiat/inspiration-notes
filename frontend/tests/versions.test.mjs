import assert from 'node:assert/strict'
import test from 'node:test'
import { inspectNote } from '../build/tests/noteDiagnostics.js'
import { noteSections, findSelection } from '../build/tests/noteSections.js'
import { compareLines, changedText, mergeChapter } from '../build/tests/versionDiff.js'
import { versionsApi } from '../build/tests/notesApi.js'
import { groupVersions } from '../build/tests/library.js'

test('quality scan isolates code from prose and finds table alignment, repeated prose, cutoffs and playback markers', () => {
  const prose = '对比前请先校对这部分指标和代码示例，避免误解原意。'
  const md = ['## 标题', '~~~~md', '#### 标题 [12:43:00]', '| 一 | 二 |', '~~~~', '',
    '#### 章节 [00:00:10]', '', '| 表头 | 另一列 |', '|:---|---:|', '| A\\|B | 文本 |', '| C | D | E |',
    '', prose, '', prose, '', '~~~ts', 'const a = 1'].join('\r\n')
  const result = inspectNote(md)
  assert.equal(result.headings, 2)
  assert.equal(result.tables, 1)
  assert.deepEqual(result.checks.map(c => [c.kind, c.line]), [
    ['标题层级', 7], ['时间戳', 7], ['表格格式', 12], ['重复内容', 16], ['可能截断', 18],
  ])
  for (const check of result.checks) assert.equal(md.slice(check.start, check.end), check.excerpt)
  assert.equal(inspectNote(md, true).total, result.total - 1)
  assert.equal(inspectNote('## 标题\n\n| 表头 | 二 |\n| -- |').checks[0].kind, '表格格式')
  assert.equal(inspectNote('## 标题\n\n正文字段为：').checks[0].kind, '可能截断')
  assert.equal(inspectNote('## 存在时间信息\n\n会议在 10:15:30 举行。\n').total, 0)
})

test('diff alignment preserves exact lines, blank lines, large shared blocks and Unicode spans', () => {
  const shared = Array.from({length: 1600}, (_, i) => '行' + i).join('\n')
  for (const [a, b] of [['', '新增'], ['移除', ''], ['重复\nA\n\n重复', '重复\nB\n\n重复\n附录'],
    ['前言\n' + shared + '\n最后', '新前言\n' + shared + '\n附录\n结束']]) {
    const { rows, counts } = compareLines(a, b)
    const original = side => rows.filter(row => row[side]).map(row => row[side].text).join('\n')
    assert.equal(original('left'), a)
    assert.equal(original('right'), b)
    assert.equal(rows.length, Object.values(counts).reduce((x,y) => x + y, 0))
    if (a.includes(shared)) assert.equal(counts.same, 1600)
  }
  assert.deepEqual(changedText('图😀标题', '图😁标题'), ['图','😀','标题'])
  assert.deepEqual(compareLines('甲\n乙\n丙','甲\n修订\n丙').counts, {same:2,added:0,removed:0,changed:1})
})

test('chapter merging preserves surrounding sections and video provenance without saving', () => {
  const current = '视频来源：<url>\n\n## 主题\n\n旧文\n\n### 细节\n\n细节正文\n\n## 结语\n\n保留'
  const other = '视频来源：<second>\n\n## 替换\n\n新文\n\n### 小节\n\n补充\n\n## 省略\n\n结束'
  const [section] = noteSections(other)
  const [target] = noteSections(current)
  const result = mergeChapter(current, other, section, target)
  assert.equal(result.content, '视频来源：<url>\n\n## 替换\n\n新文\n\n### 小节\n\n补充\n\n## 结语\n\n保留')
  assert.equal(result.content.slice(result.start,result.end), other.slice(section.start,section.end).trimEnd())
  assert.equal(mergeChapter(current,other,section).content, current+'\n\n'+other.slice(section.start,section.end).trimEnd())
  assert.throws(() => mergeChapter('a'.repeat(999999), other, section), /100 万/)
})

test('a primary note leads its own version group without changing the independent bulk list', () => {
  const url = 'https://www.bilibili.com/video/BV1xx411c7mD/'
  const rows = ['n1', 'n2', 'n3'].map((id,i) => ({ id, note:{id}, meta:{primary:i === 2, url: i===1 ? url + '?p=2' : url} }))
  assert.deepEqual(groupVersions(rows,true).map(group=>group.map(r=>r.id)), [['n3','n1'],['n2']])
  assert.deepEqual(groupVersions(rows,false).flat(), rows)
})

test('reader edits only target unique exact matches outside the source link', () => {
  const text = '视频来源：<url>\r\n\r\n## 标题\r\n\r\n正文 **示例** 正文'
  assert.equal(findSelection(text, 'url'), undefined)
  assert.equal(findSelection(text, '正文'), undefined)
  assert.equal(findSelection(text, '正文 示例'), undefined)
  const range = findSelection(text, '示例')
  assert.equal(text.replaceAll('\r\n', '\n').slice(range.start, range.end), '示例')
})

test('version reads are scoped and mutations send concurrency guards only', async t => {
  const calls = []
  const account = 'reader@example.com'
  const current = { id: 'id/1', updated_at:'2026-01-01', primary:false, content:'private' }
  const signal = new AbortController().signal
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(options.headers.get('X-Expected-Account'), account)
    assert.equal(options.credentials, 'same-origin')
    assert.ok(!options.body?.includes('private'))
    calls.push({url, ...options})
    if (calls.length === 5) return Response.json({detail:'Note or primary version changed'}, {status:409})
    return options.method === 'PUT' ? new Response(null,{status:204}) : Response.json({})
  })
  await versionsApi.list(account, current.id,signal)
  await versionsApi.snapshot(account,current.id,'snap/1',signal)
  await versionsApi.restore(account,current,'snap/1')
  await versionsApi.setPrimary(account,current,'before')
  assert.equal(calls[0].cache, 'no-store')
  assert.equal(calls[1].url, '/api/notes/id%2F1/versions/snap%2F1')
  assert.equal(calls[2].url, calls[1].url+'/restore')
  assert.deepEqual(JSON.parse(calls[2].body), {expected_updated_at:current.updated_at})
  assert.deepEqual(JSON.parse(calls[3].body), {primary:true,expected_updated_at:current.updated_at,expected_primary_id:'before'})
  await assert.rejects(versionsApi.setPrimary(account,current,'other'),/主版本/)
})
