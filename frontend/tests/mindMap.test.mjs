import assert from 'node:assert/strict'
import test from 'node:test'
import { buildOutlineRequest, layoutMap, mapTree, pageSize, readMindMapResult } from '../build/tests/mindMapData.js'

const sections = [
  { title: '课程', level: 1 }, { title: '分支', level: 2 }, { title: '示例', level: 4 },
  { title: '回滚', level: 2 }, { title: '示例', level: 3 }, { title: '规范', level: 2 },
]

test('map preserves reader heading indices, repeated labels and skipped heading levels', () => {
  const tree = mapTree('课程', sections, [{ section: 4, label: '恢复快照' }], 0)
  assert.equal(tree.section, 0)
  assert.deepEqual(tree.children.map(n => n.section), [1, 3, 5])
  assert.equal(tree.children[0].children[0].section, 2)
  const point = tree.children[1].children[0].children[0]
  assert.equal(point.section, 4)
  assert.equal(point.label, '恢复快照')
})

test('maps without headings can still display AI points linked to the top of the note', () => {
  const request = buildOutlineRequest([])
  const result = { points: [{ section: -1, label: '摘要' }], partial: true }
  assert.deepEqual(readMindMapResult(result, request), result)
  const root = mapTree('标题', [], result.points, 0)
  assert.equal(root.children[0].section, -1)
  assert.equal(root.children[0].point, true)
  assert.throws(() => readMindMapResult({ ...result, points: [{ section: 0, label: '摘要' }] }, request))
})

test('long notes sample both ends, preserve Unicode and remap AI points across pages', () => {
  const outline = Array.from({ length: 1101 }, () => ({ title: '🐳'.repeat(201), level: 2 }))
  const request = buildOutlineRequest(outline)
  assert.equal(request.headings.length, 500)
  assert.equal(new Set(request.indices).size, 500)
  assert.equal(request.indices[0], 0)
  assert.equal(request.headings[0], '🐳'.repeat(200))
  const result = readMindMapResult({ points: [{ section: 499, label: '结论' }], partial: false }, request)
  assert.equal(result.partial, true)
  assert.equal(result.points[0].section, 1100)
  const tree = mapTree('长文', outline, result.points, Math.floor(1100 / pageSize))
  assert.equal(tree.children.at(-1).children[0].section, 1100)
  assert.ok(mapTree('长文', outline, result.points, 0).children.every(n => !n.children.length))
})

test('invalid AI response fails before rendering any unlinked points', () => {
  const request = buildOutlineRequest(sections)
  const valid = { section: 0, label: '标题' }
  for (const points of [[], null, [null], [valid, { ...valid, section: -1 }], [{ ...valid, section: 6 }],
    [{ ...valid, section: '1' }], [{ ...valid, section: .5 }], [{ ...valid, label: '  ' }],
    [{ ...valid, label: '字'.repeat(81) }], Array(81).fill(valid)]) {
    assert.throws(() => readMindMapResult({ points, partial: false }, request), /知识点/)
  }
  assert.throws(() => readMindMapResult({ points: [valid] }, request))
})

test('folding removes only descendants, and map bounds cover all non-overlapping labels', () => {
  const tree = mapTree('课程', sections, [{ section: 2, label: '知识点'.repeat(24) }], 0)
  const folded = layoutMap(tree, new Set(['h1']))
  assert.deepEqual(folded.boxes.map(b => b.node.section), [0, 1, 3, 4, 5])
  const full = layoutMap(tree, new Set())
  assert.equal(full.boxes.length, sections.length + 1)
  assert.equal(full.links.length, full.boxes.length - 1)
  assert.ok(full.boxes.some(b => b.side === -1))
  assert.ok(full.boxes.some(b => b.lines.length > 1))
  for (const [i, box] of full.boxes.entries()) {
    assert.ok(box.x - box.width / 2 >= 0 && box.x + box.width / 2 <= full.width)
    assert.ok(box.y - box.height / 2 >= 0 && box.y + box.height / 2 <= full.height)
    for (const next of full.boxes.slice(i + 1)) {
      assert.ok(Math.abs(box.x - next.x) * 2 > box.width + next.width ||
        Math.abs(box.y - next.y) * 2 > box.height + next.height)
    }
  }
})

test('narrow screens lay out one vertical tree in reading order and bound unusual labels', () => {
  const headings = [...sections, { level: 2, title: '。'.repeat(2000) }]
  const tree = mapTree('课程', headings, [], 0)
  const compact = layoutMap(tree, new Set(), true)
  assert.deepEqual(compact.boxes.map(b => b.node.section), headings.map((_, index) => index))
  assert.ok(compact.width < 320)
  assert.ok(compact.boxes.at(-1).lines.at(-1).endsWith('…'))
  for (const [i, box] of compact.boxes.entries()) {
    if (i === 0) continue
    const prev = compact.boxes[i - 1]
    assert.ok(box.y - box.height / 2 > prev.y + prev.height / 2)
  }
})

test('AI provenance has a dedicated row on both layouts, even when a point matches a heading', () => {
  const text = '提交规范'
  const headings = [{ title: '正文', level: 2 }, { title: text, level: 3 }]
  const long = '核'.repeat(80)
  const points = [{ section: 0, label: text }, { section: 0, label: long }]
  const tree = mapTree('笔记', headings, points, 0)
  for (const compact of [false, true]) {
    const boxes = layoutMap(tree, new Set(), compact).boxes
    const [heading] = boxes.filter(b => b.node.label === text && !b.node.point)
    const [point, wrapped] = boxes.filter(b => b.node.point)
    assert.ok(boxes.filter(b => !b.node.point).every(b => !b.badge))
    assert.equal(point.badge.label, 'AI 提炼')
    assert.equal(point.height, heading.height + point.badge.height)
    assert.equal(point.node.section, 0)
    assert.equal(wrapped.badge.label, 'AI 提炼')
    assert.equal(wrapped.lines.join(''), long)
    assert.ok(wrapped.y - wrapped.height / 2 > point.y + point.height / 2)
    assert.ok(!layoutMap(tree, new Set(['h0']), compact).boxes.some(b => b.badge))
  }
})
