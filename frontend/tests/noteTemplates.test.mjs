import assert from 'node:assert/strict'
import test from 'node:test'
import { applyTemplate, builtInTemplates, templateOptions } from '../build/tests/noteTemplates.js'
import { formatTranscript, parseTranscript } from '../build/tests/transcript.js'

const custom = (content) => ({ id: 'custom', name: '自定义模板', content })

test('personal template options distinguish duplicates without changing their IDs or order', () => {
  const templates = [
    { id: 'a', name: '回顾', content: '第一版\n原文' },
    { id: 'b', name: '会议纪要', content: '待办' },
    { id: 'c', name: '回顾', content: '第一版\n原文' },
  ]
  assert.deepEqual(templateOptions(templates), [
    { id: 'a', label: '1. 回顾 · 第一版 原文' },
    { id: 'b', label: '会议纪要' },
    { id: 'c', label: '3. 回顾 · 第一版 原文' },
  ])
})

test('each built-in template can start a blank note or embed a transcript once', () => {
  assert.deepEqual(builtInTemplates.map(({ name }) => name), ['课程笔记', '会议纪要', '视频摘录'])
  assert.equal(new Set(builtInTemplates.map(({ id }) => id)).size, builtInTemplates.length)
  for (const template of builtInTemplates) {
    const parts = template.content.split('{{content}}')
    assert.equal(parts.length, 2)
    assert.ok(parts[0].startsWith('# ' + template.name))
    assert.equal(applyTemplate(template, ''), parts.join(''))
    assert.equal(applyTemplate(template, '导入的原文'), parts.join('导入的原文'))
  }
})

test('substitution preserves literal dollar patterns, nested markers and whitespace', () => {
  const content = "   $$ $& $` $' $1 $<name> {{content}}\n\n  第二段\n"
  const template = custom('开头\n{{content}}\n结尾')
  assert.equal(applyTemplate(template, content), '开头\n' + content + '\n结尾')
  assert.equal(applyTemplate(template, ''), '开头\n\n结尾')
  assert.equal(template.content, '开头\n{{content}}\n结尾')
})

test('a template without a marker keeps its structure and appends the whole document after a blank line', () => {
  const content = '  第一段\n\n' + '长'.repeat(1_000_000) + '\n'
  for (const end of ['', '\n', '\n\n']) {
    const template = custom('# 摘要' + end)
    assert.equal(applyTemplate(template, content), '# 摘要\n\n' + content)
    assert.equal(applyTemplate(template, ''), template.content)
  }
  assert.equal(applyTemplate(custom(''), content), content)
})

test('switching timestamps rebuilds the template from the original captions', () => {
  const transcript = parseTranscript('采访.srt', '00:00:07,000 --> 00:00:08,000\n采访原文')
  const template = custom('## 采访\n\n{{content}}')
  const render = (timestamps) => applyTemplate(template, formatTranscript(transcript, timestamps))
  assert.equal(render(true), '## 采访\n\n[00:00:07] 采访原文')
  assert.equal(render(false), '## 采访\n\n采访原文')
  assert.equal(render(true), '## 采访\n\n[00:00:07] 采访原文')
})
