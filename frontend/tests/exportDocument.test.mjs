import test from 'node:test'
import assert from 'node:assert/strict'
import { strFromU8, strToU8, unzipSync } from 'fflate'
import { bundle, filename, htmlDocument, htmlPage, markdown, prepareDocument, safeLink } from '../build/tests/exportDocument.js'
import { wordDocument } from '../build/tests/exportWord.js'
import { buildExport, customExportLimit, exportRoute } from '../build/tests/exportJob.js'

const options = { cover: false, toc: false, source: true, transcript: false, annotations: false }
const all = { ...options, cover: true, toc: true, transcript: true, annotations: true }
const note = {
  title: 'Git & 发布',
  content: '视频来源：<https://example.com/abc?x=1&y=4>\r\n\r\n' +
    '## **流程**\n\n| 环境 | 分支 |\n|---|---|\n| 开发 | develop |\n\n' +
    '### 提交\n\n```sh\ngit status\ngit add .\n```\n\n## 流程\n\n- [x] 完成\n',
  transcript: '00:00 第一行\n00:01 第二行',
  annotations: [{ quote: '重点摘录', comment: '我的评论' }],
}

test('default Markdown preserves original bytes including line endings and omits private attachments', () => {
  assert.equal(strFromU8(markdown(note, options)), note.content)
  const offline = { ...options, source: false }
  assert.equal(strFromU8(markdown(note, offline)), note.content.slice(note.content.indexOf('##')))
  for (const output of [
    htmlDocument([htmlPage(prepareDocument(note, offline))]),
    strFromU8(unzipSync(wordDocument(prepareDocument(note, offline)))['word/document.xml']),
  ]) assert.doesNotMatch(output, /example\.com|第一行|重点摘录|我的评论/)
})

test('custom Markdown cover, heading-only outline, captions and excerpts are independently selectable', () => {
  const output = strFromU8(markdown(note, all))
  assert.match(output, /^# Git & 发布\n\n## 目录\n\n- 流程\n  - 提交\n- 流程/)
  assert.match(output, /## 个人批注\n\n> 重点摘录\n\n我的评论/)
  assert.match(output, /## 原文字幕\n\n00:00 第一行  \n00:01 第二行/)
  const withTranscript = strFromU8(markdown(note, { ...options, transcript: true }))
  assert.doesNotMatch(withTranscript, /重点摘录|我的评论|目录/)
})

test('offline HTML uses unique chapter anchors and includes tables, code and page numbers', () => {
  const doc = prepareDocument(note, all)
  const output = htmlDocument([htmlPage(doc, 0), htmlPage(doc, 1)])
  assert.equal((output.match(/id="note0-chapter1"/g) ?? []).length, 1)
  assert.match(output, /href="#note1-chapter3">流程<\/a>/)
  assert.match(output, /<table>.*<td>开发<\/td>/)
  assert.match(output, /<pre><code>git status\ngit add \.<\/code><\/pre>/)
  assert.match(output, /class="cover"/)
  assert.match(output, /counter\(pages\)/)
  assert.match(output, /我的评论/)
  assert.match(output, /第一行<br>00:01 第二行/)
})

test('raw HTML, untrusted protocols and embedded images cannot load scripts or resources', () => {
  const doc = prepareDocument({
    title: '</title><script>alert(1)</script>',
    content: '<img src=x onerror="alert()">\n\n![图](https://tracking.test) [unsafe](javascript:alert) [OK][ref]\n\n[ref]: https://example.org',
    transcript: '<svg onload="malicious()">',
    annotations: [{ quote: '</p><style>body{}</style>', comment: '<iframe>' }],
  }, all)
  const html = htmlDocument([htmlPage(doc)])
  assert.doesNotMatch(html, /<script|<img|<svg|<iframe|javascript:|tracking\.test/)
  assert.match(html, /default-src 'none'/)
  assert.match(html, /&lt;svg/)
  assert.match(html, /href="https:\/\/example.org"/)
  for (const url of ['data:text/html', 'file:///secret', 'https://user:pwd@host', 'https://host/">']) assert.equal(safeLink(url), '')
  const word = unzipSync(wordDocument(doc))
  assert.doesNotMatch(strFromU8(word['word/_rels/document.xml.rels']), /javascript:|tracking\.test/)
  assert.doesNotMatch(strFromU8(word['word/document.xml']), /<script|<svg|<iframe/)
})

test('Word is editable OOXML with internal bookmarks, native tables, styles, links and footer', () => {
  const archive = unzipSync(wordDocument(prepareDocument(note, all)))
  const main = strFromU8(archive['word/document.xml'])
  assert.match(main, /w:bookmarkStart w:id="1" w:name="chapter1"/)
  assert.match(main, /w:hyperlink w:anchor="chapter1"/)
  assert.match(main, /<w:tbl>.*开发.*<\/w:tbl>/)
  assert.match(main, /git status.*w:br.*git add/)
  assert.match(main, /Git &amp; 发布/)
  assert.match(main, /我的评论/)
  assert.match(main, /第一行/)
  assert.match(strFromU8(archive['word/_rels/document.xml.rels']), /x=1&amp;y=4/)
  assert.match(strFromU8(archive['word/styles.xml']), /Heading2/)
  assert.match(strFromU8(archive['word/footer1.xml']), /NUMPAGES/)
})

test('filenames avoid reserved names, unsafe paths and collisions in ZIP archives', () => {
  assert.equal(filename('CON'), '_CON')
  assert.equal(filename(' .. '), '未命名笔记')
  assert.doesNotMatch(filename('../abc:|*?\\.DOCX'), /[\\/:*?|]/)
  assert.equal(filename('😃'.repeat(62)), '😃'.repeat(60))
  const file = { name: filename('文档/测试') + '.md', data: strToU8('内容') }
  const archive = unzipSync(bundle([file, file]))
  assert.deepEqual(Object.keys(archive), ['001 - 文档_测试.md', '002 - 文档_测试.md'])
  assert.equal(strFromU8(archive['002 - 文档_测试.md']), '内容')
})

test('original Markdown keeps server ZIP eligibility, custom exports are capped before any fetch', async t => {
  assert.equal(exportRoute(500, 'md', options, true, true), 'server')
  assert.equal(exportRoute(500, 'md', { ...options, source: false }, false, true), 'server')
  assert.equal(exportRoute(1, 'md', options, true, false), 'worker')
  for (const key of Object.keys(options)) {
    assert.equal(exportRoute(51, 'md', { ...options, [key]: !options[key] }, true, true), 'limit')
  }
  for (const format of ['md', 'docx', 'html', 'pdf']) {
    assert.equal(exportRoute(50, format, all, true, true), 'worker')
    assert.equal(exportRoute(51, format, all, true, true), 'limit')
  }
  const fetch = t.mock.method(globalThis, 'fetch', () => assert.fail('over-limit request'))
  const notes = Array.from({ length: customExportLimit + 1 }, () => ({ ...note, id: '1' }))
  await assert.rejects(buildExport({ notes, options: all, format: 'md', batch: true }, () => {}), /50/)
  assert.equal(fetch.mock.callCount(), 0)
})

test('worker batches requests, preserves order when requests finish out of order and reports compression', async t => {
  const account = 'batch@example.com'
  let active = 0, peak = 0
  const notes = Array.from({ length: 9 }, (_, i) => ({ title: '笔记', content: '正文', id: String(i) }))
  const fetch = t.mock.method(globalThis, 'fetch', async (url, init) => {
    const index = Number(url.split('/')[3])
    assert.equal(init.headers.get('X-Expected-Account'), account)
    active++
    peak = Math.max(peak, active)
    await new Promise(resolve => setTimeout(resolve, 4 - index % 4))
    active--
    return Response.json({ transcript: '字幕' + index })
  })
  const steps = []
  const file = await buildExport({ account, notes, options: { ...options, transcript: true }, format: 'html', batch: true },
    progress => steps.push(progress))
  assert.equal(peak, 4)
  assert.equal(fetch.mock.callCount(), notes.length)
  assert.equal(file.type, 'application/zip')
  const files = unzipSync(new Uint8Array(await file.arrayBuffer()))
  assert.equal(Object.keys(files).length, 9)
  for (let i = 0; i < notes.length; i++) assert.ok(strFromU8(files['00' + (i + 1) + ' - 笔记.html']).includes('字幕' + i))
  assert.ok(steps.some(step => step.includes('9 / 9')))
  assert.match(steps.at(-1), /压缩/)
})

test('a failed source fetch stops other requests and never generates a partial archive', async t => {
  const notes = Array.from({ length: 5 }, (_, i) => ({ title: '文档', content: '正文', id: String(i) }))
  let stopped = 0
  const fetch = t.mock.method(globalThis, 'fetch', async (url, { signal }) => {
    if (url.includes('/0/')) return new Response(null, { status: 404 })
    return new Promise((_, reject) => signal.addEventListener('abort', () => { stopped++; reject(signal.reason) }))
  })
  await assert.rejects(buildExport({ account: 'a', notes, options: all, format: 'docx', batch: true },
    progress => assert.doesNotMatch(progress, /压缩/)), /不存在/)
  assert.equal(fetch.mock.callCount(), 4)
  assert.equal(stopped, 3)
})

test('worker produces a merged printable HTML preview for PDF and a plain Word file for single notes', async () => {
  const job = { account: 'a', notes: [note, note], options: all, format: 'pdf', batch: true }
  const preview = await buildExport(job, () => {})
  assert.match(preview.type, /text\/html/)
  assert.equal(((await preview.text()).match(/<article>/g) ?? []).length, 2)
  const doc = await buildExport({ ...job, notes: [note], format: 'docx', batch: false }, () => {})
  assert.match(doc.type, /wordprocessingml/)
  assert.ok(unzipSync(new Uint8Array(await doc.arrayBuffer()))['word/document.xml'])
})
