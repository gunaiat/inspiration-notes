import { memo, useId, useLayoutEffect, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import NoteTitle from './NoteTitle'
import { playbackLinks } from './videoLink'
import { readProgress, savePosition } from './videoTimeline'
import './reader.css'

// Changes to the current section should never re-parse the Markdown.
interface BodyProps {
  content: string
  source?: string
}

export const NoteBody = memo(function NoteBody({ content, source }: BodyProps) {
  return <Markdown skipHtml remarkPlugins={[remarkGfm]} components={{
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
    if (!label || heading.closest('.note-heading')) continue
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
}

export default function NoteReader({ title, content, noteId, model, source }: ReaderProps) {
  const article = useRef<HTMLElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const toggle = useRef<HTMLButtonElement>(null)
  const listId = useId()
  const [outline, setOutline] = useState<Section[]>([])
  const [current, setCurrent] = useState(0)
  const [compact, setCompact] = useState(false)
  const [expanded, setExpanded] = useState(true)
  const [height, setHeight] = useState(0)
  const jumpPosition = useRef<number | null>(null)

  useLayoutEffect(() => {
    const scroll = article.current!.closest<HTMLElement>('.note-scroll')
    if (!scroll || !noteId) return
    scroll.scrollTop = readProgress(noteId)
    let last = scroll.scrollTop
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
    setOutline(roots)
    if (!scroll || !sections.length) return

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
  }, [title, content, source])

  useLayoutEffect(() => {
    const panel = list.current
    const selected = panel?.querySelector<HTMLElement>('[aria-current]')
    if (!panel || !selected || !expanded) return
    const top = selected.getBoundingClientRect().top - panel.getBoundingClientRect().top
    if (top < 0) panel.scrollTop += top
    else if (top + selected.offsetHeight > panel.clientHeight) panel.scrollTop += top + selected.offsetHeight - panel.clientHeight
  }, [current, expanded, height, outline])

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

  function renderItems(items: Section[]) {
    return <ol>{items.map((item) => <li key={item.index}>
      <button type="button" title={item.label} aria-current={current === item.index ? 'location' : undefined}
        onClick={() => jump(item)}>{item.label}</button>
      {!!item.children.length && renderItems(item.children)}
    </li>)}</ol>
  }

  const toc = !!outline.length && <nav className="reader-toc" aria-label="笔记目录"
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
      <button className="reader-toc-toggle" type="button" ref={toggle} aria-expanded={expanded} aria-controls={listId}
        title={expanded ? '收起目录' : '展开目录'} onClick={() => setExpanded(!expanded)}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
          <path d="M4 6h1m4 0h11M4 12h1m4 0h11M4 18h1m4 0h11" />
        </svg>
        目录
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <path d="m6 9 6 6 6-6" />
        </svg>
      </button>
      <div id={listId} ref={list} className="reader-toc-list" hidden={!expanded}
        style={{ maxHeight: compact ? height * .55 : Math.max(72, height - 108) }}>
        {renderItems(outline)}
      </div>
    </nav>
  return <div className={compact && outline.length ? 'reader-layout compact' : 'reader-layout'}>
    {toc}
    <article className="note-reader" ref={article}>
      <NoteTitle model={model}>{title}</NoteTitle>
      <NoteBody content={content} source={source} />
      {!content.trim() && <p className="notes-empty">这篇笔记还没有正文。</p>}
    </article>
  </div>
}
