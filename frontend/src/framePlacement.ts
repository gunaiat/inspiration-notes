import type { Element, Root } from 'hast'
import type { Frame } from './framesApi.js'
import { activeCue, linkedTime } from './videoTimeline.js'

// Insert figures at block boundaries so timestamps inside headings, lists and tables
// keep their Markdown semantics. Ignore arbitrary links and raw HTML.
export function placeFrames(root: Root, source: string, frames: Frame[]) {
  const anchors: { seconds: number; block: number }[] = []
  function visit(node: Element, block: number) {
    if (node.tagName === 'a' && typeof node.properties.href === 'string') {
      const seconds = linkedTime(source, node.properties.href)
      if (seconds !== null) anchors.push({ seconds, block })
    }
    for (const child of node.children) if (child.type === 'element') visit(child, block)
  }
  root.children.forEach((node, index) => { if (node.type === 'element') visit(node, index) })
  anchors.sort((a, b) => a.seconds - b.seconds)
  const groups = new Map<number, Element[]>()
  for (const frame of frames) {
    const reached = activeCue(anchors, frame.seconds)
    const block = anchors[Math.max(0, reached)]?.block ?? root.children.length - 1
    const group = groups.get(block) ?? []
    group.push({ type: 'element', tagName: 'figure', properties: { id: frame.id }, children: [] })
    groups.set(block, group)
  }
  // Work backwards so each insertion preserves the earlier block indices.
  for (const block of Array.from(groups.keys()).sort((a, b) => b - a)) {
    root.children.splice(block + 1, 0, ...groups.get(block)!)
  }
}
