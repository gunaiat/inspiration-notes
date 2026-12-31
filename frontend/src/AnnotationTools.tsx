import { useEffect, useRef, useState } from 'react'
import { annotationsApi, colors, describeSelection, resolveSelection, type Anchor, type Annotation,
  type AnnotationStyle, type Color, type NewAnnotation } from './annotationsApi'
import type { Note } from './notesApi'
import './annotations.css'

export function captureSelection(range: Range) {
  const node = range.commonAncestorContainer
  const root = (node instanceof Element ? node : node.parentElement)?.closest('.annotation-body')
  if (!root) return
  const preceding = document.createRange()
  preceding.selectNodeContents(root)
  preceding.setEnd(range.startContainer, range.startOffset)
  const start = preceding.toString().length
  const text = root.textContent
  const anchor = describeSelection(text, start, start + range.toString().length)
  if (anchor) return { text, anchor }
}

// Collect all endpoints in a single pass over text nodes. Painting native ranges
// leaves the React-owned Markdown tree, its links and its headings untouched.
export function locateAnnotations(root: HTMLElement, items: Annotation[], updatedAt: string) {
  const ranges = new Map<string, Range>()
  if (!items.length) return ranges
  const text = root.textContent
  const points: { offset: number; end: boolean; range: Range }[] = []
  for (const entry of items) {
    const position = resolveSelection(text, entry, updatedAt === entry.note_updated_at)
    if (position < 0) continue
    const range = document.createRange()
    ranges.set(entry.id, range)
    points.push({ offset: position, end: false, range }, { offset: position + entry.quote.length, end: true, range })
  }
  points.sort((a, b) => a.offset - b.offset || Number(b.end) - Number(a.end))
  const nodes = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  let i = 0
  let offset = 0
  while (i < points.length && nodes.nextNode()) {
    const node = nodes.currentNode as Text
    while (i < points.length) {
      const { offset: absolute, end, range } = points[i]
      const index = absolute - offset
      if (index > node.length || (!end && index === node.length)) break
      if (end) range.setEnd(node, index)
      else range.setStart(node, index)
      i++
    }
    offset += node.length
  }
  return ranges
}

export function paintAnnotations(items: Annotation[], ranges: Map<string, Range>) {
  if (typeof Highlight === 'undefined' || !CSS.highlights) return
  const groups = new Map<string, Highlight>()
  for (const entry of items) {
    const range = ranges.get(entry.id)
    if (!range) continue
    const name = entry.kind + '-' + entry.color
    const group = groups.get(name) ?? new Highlight()
    group.add(range)
    groups.set(name, group)
  }
  groups.forEach((group, name) => CSS.highlights.set(name, group))
  return () => groups.forEach((group, name) => {
    if (CSS.highlights.get(name) === group) CSS.highlights.delete(name)
  })
}

export function BookmarkIcon({ filled }: { filled: boolean }) {
  return <svg width="16" height="16" viewBox="0 0 24 24" fill={filled ? 'currentColor' : 'none'}
    stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" aria-hidden="true">
    <path d="M6 3h12a1 1 0 0 1 1 1v17l-7-5-7 5V4a1 1 0 0 1 1-1Z" />
  </svg>
}

export function AnnotationEditor({ account, target, onClose, onSaved }: {
  account: string
  target: Annotation | NewAnnotation
  onClose: () => void
  onSaved: (item?: Annotation) => void
}) {
  const current = 'id' in target ? target : undefined
  const modal = useRef<HTMLDialogElement>(null)
  const [kind, setKind] = useState<AnnotationStyle['kind']>(current?.kind ?? 'highlight')
  const [color, setColor] = useState<Color>(current?.color ?? 'yellow')
  const [favorite, setFavorite] = useState(current?.favorite ?? false)
  const [comment, setComment] = useState(current?.comment ?? '')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const el = modal.current!
    el.showModal()
    return () => el.close()
  }, [])
  async function submit(remove: boolean) {
    if (pending || (remove && !window.confirm('删除这条摘录及其批注？原笔记内容会保留。'))) return
    setPending(true)
    setError('')
    try {
      if (remove && current) {
        await annotationsApi.remove(account, current)
        onSaved()
      } else {
        onSaved(await annotationsApi.save(account, target, { kind, color, favorite, comment }))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '无法保存摘录，请重试。')
      setPending(false)
    }
  }
  return <dialog className="mark-dialog" ref={modal} aria-label="划线批注"
    onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}
    onCancel={event => { event.preventDefault(); if (!pending) onClose() }}>
    <form onSubmit={event => { event.preventDefault(); void submit(false) }}>
      <fieldset disabled={pending}>
        <header>
          <h2>{current ? '编辑摘录' : '划线批注'}</h2>
          <button type="button" className="mark-favorite" aria-pressed={favorite} onClick={() => setFavorite(!favorite)}>
            <BookmarkIcon filled={favorite} />{favorite ? '已收藏' : '收藏'}
          </button>
        </header>
        <blockquote data-mark={color}><span data-kind={kind}>{target.quote}</span></blockquote>
        <div className="mark-options">
          <div className="mark-switch" role="group" aria-label="标记样式">
            <button type="button" aria-pressed={kind === 'highlight'} onClick={() => setKind('highlight')}>高亮</button>
            <button type="button" aria-pressed={kind === 'underline'} onClick={() => setKind('underline')}>下划线</button>
          </div>
          <div className="mark-palette" role="group" aria-label="标记颜色">
            {(Object.keys(colors) as Color[]).map(name => <button key={name} data-mark={name} type="button"
              aria-label={colors[name]} title={colors[name]} aria-pressed={name === color} onClick={() => setColor(name)}>
              {color === name ? '✓' : ''}
            </button>)}
          </div>
        </div>
        <label>个人批注 <small>选填</small>
          <textarea value={comment} maxLength={2000} rows={4} placeholder="记录思考、疑问或补充说明…"
            onChange={event => setComment(event.target.value)} />
        </label>
        {error && <p role="alert" className="note-message note-error">{error}</p>}
        <footer>
          {current && <button type="button" className="text-button" onClick={() => void submit(true)}>删除摘录</button>}
          <button type="button" className="note-secondary" onClick={onClose}>取消</button>
          <button className="note-primary" type="submit">{pending ? '处理中…' : current ? '保存修改' : '保存摘录'}</button>
        </footer>
      </fieldset>
    </form>
  </dialog>
}

export function useAnnotations(account: string, note: Note | null, initialId?: string) {
  const [items, setItems] = useState<Annotation[]>()
  const [target, edit] = useState<NewAnnotation | Annotation>()
  const [focusId, setFocusId] = useState(initialId)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const id = note?.id
  useEffect(() => {
    setItems(undefined)
    setError('')
    if (!id) return
    const controller = new AbortController()
    annotationsApi.read(account, id, controller.signal).then(result => {
      if (!controller.signal.aborted) setItems(result)
    }).catch(err => { if (!controller.signal.aborted) setError(err.message) })
    return () => controller.abort()
  }, [account, id, retry])

  function saved(item?: Annotation) {
    edit(undefined)
    setItems(undefined)
    setFocusId(item?.id)
    setRetry(n => n + 1)
  }
  return {
    marks: note ? {
      items, error, focusId, edit, updatedAt: note.updated_at,
      reload: () => setRetry(n => n + 1), clearFocus: () => setFocusId(undefined),
    } : undefined,
    create(anchor: Anchor, text: string) {
      if (!note) return
      const existing = items?.find(mark => mark.quote === anchor.quote
        && resolveSelection(text, mark, mark.note_updated_at === note.updated_at) === anchor.position)
      edit(existing ?? { note_id: note.id, note_updated_at: note.updated_at, ...anchor })
    },
    dialog: target && <AnnotationEditor account={account} target={target} onClose={() => edit(undefined)} onSaved={saved} />,
  }
}

export type ReaderMarks = ReturnType<typeof useAnnotations>['marks']
