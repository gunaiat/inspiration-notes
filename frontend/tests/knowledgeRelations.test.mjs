import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { linkCandidates, relationsApi } from '../build/tests/knowledgeRelations.js'
import { cueAtPassage, markPassage, passagePreview } from '../build/tests/knowledgePassages.js'
import { playbackLinks } from '../build/tests/videoLink.js'

const account = 'reader@example.org'
const signal = new AbortController().signal
const source = { id: 1, note_id: 'a', title: '版本管理', kind: 'note', seconds: null, text: 'git revert 保留原始提交。' }
const target = { id: 2, note_id: 'b/c', title: '回退分支', kind: 'transcript', seconds: 40, text: '使用 git revert' }
const related = { id: target.note_id, title: target.title, topics: ['git revert'], reason: '共同主题', source, target }
const link = { id: 'd', title: '其他', topics: [], reason: '手动关联', source: null, target: null }

test('passage previews keep table boundaries and literal captions without visible Markdown syntax', () => {
  const text = '## 撤销\n\n| 命令 | 说明 |\n| --- | --- |\n| `git revert` | **保留历史** |'
  assert.equal(passagePreview({ ...source, text }), '撤销\n命令 · 说明\ngit revert · 保留历史')
  assert.equal(passagePreview({ ...target, text }), text)
})

function mock(t, ...responses) {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(options.headers.get('X-Expected-Account'), account)
    assert.equal(options.cache, 'no-store')
    assert.equal(options.credentials, 'same-origin')
    assert.equal(options.body, undefined)
    calls.push([options.method, url])
    return responses.shift()
  })
  return calls
}

test('relations keep their evidence and send only note identifiers on link, unlink and ignore', async t => {
  const data = { links: [link], suggestions: [related] }
  const calls = mock(t, Response.json(data), ...Array.from({ length: 3 }, () => new Response(null, { status: 204 })))
  assert.deepEqual(await relationsApi.read(account, 'a', signal), data)
  for (const action of ['link', 'unlink', 'ignore']) await relationsApi.change(account, 'a', related.id, action, signal)
  await assert.rejects(relationsApi.change(account, 'a', 'a', 'link', signal), /另一篇/)
  assert.deepEqual(calls, [
    ['GET', '/api/knowledge/relations/a'],
    ['PUT', '/api/knowledge/relations/a/b%2Fc'],
    ['DELETE', '/api/knowledge/relations/a/b%2Fc'],
    ['PUT', '/api/knowledge/relations/a/b%2Fc/ignore'],
  ])
})

test('wrong-note evidence, self-links, duplicate suggestions and a changed account are rejected', async t => {
  const invalid = [{ ...related, source: target }, { ...related, target: source }, { ...link, id: 'a' }, link]
  mock(t, ...invalid.map(item => Response.json({ links: [link], suggestions: [item] })),
    Response.json({ detail: 'Account changed' }, { status: 409 }))
  for (const _ of invalid) await assert.rejects(relationsApi.read(account, 'a', signal), /不完整/)
  await assert.rejects(relationsApi.change(account, 'a', 'd', 'unlink', signal), /账号/)
})

test('manual association excludes the current note and existing links, while ignored notes remain selectable', () => {
  const ignored = { id: 'e', title: 'Git 团队工作流' }
  const catalog = [{ id: 'a', title: 'Git' }, link, related, ignored]
  assert.deepEqual(linkCandidates(catalog, 'a', [link], ''), [related, ignored])
  assert.deepEqual(linkCandidates(catalog, 'a', [link], ' GIT '), [ignored])
})

test('cue location resolves shared timestamps, long captions, and stale corrections by text', () => {
  const cues = [{ seconds: 5, text: target.text }, { seconds: 40, text: '其他' },
    { seconds: 40, text: '第一步，使用\ngit revert 回退。' }]
  const found = cueAtPassage(cues, target)
  assert.equal(found.index, 2)
  assert.equal(cues[2].text.slice(found.start, found.end), '使用\ngit revert')
  assert.equal(cueAtPassage(cues, { ...target, seconds: null }).index, 0)
  assert.equal(cueAtPassage(cues, { ...target, text: '已更正' }), undefined)
  const literal = '.* (x + y)? [a]'
  assert.equal(cueAtPassage([{ seconds: 40, text: '前言'.repeat(900) + literal }], { ...target, text: literal }).start, 1800)
})

test('reader highlights exact Markdown after source-line removal and timestamp expansion without changing links or tables', () => {
  const url = 'https://www.bilibili.com/video/BV1xx411c7mD/'
  const excerpt = '**回退**\n\n| 命令 | 说明 |\n| --- | --- |\n| `git revert` | 保留历史 |'
  const content = '视频来源：<' + url + '>\n\n[00:40] 摘要\n\n' + excerpt + '\n\n结尾'
  const render = text => renderToStaticMarkup(createElement(Markdown, {
    remarkPlugins: [remarkGfm], rehypePlugins: markPassage(content, { ...source, text }, url),
  }, playbackLinks(content, url)))
  const marked = render(excerpt)
  assert.match(marked, /<strong><mark class="passage-hit">回退<\/mark><\/strong>/)
  assert.match(marked, /<code><mark class="passage-hit">git revert<\/mark><\/code>/)
  assert.match(marked, /<td><mark class="passage-hit">保留历史<\/mark><\/td>/)
  const stale = render('已被移除的段落')
  assert.doesNotMatch(stale, /passage-hit/)
  assert.equal(marked.replaceAll('<mark class="passage-hit">', '').replaceAll('</mark>', ''), stale)
})

test('a passage in the middle of a long fenced code block excludes the delimiter offset', () => {
  const content = '~~~ts\n' + 'x'.repeat(550) + '片段' + 'y'.repeat(200) + '\n~~~'
  const markup = renderToStaticMarkup(createElement(Markdown, {
    rehypePlugins: markPassage(content, { ...source, text: '片段' }),
  }, content))
  assert.match(markup, /<mark class="passage-hit">片段<\/mark>/)
})
