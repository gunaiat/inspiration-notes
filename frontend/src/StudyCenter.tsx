import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import NoteWorkspace from './NoteWorkspace'
import { notesApi, type Note, type NoteInput } from './notesApi'
import './studyCenter.css'

const AnnotationsPage = lazy(() => import('./AnnotationsPage'))
const PracticePage = lazy(() => import('./PracticePage'))
const FlashcardsPage = lazy(() => import('./FlashcardsPage'))

const tabs = {
  excerpts: { title: '我的摘录', path: 'm4 16 11-12 5 5L9 20H4v-4ZM12 7l5 5M4 20h16' },
  practice: { title: '智能练习', path: 'M9 5H5v16h14V5h-4M9 3h6v4H9zM8 14l3 3 5-6' },
  mistakes: { title: '错题本', path: 'M5 4h14v16H5zM3 8h4m-4 8h4m3-7 6 6m0-6-6 6' },
  cards: { title: '记忆卡片', path: 'M7 4h14v12H7zM3 8v12h14M11 9h6m-6 3h4' },
}
export type StudyTab = keyof typeof tabs

interface Props {
  account: string
  tab: StudyTab
  opened?: Note | NoteInput
  initialNoteIds?: string[]
  initialCourseId?: string
  onOpen: (note?: Note) => void
  onChange: (tab: StudyTab) => void
  onBlockChange: (dirty: boolean, busy: boolean) => void
  onGenerate: (url: string, templateId?: string, sourceNoteId?: string) => void
}

export default function StudyCenter({ account, tab, opened, initialNoteIds, initialCourseId,
  onOpen, onChange, onBlockChange, onGenerate }: Props) {
  const [annotationId, setAnnotationId] = useState<string>()
  const [error, setError] = useState('')
  const [opening, setOpening] = useState(false)
  const [study, setStudy] = useState({ dirty: false, busy: false })
  const [reader, setReader] = useState({ dirty: false, busy: false })
  const updateStudy = useCallback((dirty: boolean, busy: boolean) => setStudy({ dirty, busy }), [])
  const updateReader = useCallback((dirty: boolean, busy: boolean) => setReader({ dirty, busy }), [])
  const request = useRef<AbortController | null>(null)
  const scroll = useRef(0)
  useEffect(() => () => request.current?.abort(), [])
  useLayoutEffect(() => {
    onBlockChange(study.dirty || reader.dirty, study.busy || reader.busy || opening)
    return () => onBlockChange(false, false)
  }, [study, reader, opening, onBlockChange])
  const hidden = !!opened
  useLayoutEffect(() => {
    if (!hidden) window.scrollTo(0, scroll.current)
  }, [hidden])

  async function read(id: string, annotation?: string) {
    if (request.current || study.busy) return
    const controller = new AbortController()
    request.current = controller
    setOpening(true)
    setError('')
    try {
      const note = await notesApi.get(account, id, controller.signal)
      if (controller.signal.aborted) return
      scroll.current = window.scrollY
      setAnnotationId(annotation)
      onOpen(note)
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '暂时无法打开笔记。')
    } finally {
      request.current = null
      if (!controller.signal.aborted) setOpening(false)
    }
  }

  const child = { account, initialNoteIds, initialCourseId, hidden, onOpen: read, onBlockChange: updateStudy }
  return <>
    <section className="learning-center" hidden={hidden} aria-label="学习中心">
      <div className="heading-row">
        <div><p className="eyebrow">STUDY <span>✳</span></p><h1>学习中心</h1></div>
        <svg className="learning-art" viewBox="0 0 144 72" fill="none" stroke="currentColor" strokeWidth="1.7"
          strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M15 62h113" stroke="#cedcd2" />
          <g transform="rotate(-10 55 34)"><rect x="30" y="7" width="62" height="43" rx="6" fill="#e1ede3" />
            <path d="M41 18h25M41 25h19M41 32h14" /></g>
          <g transform="rotate(7 81 39)"><rect x="56" y="17" width="61" height="42" rx="6" fill="white" />
            <circle cx="75" cy="37" r="9" fill="#e5f2e9"/><path d="m71 37 3 3 5-6m11 1h17m-17 6h10" /></g>
          <path d="M121 6v12m-6-6h12M14 32v8m-4-4h8" stroke="#b89055" />
        </svg>
      </div>
      <nav className="learning-tabs" aria-label="学习工具">
        {(Object.keys(tabs) as StudyTab[]).map(key => <button type="button" key={key} disabled={study.busy || opening}
          aria-current={tab === key ? 'page' : undefined} onClick={() => {
            if (tab === key || (study.dirty && !window.confirm('当前学习内容尚未保存，确定离开吗？'))) return
            setError('')
            onChange(key)
          }}>
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round"
            strokeLinejoin="round" aria-hidden="true"><path d={tabs[key].path}/></svg>
          {tabs[key].title}
        </button>)}
      </nav>
      {error && <div role="alert" className="note-message note-error">{error}</div>}
      {opening && <p role="status">正在打开原笔记…</p>}
      <Suspense fallback={<p role="status">正在读取学习记录…</p>}>
        {tab === 'excerpts' ? <AnnotationsPage account={account} hidden={hidden} onOpen={read} />
          : tab === 'cards' ? <FlashcardsPage {...child} />
          : <PracticePage key={tab} {...child} mistakes={tab === 'mistakes'} />}
      </Suspense>
    </section>
    {opened && <NoteWorkspace accountEmail={account} initial={opened} initialAnnotationId={annotationId}
      onBlockChange={updateReader} onClose={() => onOpen()} onDeleted={() => onOpen()} onSaved={onOpen}
      backLabel={tabs[tab].title} onGenerate={onGenerate} />}
  </>
}
