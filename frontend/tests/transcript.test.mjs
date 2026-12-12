import assert from 'node:assert/strict'
import test from 'node:test'
import { formatTranscript, parseTranscript, readTranscriptFile, videoSource } from '../build/tests/transcript.js'

test('local reading accepts UTF-8 and rejects undecodable or oversized files before import', async () => {
  const transcript = await readTranscriptFile(new File(['一段文字'], '文稿.txt'))
  assert.equal(formatTranscript(transcript, false), '一段文字')
  await assert.rejects(readTranscriptFile(new File([new Uint8Array([0xff, 0xfe])], 'bad.txt')), /UTF-8/)
  await assert.rejects(readTranscriptFile({ size: 4 * 1024 * 1024 + 1 }), /4 MB/)
})

test('video sources preserve the selected part but omit tracking and fragments', () => {
  const url = 'http://m.bilibili.com/video/BV1xx411c7mD/?share_source=copy&p=2#comments'
  assert.equal(videoSource(url), 'https://www.bilibili.com/video/BV1xx411c7mD?p=2')
  assert.equal(videoSource('https://bilibili.com/video/av123?p=1%26token%3Dx'), 'https://www.bilibili.com/video/av123')
})

test('SRT accepts BOM, Windows newlines, multiline captions and optional indices', () => {
  const transcript = parseTranscript('课程.01.SRT', [
    '\uFEFF1', '00:00:03,100 --> 00:00:03,950', '第一行', '<i>Second line</i>', '  ',
    '01:02:05,200 --> 01:03:06,000', '1 < 2 &amp; 3 > 2', '',
  ].join('\r\n'))
  assert.equal(transcript.format, 'srt')
  assert.equal(formatTranscript(transcript, true), '[00:00:03] 第一行\nSecond line\n\n[01:02:05] 1 < 2 & 3 > 2')
  assert.equal(formatTranscript(transcript, false), '第一行\nSecond line\n\n1 < 2 & 3 > 2')
})

test('WebVTT keeps speakers and text while dropping metadata, styling and timing markup', () => {
  const transcript = parseTranscript('视频.vtt', [
    'WEBVTT - 课程字幕\nKind: captions\nLanguage: zh',
    'STYLE\n::cue {color: green}',
    'REGION\nid:caption',
    'NOTE 备注\n不导入这一段',
    'topic-1\n01:02.000 --> 01:03.100 align:start position:20%\n<v 林老师>先<c.blue>看</c><01:02.500>这里</v>',
    '00:01:03.100 --> 00:01:04.000\n&lt;示例&gt;&nbsp;example',
  ].join('\n\n'))
  assert.deepEqual(transcript, {
    format: 'vtt',
    cues: [{ start: '00:01:02', text: '林老师：先看这里' }, { start: '00:01:03', text: '<示例> example' }],
  })
})

test('TXT preserves paragraphs, indentation and plain text regardless of timestamp mode', () => {
  const transcript = parseTranscript('outline.txt', '\uFEFF小结\r\n\r\n    <b>preserve</b>\r下一段\n')
  for (const timestamps of [true, false]) {
    assert.equal(formatTranscript(transcript, timestamps), '小结\n\n    <b>preserve</b>\n下一段\n')
  }
})

test('rejects unsupported, empty, binary and header-only files', () => {
  assert.throws(() => parseTranscript('video.mp4', 'hello'), /SRT/)
  assert.throws(() => parseTranscript('empty.txt', '\uFEFF \t \n'), /为空/)
  assert.throws(() => parseTranscript('binary.txt', 'DATA\x00DATA'), /UTF-8/)
  assert.throws(() => parseTranscript('empty.vtt', 'WEBVTT\n\nNOTE no captions'), /没有可导入/)
  assert.throws(() => parseTranscript('wrong.vtt', '00:01.000 --> 00:02.000\n字幕'), /WEBVTT/)
  assert.throws(() => parseTranscript('wrong.vtt', 'WEBVTT\n00:01.000 --> 00:02.000\n字幕'), /空行/)
})

test('arrows in SRT dialogue are not mistaken for another timing line', () => {
  const text = '1\n00:00:01,000 --> 00:00:02,000\n输入 --> 输出'
  assert.equal(formatTranscript(parseTranscript('diagram.srt', text), false), '输入 --> 输出')
})

test('a broken later cue fails the whole import with its position', () => {
  const first = '1\n00:00:01,000 --> 00:00:02,000\n有效内容'
  for (const broken of [
    '00:99:01,000 --> 00:00:03,000\n越界',
    '00:00:04,900 --> 00:00:04,300\n倒序',
    '00:00:04,300 --> 00:00:04,300\n无时长',
    '00:00:04,300 --> 00:00:04,900\n<i></i>',
    '00:00:04,300 --> 00:00:04,900',
    '未完成的字幕',
  ]) {
    assert.throws(() => parseTranscript('broken.srt', first + '\n\n2\n' + broken), /第 2 条/)
  }
  assert.throws(() => parseTranscript('broken.srt', first + '\n2\n00:00:03,000 --> 00:00:04,000\n缺少空行'), /空行/)
})
