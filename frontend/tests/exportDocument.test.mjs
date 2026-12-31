import test from 'node:test'
import assert from 'node:assert/strict'
import { strFromU8, strToU8, unzipSync } from 'fflate'
import { bundle, filename, htmlDocument, htmlPage, markdown, prepareDocument, safeLink } from '../build/tests/exportDocument.js'
import { wordDocument } from '../build/tests/exportWord.js'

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
