import assert from 'node:assert/strict'
import test from 'node:test'
import { playbackLinks } from '../build/tests/videoLink.js'
import { activeCue, formatTime, linkedTime, playerUrl, readProgress, savePosition, timedCues } from '../build/tests/videoTimeline.js'

const base = 'https://www.bilibili.com/video/BV1xx411c7mD/'
const part = base + '?p=2'

test('the fallback player carries exactly the selected video, part and seek time', () => {
  const url = new URL(playerUrl(part, 70.99, true))
  assert.equal(url.origin + url.pathname, 'https://player.bilibili.com/player.html')
  assert.deepEqual(Object.fromEntries(url.searchParams), {
    bvid: 'BV1xx411c7mD', p: '2', t: '70', autoplay: '1', danmaku: '0', poster: '1',
  })
  const av = new URL(playerUrl('https://www.bilibili.com/video/av170001/', -4, false))
  assert.equal(av.searchParams.get('aid'), '170001')
  assert.equal(av.searchParams.get('p'), '1')
  assert.equal(av.searchParams.get('t'), '0')
  assert.equal(av.searchParams.get('autoplay'), '0')
  for (const value of [part.replace('.com', '.com.example.org'), part + '&u=1', base + '?p=0', 'javascript:alert(1)']) {
    assert.equal(playerUrl(value, 0, false), null)
    assert.equal(linkedTime(value, value + '&t=30'), null)
  }
  assert.equal(playerUrl(base, Infinity, false), null)
})

test('timestamps survive editing away the header and only seek within the same video part', () => {
  const input = '## [01:05] 示例\n[01:10:15] 结束\n[12:80] 无效\n[12:10](https://example.com)'
  const linked = playbackLinks(input, part)
  assert.ok(linked.includes('[01:05](' + part + '&t=65)'))
  assert.ok(linked.includes('[01:10:15](' + part + '&t=4215)'))
  assert.ok(linked.endsWith('[12:80] 无效\n[12:10](https://example.com)'))
  assert.equal(linkedTime(part, part + '&t=65'), 65)
  assert.equal(linkedTime(base, base + '?t=0'), 0)
  for (const href of [base + '?p=3&t=65', part + '&t=-3', part + '&t=10&next=4', undefined]) {
    assert.equal(linkedTime(part, href), null)
  }
})

test('cue lookup includes equal starts and retains multi-line captions in chronological order', () => {
  const cues = timedCues('[01:00:02] 尾声\r\n[00:00:05] 开场\n第二行\n\n[00:00:05] 补充')
  assert.deepEqual(cues, [
    { seconds: 5, text: '开场\n第二行' }, { seconds: 5, text: '补充' }, { seconds: 3602, text: '尾声' },
  ])
  assert.equal(activeCue([], 1), -1)
  assert.equal(activeCue(cues, 4.99), -1)
  assert.equal(activeCue(cues, 5), 1)
  assert.equal(activeCue(cues, 3601), 1)
  assert.equal(activeCue(cues, 3602), 2)
  assert.equal(formatTime(3602.7), '01:00:02')
  assert.equal(formatTime(-1), '00:00:00')
})

test('numeric playback and reading progress are independent per note and optional in private mode', (t) => {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  t.after(() => {
    if (descriptor) Object.defineProperty(globalThis, 'localStorage', descriptor)
    else delete globalThis.localStorage
  })
  const values = new Map()
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true, value: { getItem: k => values.get(k), setItem: (k, v) => values.set(k, v) },
  })
  savePosition('a', 'time', 32.8)
  savePosition('a', 'scroll', 720)
  savePosition('a', 'time', Infinity)
  assert.deepEqual(readProgress('a'), { time: 32, scroll: 720 })
  assert.deepEqual(readProgress('b'), { time: 0, scroll: 0 })
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, get() { throw new Error('disabled') } })
  savePosition('a', 'time', 8)
  assert.deepEqual(readProgress('a'), { time: 0, scroll: 0 })
})
