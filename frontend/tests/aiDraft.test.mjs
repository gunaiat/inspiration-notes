import assert from 'node:assert/strict'
import test from 'node:test'
import { aiDraft, fileTitle } from '../build/tests/aiDraft.js'

test('AI title and body use the first Markdown heading, keeping timed chapters', () => {
  const body = '## 要点\n\n[00:01:05] 第二个问题\n\n# 补充材料'
  const note = aiDraft('  # 提出好问题\r\n\r\n' + body, '课程.01.srt')
  assert.deepEqual(note, { title: '提出好问题', content: body })
})

test('the source and optional transcript are attached locally without rewriting the transcript', () => {
  const source = 'https://www.bilibili.com/video/av123?p=2'
  const original = '[00:00:10] 保留 $& 和 {{content}}\n\n  第二段\n'
  const note = aiDraft('# 视频摘录\n\n## 摘要\n内容', '字幕.vtt', source, original)
  assert.equal(note.title, '视频摘录')
  assert.equal(note.content, '视频来源：<' + source + '>\n\n## 摘要\n内容\n\n---\n\n## 原文\n\n' + original)
})

test('nonstandard AI output stays intact and uses an editor-safe file title', () => {
  for (const text of ['只有正文', '# 只有标题', '## 二级标题\n正文', '# ' + '字'.repeat(201) + '\n正文']) {
    assert.deepEqual(aiDraft(text, '文稿.02.txt'), { title: '文稿.02', content: text })
  }
  assert.equal(fileTitle('.srt'), '未命名笔记')
  assert.equal(fileTitle('字'.repeat(199) + '🎬.srt'), '字'.repeat(199))
})

test('Markdown indentation and hard line breaks survive conversion into an editable draft', () => {
  const code = '    # example\n    print(42)  \n'
  assert.deepEqual(aiDraft(code, '练习.txt'), { title: '练习', content: code })
  assert.deepEqual(aiDraft('\n# 示例\r\n\r\n' + code, '练习.txt'), { title: '示例', content: code })
})
