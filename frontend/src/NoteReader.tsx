import { memo, useId, useLayoutEffect, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import NoteTitle from './NoteTitle'
import { BookmarkIcon, locateAnnotations, paintAnnotations, type ReaderMarks } from './AnnotationTools'
import { playbackLinks } from './videoLink'
import type { Passage } from './knowledgeApi'
import { markPassage } from './knowledgePassages'
import { readProgress, savePosition } from './videoTimeline'
import './reader.css'

// Changes to the current section should never re-parse the Markdown.
interface BodyProps {
  content: string
  source?: string
  passage?: Passage
}

export const NoteBody = memo(function NoteBody({ content, source, passage }: BodyProps) {
  return <Markdown skipHtml remarkPlugins={[remarkGfm]} rehypePlugins={passage && markPassage(content, passage, source)} components={{
    img: ({ alt }) => <span>{alt}</span>,
    a: ({ href, children }) => {
      return href && /^https?:\/\//.test(href)
        ? <a href={href} target="_blank" rel="noreferrer noopener">{children}</a>
        : <span>{children}</span>
    },
    table: ({ children }) => <div className="reader-table"><table>{children}</table></div>,
  }}>{playbackLinks(content, source)}</Markdown>
})

interface Section {
  index: number
  heading: HTMLElement
  label: string
  children: Section[]
}

function readOutline(article: HTMLElement) {
  const roots: Section[] = []
  const sections: Section[] = []
  const ancestors: Section[] = []
  // The rendered headings already account for fenced code, setext headings and inline formatting.
  for (const heading of article.querySelectorAll<HTMLElement>('h1,h2,h3,h4,h5,h6')) {
    const label = heading.textContent.trim()
    // GFM appends a synthetic "Footnotes" heading that isn't a saved section.
    if (!label || heading.closest('.note-heading, [data-footnotes]')) continue
    const section: Section = { index: sections.length, heading, label, children: [] }
    while (ancestors.length && ancestors.at(-1)!.heading.tagName >= heading.tagName) ancestors.pop()
    const siblings = ancestors.at(-1)?.children ?? roots
    siblings.push(section)
    sections.push(section)
    ancestors.push(section)
  }
  return { roots, sections }
}

function sectionAt(scroll: HTMLElement, sections: Section[], offset: number) {
  if (scroll.scrollTop > 0 && scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 1) return sections.length - 1
  const line = scroll.getBoundingClientRect().top + offset
  let start = 0
  let end = sections.length
  while (start < end) {
    const mid = Math.floor((start + end) / 2)
    if (sections[mid].heading.getBoundingClientRect().top <= line) start = mid + 1
    else end = mid
  }
  return Math.max(0, start - 1)
}

interface ReaderProps extends BodyProps {
  title: string
  model?: string | null
  noteId?: string
  marks?: ReaderMarks
  onOutline?: (headings: Array<{ title: string; level: number }>) => void
  mapTarget?: { index: number }
}

export default function NoteReader({ title, content, noteId, model, source, marks, onOutline, mapTarget, passage }: ReaderProps) {
  const article = useRef<HTMLElement>(null)
  const body = useRef<HTMLDivElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const toggle = useRef<HTMLButtonElement>(null)
  const listId = useId()
  const [outline, setOutline] = useState<Section[]>([])
  const [current, setCurrent] = useState(0)
  const [compact, setCompact] = useState(false)
  const [expanded, setExpanded] = useState(true)
  const [height, setHeight] = useState(0)
  const jumpPosition = useRef<number | null>(null)
  const headingIndex = useRef<Section[]>([])
  const [showMarks, setShowMarks] = useState(false)
  const [active, setActive] = useState('')
  const [ranges, setRanges] = useState(new Map<string, Range>())
  const [missingHit, setMissingHit] = useState(false)
  const canMark = !!marks
  const viewingMarks = canMark && (showMarks || !outline.length)
  const hasPanel = canMark || !!outline.length

  useLayoutEffect(() => {
    const scroll = article.current!.closest<HTMLElement>('.note-scroll')
    if (!scroll || !noteId) return
    let last = readProgress(noteId)
    scroll.scrollTop = last
    let timer = 0
    const save = () => {
      window.clearTimeout(timer)
      savePosition(noteId, last)
    }
    const changed = () => {
      if (scroll.hidden) return
      last = scroll.scrollTop
      window.clearTimeout(timer)
      timer = window.setTimeout(save, 500)
    }
    scroll.addEventListener('scroll', changed)
    window.addEventListener('pagehide', save)
    return () => {
      scroll.removeEventListener('scroll', changed)
      window.removeEventListener('pagehide', save)
      save()
    }
  }, [noteId])

  useLayoutEffect(() => {
    const body = article.current!
    const scroll = body.closest<HTMLElement>('.note-scroll')
    const { roots, sections } = readOutline(body)
    headingIndex.current = sections
    onOutline?.(sections.map(({ label, heading }) => ({ title: label, level: Number(heading.tagName[1]) })))
    setOutline(roots)
    if (!scroll || (!sections.length && !canMark)) return

    jumpPosition.current = null
    let narrow: boolean | undefined
    const trackSection = () => {
      // Several headings can share the same scroll position near the end of the note.
      if (scroll.scrollTop === jumpPosition.current) return
      jumpPosition.current = null
      setCurrent(sectionAt(scroll, sections, narrow ? 80 : 40))
    }
    const measure = () => {
      if (scroll.hidden) return
      const isNarrow = scroll.offsetWidth < 700
      if (narrow !== isNarrow) {
        narrow = isNarrow
        setCompact(narrow)
        setExpanded(!narrow)
      }
      setHeight(scroll.clientHeight)
      trackSection()
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(scroll)
    observer.observe(body)
    scroll.addEventListener('scroll', trackSection)
    return () => {
      observer.disconnect()
      scroll.removeEventListener('scroll', trackSection)
    }
  }, [title, content, source, canMark, onOutline, passage])

  function locate(id: string) {
    const range = ranges.get(id)
    const scroll = article.current?.closest<HTMLElement>('.note-scroll')
    setActive(id)
    if (!scroll || !range) {
      setExpanded(true)
      return
    }
    if (scroll.offsetWidth < 700) setExpanded(false)
    const first = range.getClientRects()[0]
    if (first) {
      scroll.scrollTop += first.top - scroll.getBoundingClientRect().top - Math.max(72, scroll.clientHeight / 3)
      const wide = range.startContainer.parentElement?.closest('pre, .reader-table')
      if (wide && wide.scrollWidth > wide.clientWidth) {
        wide.scrollLeft += first.left - wide.getBoundingClientRect().left - 24
      }
    }
    if (typeof Highlight === 'undefined' || !CSS.highlights) {
      document.getSelection()?.removeAllRanges()
      document.getSelection()?.addRange(range)
    }
  }

  const [pendingJump, setPendingJump] = useState<string>()
  useLayoutEffect(() => {
    if (!marks?.items) return
    const positions = locateAnnotations(body.current!, marks.items, marks.updatedAt)
    setRanges(positions)
    if (marks.focusId) {
      setShowMarks(true)
      if (!positions.has(marks.focusId) || !compact) setExpanded(true)
      setPendingJump(marks.focusId)
      marks.clearFocus()
    }
    return paintAnnotations(marks.items, positions)
  }, [marks?.items, marks?.updatedAt, source, content, passage])

  useLayoutEffect(() => {
    const hit = body.current?.querySelector<HTMLElement>('mark.passage-hit')
    setMissingHit(!!passage && !hit)
    if (!passage) return
    // Let the outline and the mobile layout settle before centering the first match.
    const frame = requestAnimationFrame(() => {
      const scroll = article.current?.closest<HTMLElement>('.note-scroll')
      if (!scroll || scroll.hidden) return
      if (!hit) { scroll.scrollTop = 0; return }
      scroll.scrollTop += hit.getBoundingClientRect().top - scroll.getBoundingClientRect().top
        - Math.max(72, scroll.clientHeight / 4)
      const wide = hit.closest('pre, .reader-table')
      if (wide) wide.scrollLeft += hit.getBoundingClientRect().left - wide.getBoundingClientRect().left - 24
    })
    return () => cancelAnimationFrame(frame)
  }, [content, passage, source])

  // Wait for the outline and compact layout to settle before measuring the range.
  useLayoutEffect(() => {
    if (pendingJump) {
      locate(pendingJump)
      setPendingJump(undefined)
    }
  }, [pendingJump])

  useLayoutEffect(() => {
    const panel = list.current
    const selected = panel?.querySelector<HTMLElement>('[aria-current]')
    if (!panel || !selected || !expanded) return
    const top = selected.getBoundingClientRect().top - panel.getBoundingClientRect().top
    if (top < 0) panel.scrollTop += top
    else if (top + selected.offsetHeight > panel.clientHeight) panel.scrollTop += top + selected.offsetHeight - panel.clientHeight
  }, [current, active, viewingMarks, expanded, height, outline, ranges])

  function jump({ heading, index }: Section) {
    const scroll = heading.closest<HTMLElement>('.note-scroll')
    if (!scroll) return
    if (compact) setExpanded(false)
    heading.tabIndex = -1
    heading.focus({ preventScroll: true })
    scroll.scrollTop += heading.getBoundingClientRect().top - scroll.getBoundingClientRect().top - (compact ? 60 : 20)
    jumpPosition.current = scroll.scrollTop
    setCurrent(index)
  }

  // The map and outline use the same rendered headings, including repeated titles.
  useLayoutEffect(() => {
    if (!mapTarget) return
    setShowMarks(false)
    const target = headingIndex.current[mapTarget.index]
    if (target) jump(target)
    else {
      const scroll = article.current?.closest<HTMLElement>('.note-scroll')
      if (scroll) scroll.scrollTop = 0
      setCurrent(0)
    }
  }, [mapTarget])

  function renderItems(items: Section[]) {
    return <ol>{items.map((item) => <li key={item.index}>
      <button type="button" title={item.label} aria-current={current === item.index ? 'location' : undefined}
        onClick={() => jump(item)}>{item.label}</button>
      {!!item.children.length && renderItems(item.children)}
    </li>)}</ol>
  }

  function showPanel(annotations: boolean) {
    setShowMarks(annotations)
    setExpanded(annotations !== viewingMarks || !expanded)
  }

  const toc = hasPanel && <nav className={'reader-toc' + (expanded ? '' : ' is-collapsed')} aria-label="笔记目录"
      onBlur={(event) => {
        if (compact && !event.currentTarget.contains(event.relatedTarget)) setExpanded(false)
      }}
      onKeyDown={(event) => {
        if (expanded && event.key === 'Escape') {
          event.preventDefault()
          setExpanded(false)
          toggle.current?.focus()
        }
      }}>
      <div className="reader-toc-tabs">
        {!!outline.length && <button type="button" ref={toggle} aria-expanded={expanded && !viewingMarks} aria-controls={listId}
          onClick={() => showPanel(false)}>目录</button>}
        {marks && <button type="button" ref={outline.length ? undefined : toggle} aria-expanded={expanded && viewingMarks}
          aria-controls={listId} onClick={() => showPanel(true)}>批注{!!marks.items?.length && ' ' + marks.items.length}</button>}
        <button className="reader-toc-toggle" type="button" aria-expanded={expanded} aria-controls={listId}
          aria-label={expanded ? '收起侧栏' : '展开侧栏'} onClick={() => setExpanded(!expanded)}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>
      </div>
      <div id={listId} ref={list} className="reader-toc-list" hidden={!expanded}
        style={{ maxHeight: compact ? height * .55 : Math.max(72, height - 108) }}>
        {marks && viewingMarks ? <div className="reader-marks">
          {marks.error ? <div role="alert">{marks.error}<button onClick={marks.reload}>重新加载</button></div>
            : !marks.items ? <p role="status">正在读取批注…</p>
            : !marks.items.length ? <p>选中笔记正文，点击「划线批注」留下重点。</p>
            : marks.items.map(item => <div key={item.id} data-mark={item.color} className="reader-mark"
              aria-current={active === item.id ? 'location' : undefined}>
              <button type="button" className="mark-location" title={item.quote} onClick={() => locate(item.id)}
                disabled={!ranges.has(item.id)}>
                <span>{item.quote}</span>
                {item.comment && <strong>{item.comment}</strong>}
              </button>
              {!ranges.has(item.id) && <small>正文有变，无法定位</small>}
              <div>
                {item.favorite && <span aria-label="已收藏"><BookmarkIcon filled /></span>}
                <button type="button" onClick={() => marks.edit(item)}>编辑摘录</button>
              </div>
            </div>)}
        </div> : renderItems(outline)}
      </div>
    </nav>
  return <div className={compact && hasPanel ? 'reader-layout compact' : 'reader-layout'}>
    {toc}
    <article className="note-reader" ref={article}>
      <NoteTitle model={model}>{title}</NoteTitle>
      {missingHit && <p role="status" className="note-message">未能定位这个片段，正文可能已修改。</p>}
      <div ref={body} className="annotation-body"><NoteBody content={content} source={source} passage={passage} /></div>
      {!content.trim() && <p className="notes-empty">这篇笔记还没有正文。</p>}
    </article>
  </div>
}
