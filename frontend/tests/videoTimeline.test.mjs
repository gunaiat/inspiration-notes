import assert from 'node:assert/strict'
import test from 'node:test'
import { playbackLinks, videoUrl } from '../build/tests/videoLink.js'
import { clearProgress, formatTime, readProgress, savePosition, timedCues } from '../build/tests/videoTimeline.js'

const base = 'https://www.bilibili.com/video/BV1xx411c7mD/'
const part = base + '?p=2'

test('caption links open the selected Bilibili part at the right time and reject invalid sources', () => {
  assert.equal(videoUrl(part), part)
  assert.equal(videoUrl(part, 70.99), part + '&t=70')
  assert.equal(videoUrl(base, 0), base + '?t=0')
  assert.equal(videoUrl('https://www.bilibili.com/video/av170001/', 2), 'https://www.bilibili.com/video/av170001/?t=2')
  for (const value of [part.replace('.com', '.com.example.org'), part + '&u=1', base + '?p=0', 'javascript:alert(1)']) {
    assert.equal(videoUrl(value, 0), undefined)
    assert.equal(playbackLinks('[00:05]', value), '[00:05]')
  }
  assert.equal(videoUrl(base, Infinity), undefined)
  assert.equal(videoUrl(base, -1), undefined)
})

test('timestamps survive editing away the header and only seek within the same video part', () => {
  const input = '## [01:05] 示例\n[01:10:15] 结束\n[12:80] 无效\n[12:10](https://example.com)'
  const linked = playbackLinks(input, part)
  assert.ok(linked.includes('[01:05](' + part + '&t=65)'))
  assert.ok(linked.includes('[01:10:15](' + part + '&t=4215)'))
  assert.ok(linked.endsWith('[12:80] 无效\n[12:10](https://example.com)'))
})

test('cue parsing includes equal starts and retains multi-line captions in chronological order', () => {
  const cues = timedCues('[01:00:02] 尾声\r\n[00:00:05] 开场\n第二行\n\n[00:00:05] 补充')
  assert.deepEqual(cues, [
    { seconds: 5, text: '开场\n第二行' }, { seconds: 5, text: '补充' }, { seconds: 3602, text: '尾声' },
  ])
  assert.equal(formatTime(3602.7), '01:00:02')
  assert.equal(formatTime(-1), '00:00:00')
})

test('reading progress is independent per note and optional in private mode', (t) => {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  t.after(() => {
    if (descriptor) Object.defineProperty(globalThis, 'localStorage', descriptor)
    else delete globalThis.localStorage
  })
  const values = new Map()
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true, value: { getItem: k => values.get(k), setItem: (k, v) => values.set(k, v), removeItem: k => values.delete(k) },
  })
  savePosition('a', 720.5)
  savePosition('a', Infinity)
  assert.equal(readProgress('a'), 720)
  assert.equal(readProgress('b'), 0)
  values.set('note:a:time', '85')
  savePosition('b', 130)
  clearProgress('a')
  assert.deepEqual([...values.entries()], [['note:b:scroll', '130']])
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, get() { throw new Error('disabled') } })
  clearProgress('b')
  savePosition('a', 8)
  assert.equal(readProgress('a'), 0)
})
