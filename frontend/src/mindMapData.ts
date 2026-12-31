export type MapHeading = { title: string; level: number }
export type MapPoint = { section: number; label: string }
export type MapResult = { points: MapPoint[]; partial: boolean }
export const pageSize = 250

// Keep a reverse index so sampled headings (including identical titles) still
// link to their actual position in the reader, not the model's sampled index.
export function buildOutlineRequest(sections: MapHeading[]) {
  const count = Math.min(sections.length, 500)
  const indices = Array.from({ length: count }, (_, i) =>
    count < 2 ? i : Math.round(i * (sections.length - 1) / (count - 1)))
  let partial = sections.length > count
  const headings = indices.map(i => {
    const chars = Array.from(sections[i].title.trim())
    if (chars.length > 200) partial = true
    return chars.slice(0, 200).join('') || '无标题章节'
  })
  return { headings, indices, partial }
}

export function readMindMapResult(raw: unknown, request: ReturnType<typeof buildOutlineRequest>): MapResult {
  const invalid = new Error('模型返回的知识点不完整或无法定位，请重试。')
  if (!raw || typeof raw !== 'object' || !('partial' in raw) || typeof raw.partial !== 'boolean' ||
    !('points' in raw) || !Array.isArray(raw.points) || !raw.points.length || raw.points.length > 80) throw invalid
  const points = raw.points.map(item => {
    if (!item || typeof item.label !== 'string' || !item.label.trim() || Array.from(item.label).length > 80 ||
      !Number.isInteger(item.section)) throw invalid
    const section = request.indices.length ? request.indices[item.section] : item.section === -1 ? -1 : undefined
    if (section === undefined) throw invalid
    return { section, label: item.label.trim() }
  })
  return { points, partial: raw.partial || request.partial }
}

export interface MapNode extends MapPoint {
  id: string
  children: MapNode[]
  point?: boolean
}

export function mapTree(title: string, sections: MapHeading[], points: MapPoint[], page: number): MapNode {
  const root: MapNode = { id: 'root', section: -1, label: title, children: [] }
  const parents = [root]
  const targets = new Map<number, MapNode>([[-1, root]])
  const start = page * pageSize
  sections.slice(start, start + pageSize).forEach(({ title, level }, offset) => {
    const section = start + offset
    const node = { id: 'h' + section, label: title, section, children: [] }
    while (parents.length > 1 && sections[parents.at(-1)!.section].level >= level) parents.pop()
    parents.at(-1)!.children.push(node)
    parents.push(node)
    targets.set(section, node)
  })
  points.forEach(({ section, label }, i) => {
    targets.get(section)?.children.push({ id: 'p' + i, section, label, children: [], point: true })
  })
  // Generated notes sometimes begin with a copy of the note title.
  if (root.children.length === 1 && !root.children[0].point && root.children[0].label === title) {
    return root.children[0]
  }
  return root
}

// A conservative font metric keeps SVG and PNG line breaks identical, even if
// the viewing machine uses a different CJK fallback font.
function wrap(label: string, size: number, limit: number, maxLines: number) {
  const lines: string[] = []
  let line = ''
  let width = 0
  let widest = 0
  for (const char of label.replace(/[\x00-\x1f\ufffe\uffff]/g, ' ').replace(/\s+/g, ' ').trim()) {
    const advance = size * (/^[il.,:; '!|]$/.test(char) ? .36 : /^[a-z0-9_-]$/.test(char) ? .64
      : /^[A-Z]$/.test(char) && !/[MW]/.test(char) ? .76 : 1.04)
    if (line && width + advance > limit && (width >= limit || !/[，。；、：！？）】」,.!?]/.test(char))) {
      if (lines.length === maxLines - 1) {
        line = Array.from(line).slice(0, -1).join('') + '…'
        break
      }
      lines.push(line.trimEnd())
      widest = Math.max(widest, width)
      width = 0
      line = ''
    }
    if (!line && char === ' ') continue
    width += advance
    line += char
  }
  lines.push(line || '未命名')
  return { lines, width: Math.ceil(Math.max(widest, width)) }
}

export interface MapBox {
  node: MapNode
  badge?: { label: string; height: number }
  depth: number
  side: number
  color: number
  lines: string[]
  size: number
  width: number
  height: number
  x: number
  y: number
}

// Measure whole subtrees first. Each sibling gets a disjoint vertical band,
// then its descendants are placed outwards from the edge of its own box.
export function layoutMap(root: MapNode, collapsed: Set<string>, compact = false) {
  const boxes: MapBox[] = []
  const links: { from: MapBox; to: MapBox }[] = []
  function measure(node: MapNode, depth: number): Branch {
    const size = depth === 0 ? 18 : depth === 1 && !node.point ? 16 : 14
    const { lines, width } = wrap(node.label, size, depth === 0 ? 232 : 186, node.point ? 7 : 4)
    // Reserve a separate row so the provenance survives wrapping and SVG/PNG export.
    const badge = node.point ? { label: 'AI 提炼', height: 24 } : undefined
    const box: MapBox = {
      node, badge, depth, color: 0, size, lines, x: 0, y: 0, side: 1,
      width: Math.max(depth === 0 ? 146 : 88, width + (depth === 0 ? 44 : 34)),
      height: (size + 7) * lines.length + (depth === 0 ? 30 : depth === 1 ? 24 : 18) + (badge?.height ?? 0),
    }
    const children = collapsed.has(node.id) ? [] : node.children.map(child => measure(child, depth + 1))
    return { box, children, span: Math.max(box.height, stackHeight(children, 14)) }
  }
  interface Branch { box: MapBox; children: Branch[]; span: number }
  function stackHeight(list: Branch[], gap: number) {
    return list.reduce((sum, b) => sum + b.span, 0) + Math.max(0, list.length - 1) * gap
  }
  function place(parent: MapBox, branches: Branch[], side: number, offset: number) {
    const gap = parent.depth === 0 ? 34 : 14
    let top = parent.y - stackHeight(branches, gap) / 2
    branches.forEach(({ box, children, span }, i) => {
      box.side = side
      box.color = parent.depth ? parent.color : i + offset
      box.x = parent.x + side * ((parent.width + box.width) / 2 + (parent.depth ? 56 : 76))
      box.y = top + span / 2
      top += span + gap
      boxes.push(box)
      links.push({ from: parent, to: box })
      place(box, children, side, 0)
    })
  }
  const tree = measure(root, 0)
  if (compact) {
    // A vertical tree leaves room to read labels on narrow screens without
    // having to pan left and right to follow the same branch.
    let top = 0
    function stack({ box, children }: Branch, color: number, parent?: MapBox) {
      if (parent) links.push({ from: parent, to: box })
      box.color = color
      box.x = box.depth * 36 + box.width / 2
      box.y = top + box.height / 2
      boxes.push(box)
      top += box.height + 12
      children.forEach((child, i) => stack(child, parent ? color : i, box))
    }
    stack(tree, 0)
  } else {
    const { box, children } = tree
    boxes.push(box)
    const split = children.length <= 2 ? children.length : Math.ceil(children.length / 2)
    place(box, children.slice(0, split), 1, 0)
    place(box, children.slice(split), -1, split)
  }
  const left = Math.min(...boxes.map(item => item.x - item.width / 2))
  const top = Math.min(...boxes.map(item => item.y - item.height / 2))
  const right = Math.max(...boxes.map(item => item.x + item.width / 2))
  const bottom = Math.max(...boxes.map(item => item.y + item.height / 2))
  for (const item of boxes) {
    item.x -= left
    item.y -= top
  }
  return { boxes, links, width: right - left, height: bottom - top, compact }
}
