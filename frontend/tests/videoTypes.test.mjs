import assert from 'node:assert/strict'
import test from 'node:test'
import { videoIcons, videoTypes } from '../build/tests/videoTypes.js'

test('the video picker and template library share stable, reusable generation presets', () => {
  assert.deepEqual(videoTypes.map(({ id, name }) => [id, name]), [
    ['course', '课程笔记'],
    ['detailed', '详细笔记'],
    ['brief', '精华速读'],
    ['tutorial', '实操指南'],
    ['technical', '技术文档'],
    ['interview', '面试笔记'],
    ['meeting', '会议纪要'],
    ['reading', '读书笔记'],
  ])
  for (const { id, name, description, prompt } of videoTypes) {
    assert.ok(videoIcons[id] && description.trim())
    assert.ok(Array.from(name + '（副本）').length <= 60)
    assert.ok(prompt.trim() && Array.from(prompt).length <= 20_000)
    assert.ok(!prompt.includes('{{content}}'))
  }
})

test('each prompt asks for a distinct output from the same transcript', () => {
  const prompts = Object.fromEntries(videoTypes.map(({ id, prompt }) => [id, prompt]))
  assert.equal(new Set(Object.values(prompts)).size, videoTypes.length)
  assert.match(prompts.course, /概念.*自测.*参考答案/s)
  assert.match(prompts.detailed, /讲述顺序.*不加视频时间戳.*数据.*Markdown 表格.*空行/s)
  assert.doesNotMatch(prompts.detailed, /保留每节开头对应的时间戳/)
  assert.match(prompts.brief, /不超过 200 字.*最多 3 个要点/s)
  assert.match(prompts.tutorial, /前置条件.*步骤编号.*检查清单/s)
})
