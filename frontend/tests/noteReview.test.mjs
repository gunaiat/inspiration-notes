import assert from 'node:assert/strict'
import test from 'node:test'
import { reviewNote } from '../build/tests/noteReview.js'

test('the review reports candidates with a source excerpt, omitting cue times and covered facts', () => {
  const transcript = '[00:00:01] “主干开发”降低风险，GitFlow 和 Trunk 的区别。\n' +
    '[00:00:04] 比如，支付团队。gitflow 达到 85％，平均延迟 1.5 ms。'
  const groups = reviewNote('延迟为 1.5ms，185%。', transcript)
  assert.deepEqual(groups.map(({ kind, items }) => [kind, items.map(item => item.label)]), [
    ['数据', ['85％']], ['术语', ['主干开发', 'GitFlow']], ['案例', ['支付团队']],
  ])
  assert.ok(groups.every(group => group.items.every(item =>
    item.excerpt.includes(item.label) && !item.excerpt.includes('00:00:'))))
  assert.deepEqual(reviewNote('主干开发和 gitflow，支付团队达到 85% 和 1.5 ms。', transcript), [])
})

test('the review handles long numeric runs, de-duplicates findings and limits each group independently', () => {
  const lines = Array.from({ length: 12 }, (_, i) => '「概念' + i + '」例如，场景' + i + '。' + i + '万元')
  const groups = reviewNote('', ['1'.repeat(120000), lines[0], ...lines].join('\n'))
  assert.equal(groups.length, 3)
  for (const {items} of groups) {
    assert.equal(items.length, 6)
    assert.equal(new Set(items.map(item => item.label)).size, 6)
  }
  assert.deepEqual(reviewNote('', ''), [])
})
