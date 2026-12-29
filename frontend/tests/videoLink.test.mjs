import assert from 'node:assert/strict'
import test from 'node:test'
import { extractVideoLink, supportedLink, playbackLinks, platformName, isLocalMedia, videoUrl } from '../build/tests/videoLink.js'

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

test('recognize public share links and preserve YouTube video IDs', () => {
  for (const [platform, url] of [
    ['YouTube', 'https://www.youtube.com/watch?list=demo&v=abcdefgh_12&t=43'],
    ['YouTube', 'https://m.youtube.com/shorts/abcdefg-h12'],
    ['YouTube', 'https://youtu.be/abcdefgh_12?si=abc'],
    ['抖音', 'https://v.douyin.com/abc-_def/'],
    ['抖音', 'https://www.douyin.com/video/12345678?share=1'],
    ['抖音', 'https://www.douyin.com/?modal_id=12345678'],
    ['小红书', 'https://xhslink.com/a/abc_123'],
    ['小红书', 'https://www.xiaohongshu.com/discovery/item/abcdef123456789012345678?share=1'],
    ['西瓜视频', 'https://m.ixigua.com/video/1234567890123456789/'],
  ]) {
    assert.equal(extractVideoLink('复制链接 ' + url + '。打开查看'), url)
    assert.equal(platformName(url), platform)
    assert.ok(supportedLink(url))
  }
  for (const unsafe of [
    'https://youtu.be/short', 'https://youtube.com/watch?v=abcdefgh_12&v=abcdefgh_34',
    'https://youtube.com:443/watch?v=abcdefgh_12', 'https://v.douyin.com.evil.example/abc',
    'https://evil.example@www.ixigua.com/1234/', 'https://xhslink.com/b/abc',
    'https://www.douyin.com/video/../../../video/1234', 'https://www.bilibili.com/video/av12?p=1&p=2',
  ]) {
    assert.equal(platformName(unsafe), '')
    assert.equal(videoUrl(unsafe), undefined)
  }
})

test('only canonical public sources link out and only seek on supported platforms', () => {
  const youtube = 'https://www.youtube.com/watch?v=abcdefgh_12'
  const markdown = '视频来源：<' + youtube + '>\n\n## [00:02:03] 开场'
  assert.equal(videoUrl(youtube, 123.5), youtube + '&t=123s')
  assert.equal(videoUrl(youtube, -1), undefined)
  assert.equal(videoUrl(youtube + '&si=secret'), undefined)
  assert.equal(videoUrl('https://youtu.be/abcdefgh_12'), undefined)
  assert.equal(playbackLinks(markdown, youtube), '\n## [00:02:03](' + youtube + '&t=123s) 开场')
  for (const url of [
    'https://www.douyin.com/video/12345',
    'https://www.xiaohongshu.com/explore/abcdef123456789012345678',
    'https://www.ixigua.com/1234/',
  ]) {
    assert.equal(videoUrl(url), url)
    assert.equal(videoUrl(url, 12), undefined)
    assert.equal(playbackLinks(markdown.replace(youtube, url), url), '\n## [00:02:03] 开场')
  }
  const local = 'local-media://' + 'a'.repeat(64)
  assert.ok(isLocalMedia(local))
  assert.equal(isLocalMedia(local + '/x'), false)
  assert.equal(platformName(local), '本地文件')
  assert.equal(supportedLink(local), false)
  assert.equal(videoUrl(local), undefined)
  assert.equal(playbackLinks('[01:23] 原文', local), '[01:23] 原文')
})
