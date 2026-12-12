import assert from 'node:assert/strict'
import test from 'node:test'
import { extractVideoLink, supportedLink, playbackLinks } from '../build/tests/videoLink.js'

test('pasted Bilibili share text, short links and identifiers work without entering a transcript', () => {
  const link = 'https://www.bilibili.com/video/BV1xx411c7mD'
  assert.equal(extractVideoLink('BV1xx411c7mD'), link)
  assert.equal(extractVideoLink('【课程学习】 ' + link + '?p=3 复制此链接'), link + '?p=3')
  assert.equal(extractVideoLink('【课程】https://b23.tv/abc123。'), 'https://b23.tv/abc123')
  for (const input of [link, link + '/?p=2', 'https://b23.tv/abc123', 'http://m.bilibili.com/video/av170001']) {
    assert.ok(supportedLink(input))
  }
  for (const input of [link + 'oops', 'https://b23.tv.evil.example/abc', link + ' ' + link, 'javascript:alert(1)']) {
    assert.ok(!supportedLink(extractVideoLink(input)))
  }
})

test('playback links retain the selected part and do not link arbitrary user input', () => {
  const url = 'https://www.bilibili.com/video/BV1xx411c7mD/?p=2'
  const text = '视频来源：<' + url + '>\n\n## [00:02:03] 开场'
  assert.ok(playbackLinks(text).includes('[00:02:03](' + url + '&t=123)'))
  assert.equal(playbackLinks('[00:02:03] 普通笔记'), '[00:02:03] 普通笔记')
  const invalid = text.replace('www.bilibili.com', 'other.example')
  assert.equal(playbackLinks(invalid), invalid)
})
