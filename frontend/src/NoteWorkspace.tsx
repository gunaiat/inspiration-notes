import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { notesApi, type Note, type NoteInput, type VideoSource } from './notesApi'
import { confirmNoteDeletion, deleteSavedNote } from './library'
import { appendAnswer, type ChatInput, type Turn } from './chatApi'
import type { Passage } from './knowledgeApi'
import QuoteActions from './QuoteActions'
import { useAnnotations } from './AnnotationTools'
import type { SavedReview } from './AiReviewDialog'
import './noteChat.css'
import './editTools.css'

const NoteReader = lazy(() => import('./NoteReader'))
const ReadingPane = lazy(() => import('./ReadingPane'))
const AiReviewDialog = lazy(() => import('./AiReviewDialog'))
const ExportDialog = lazy(() => import('./ExportDialog'))
const NoteChat = lazy(() => import('./NoteChat'))
const VersionDialog = lazy(() => import('./VersionDialog'))
const AiEditDialog = lazy(() => import('./AiEditDialog'))
type TextRange = { start: number; end: number }

interface Props {
  initialAnnotationId?: string
  initialPassage?: Passage
  onStudy?: (tab: 'practice' | 'cards', noteId: string) => void
  backLabel?: string
  showVersions?: boolean
  accountEmail: string
  initial: Note | NoteInput
  onBlockChange: (dirty: boolean, busy: boolean) => void
  onClose: () => void
  onSaved: (note: Note) => void
  onDeleted: (id: string) => void
  onGenerate: (url: string, templateId?: string, sourceNoteId?: string) => void
}

interface Visit { note: Note; trail: string[]; passage?: Passage; returning?: boolean }
interface ReaderProps extends Props {
  previous?: string
  returning?: boolean
  onVisit: (from: string, note: Note, passage?: Passage, returning?: boolean) => void
}

export default function NoteWorkspace(props: Props) {
  // Keep only ids in the trail. Reopen from the server so edits, unlinks and
  // deletion in another tab are respected on every hop, including Back.
  const [visit, setVisit] = useState<Visit>()
  const trail = visit?.trail ?? []
  const previous = trail.at(-1)
  return <Reader key={visit?.note.id ?? 'initial'} {...props}
    initial={visit?.note ?? props.initial} previous={previous} returning={visit?.returning}
    initialPassage={visit ? visit.passage : props.initialPassage}
    initialAnnotationId={visit ? undefined : props.initialAnnotationId}
    showVersions={!visit && props.showVersions}
    onSaved={note => { if (!previous) props.onSaved(note) }}
    onVisit={(from, note, passage, returning) => {
      const index = trail.indexOf(note.id)
      setVisit({ note, passage, returning, trail: index < 0 ? [...trail, from] : trail.slice(0, index) })
    }} />
}

function Reader({ accountEmail, initial, onBlockChange, onClose, onSaved, onDeleted, onGenerate,
  showVersions, backLabel = '我的笔记', initialAnnotationId, onStudy, initialPassage, previous, returning, onVisit }: ReaderProps) {
  const scroller = useRef<HTMLDivElement>(null)
  const back = useRef<HTMLButtonElement>(null)
  const [saved, setSaved] = useState<Note | null>('id' in initial ? initial : null)
  const [reading, setReading] = useState(!!saved)
  const [draft, setDraft] = useState<NoteInput>({ title: initial.title, content: initial.content })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [returnError, setReturnError] = useState('')
  const [start, setStart] = useState<Passage | 'related' | undefined>(returning ? 'related' : initialPassage)
  const [source, setSource] = useState<VideoSource | null>()
  const [sourceError, setSourceError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [chat, setChat] = useState<{ open: boolean; suggestion?: ChatInput }>()
  const [answering, setAnswering] = useState(false)
  const [versions, setVersions] = useState(!!showVersions)
  const [exporting, setExporting] = useState(false)
  const [reviewing, setReviewing] = useState(false)
  const [report, setReport] = useState<SavedReview>()
  const [mapBusy, setMapBusy] = useState(false)
  const [editing, setEditing] = useState<TextRange>()
  const [focusRange, setFocusRange] = useState<TextRange>()
  const [selected, setSelected] = useState(0)
  const [undo, setUndo] = useState<string>()
  const editor = useRef<HTMLTextAreaElement>(null)
  const toggle = useRef<HTMLButtonElement>(null)
  const noteId = saved?.id
  const model = saved ? saved.model : initial.model
  const dirty = draft.title !== (saved?.title ?? '') || draft.content !== (saved?.content ?? '')
  const annotations = useAnnotations(accountEmail, reading && !dirty ? saved : null, initialAnnotationId)
  const blocked = busy || answering || versions || !!editing || !!annotations.dialog || exporting || reviewing || mapBusy

  function locate(range: TextRange) {
    setChat(undefined)
    setStart(undefined)
    setReading(false)
    setFocusRange(range)
  }

  function applyEdit(content: string, range: TextRange) {
    setEditing(undefined)
    setReviewing(false)
    setVersions(false)
    setUndo(draft.content)
    setDraft({ ...draft, content })
    setError('')
    locate(range)
  }

  function acceptSaved(note: Note) {
    setStart(undefined)
    setReport(undefined)
    setSaved(note)
    setDraft({ title: note.title, content: note.content })
    setUndo(undefined)
    setSelected(0)
    onSaved(note)
  }

  function hideChat() {
    setChat({ open: false })
    toggle.current?.focus()
  }

  async function addAnswer(turn: Turn) {
    if (!saved || dirty || blocked) throw new Error('请先保存当前修改，再添加回答。')
    const content = appendAnswer(saved.content, turn)
    if (content === saved.content) return
    setBusy(true)
    try {
      const note = await notesApi.update(accountEmail, saved.id, { title: saved.title, content }, saved.updated_at)
      acceptSaved(note)
    } finally { setBusy(false) }
  }

  useEffect(() => {
    if (!noteId) return
    const controller = new AbortController()
    setSourceError('')
    notesApi.source(accountEmail, noteId, controller.signal)
      .then((data) => { if (!controller.signal.aborted) setSource(data) })
      .catch(() => {
        if (controller.signal.aborted) return
        setSource(null)
        setSourceError('无法加载视频信息，仍可阅读笔记。')
      })
    return () => controller.abort()
  }, [accountEmail, noteId, attempt])

  useLayoutEffect(() => {
    const element = scroller.current
    if (!reading && element) element.scrollTop = 0
    const focus = reading ? back.current : element?.querySelector('input')
    focus?.focus({ preventScroll: true })
  }, [reading])

  useLayoutEffect(() => {
    const field = editor.current
    if (!field || !focusRange) return
    const offset = (index: number) => draft.content.slice(0, index).replace(/\r\n/g, '\n').length
    field.setSelectionRange(offset(focusRange.start), offset(focusRange.end))
    field.focus()
    setSelected(field.selectionEnd - field.selectionStart)
    setFocusRange(undefined)
  }, [focusRange, draft.content])

  useEffect(() => {
    onBlockChange(dirty, blocked)
    return () => onBlockChange(false, false)
  }, [dirty, blocked, onBlockChange])

  useEffect(() => {
    if (!dirty && !blocked) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty, blocked])

  async function close(exit = false) {
    if (blocked || (dirty && !window.confirm('当前笔记有未保存的修改，确定放弃吗？'))) return
    if (exit || !previous || !noteId) return onClose()
    setBusy(true)
    try {
      onVisit(noteId, await notesApi.get(accountEmail, previous), undefined, true)
    } catch (err) {
      setReturnError(err instanceof Error ? err.message : '暂时无法返回上篇笔记。')
      setBusy(false)
    }
  }

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing || versions || editing
        || reviewing || exporting || mapBusy || document.fullscreenElement) return
      if (chat?.open) hideChat()
      else close()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  })

  async function save() {
    if (busy) return
    const input = { title: draft.title.trim(), content: draft.content }
    if (!input.title) { setError('请输入笔记标题。'); return }
    setBusy(true)
    setError('')
    try {
      const note = saved
        ? await notesApi.update(accountEmail, saved.id, input, saved.updated_at)
        : await notesApi.create(accountEmail, { ...input, model: initial.model ?? undefined })
      acceptSaved(note)
      setReading(true)
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存笔记失败，请重试。')
    } finally { setBusy(false) }
  }

  async function remove() {
    if (!saved || busy || !confirmNoteDeletion(saved, dirty)) return
    setBusy(true)
    setError('')
    try {
      await deleteSavedNote(accountEmail, saved)
      onDeleted(saved.id)
    } catch (err) {
      setError(err instanceof Error ? err.message : '删除笔记失败，请重试。')
    } finally { setBusy(false) }
  }

  const destination = previous ? '上篇笔记' : backLabel
  return <section className="note-workspace" aria-label={reading ? '笔记预览' : '笔记编辑器'} data-linked={!!previous}>
    <header className="note-toolbar">
      <button ref={back} type="button" className="text-button note-back" onClick={() => void close()} disabled={blocked} aria-label={'返回' + destination}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><path d="M21 12H3m7-7-7 7 7 7" /></svg>
        <span>{destination}</span>
      </button>
      <span role="status">{busy ? '处理中…' : dirty ? '未保存' : saved ? '已保存' : '新笔记'}</span>
      <div className="note-tools">
        {onStudy && reading && saved && <select aria-label="复习这篇笔记" className="note-secondary mark-study"
          disabled={blocked || dirty} value="" onChange={event => {
            if (!blocked && !dirty) onStudy(event.target.value === 'cards' ? 'cards' : 'practice', saved.id)
          }}>
          <option value="" disabled>复习</option>
          <option value="practice">智能练习</option>
          <option value="cards">记忆卡片</option>
        </select>}
        {saved && <button type="button" className="note-secondary version-button" aria-label="版本管理" disabled={blocked || dirty}
          title={dirty ? '请先保存修改，再查看版本' : '对比同视频笔记或恢复编辑历史'} onClick={() => setVersions(true)}>
          <svg width="16" height="16" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.7" fill="none" aria-hidden="true">
            <path d="M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v5l4 2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>版本<span>管理</span>
        </button>}
        {reading && saved && <button type="button" ref={toggle} aria-expanded={!!chat?.open}
          className="note-secondary chat-toggle" disabled={dirty} title={dirty ? '请先保存修改，再使用 AI 问答' : '针对已保存的笔记提问'}
          onClick={() => setChat({ open: !chat?.open })}>
          <svg width="16" height="16" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.7" fill="none" strokeLinejoin="round" aria-hidden="true">
            <path d="M17 2l1.5 4.5L23 8l-4.5 1.5L17 14l-1.5-4.5L11 8l4.5-1.5L17 2Z"/><path d="M10 4H6a3 3 0 0 0-3 3v14l5-3h9a3 3 0 0 0 3-3"/>
          </svg>
          {answering && !chat?.open ? '回答中…' : 'AI 问答'}
        </button>}
        <button className="note-secondary note-export" onClick={() => setExporting(true)} disabled={busy}
          aria-haspopup="dialog" title="导出 PDF、Word、Markdown 或 HTML">
          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
            <path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/>
          </svg>导出</button>
        {!reading && <button className="note-secondary" disabled={busy} onClick={() => setReading(true)}>预览</button>}
        {reading ? <button className="note-primary" disabled={blocked} onClick={() => { setChat(undefined); setSelected(0); setStart(undefined); setReading(false) }}>编辑笔记</button>
          : <button className="note-primary" disabled={busy} onClick={save}>保存笔记</button>}
      </div>
    </header>
    {returnError && <p role="alert" className="note-error note-message">{returnError}
      <button disabled={blocked} onClick={() => void close(true)}>返回{backLabel}</button></p>}
    <div className="note-content-area">
    <div className="reading-surface">
    {reading && saved && source !== undefined && !sourceError ? <Suspense fallback={<p className="notes-empty" role="status">正在打开笔记…</p>}>
      <ReadingPane note={saved} draft={dirty ? draft : undefined} source={source} account={accountEmail} onSource={setSource}
        start={start} onPending={setBusy} onFollow={(note, passage) => onVisit(saved.id, note, passage)}
        blocked={blocked} onLocate={locate} marks={annotations.marks} onMapBusy={setMapBusy} onReview={() => setReviewing(true)}
        onGenerate={video => {
          if (dirty && !window.confirm('当前笔记有未保存的修改，确定放弃并前往工作台吗？')) return
          onGenerate(video.url, video.template_id || undefined, video.transcript ? saved.id : undefined)
        }} />
    </Suspense> : <div className="note-scroll" ref={scroller}>
      <div className={reading ? 'note-sheet' : 'note-sheet editing'}>
        {error && <div className="note-message note-error" role="alert">{error}</div>}
        {sourceError && reading && <p className="note-message note-error" role="alert">{sourceError}
          <button onClick={() => setAttempt((n) => n + 1)}>重试</button></p>}
        {reading ? <Suspense fallback={<p role="status">正在打开笔记…</p>}>
          {noteId && source === undefined ? <p className="notes-empty" role="status">正在打开笔记…</p>
            : <NoteReader noteId={noteId} model={model} title={draft.title || '未命名笔记'} content={draft.content}
              marks={annotations.marks} />}
        </Suspense> : <section className="note-editor" aria-label="编辑笔记">
          <label htmlFor="note-title">标题 <span>{draft.title.length} / 200</span></label>
          <input id="note-title" value={draft.title} maxLength={200} disabled={busy} placeholder="给笔记起个名字"
            onChange={(event) => { setDraft({ ...draft, title: event.target.value }); setError('') }} />
          <div className="draft-tools">
            <label htmlFor="note-content">正文 <span>Markdown · {draft.content.length.toLocaleString('zh-CN')} / 1,000,000</span></label>
            <div>
              {undo !== undefined && <button type="button" className="text-button" disabled={blocked} onClick={() => {
                setDraft({ ...draft, content: undo }); setUndo(undefined); setSelected(0); editor.current?.focus()
              }}>撤销上次应用</button>}
              <button type="button" disabled={blocked || !draft.content.trim()} className="edit-trigger"
                onMouseDown={event => event.preventDefault()}
                onClick={() => {
                  const field = editor.current
                  if (field) setEditing({ start: field.selectionStart, end: field.selectionEnd })
                }}>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" aria-hidden="true">
                  <path d="m10 3 2.3 6.7L19 12l-6.7 2.3L10 21l-2.3-6.7L1 12l6.7-2.3L10 3ZM20 1v6m-3-3h6"/>
                </svg>AI 编辑{selected > 0 && <span> · {selected.toLocaleString('zh-CN')} 字</span>}
              </button>
            </div>
          </div>
          <textarea id="note-content" ref={editor} value={draft.content} maxLength={1000000} disabled={busy} placeholder="从一个想法开始…"
            onSelect={({ currentTarget: field }) => setSelected(field.selectionEnd - field.selectionStart)}
            onChange={(event) => { setDraft({ ...draft, content: event.target.value }); setUndo(undefined); setError('') }} />
          <p className="draft-hint">选中文字或在「AI 编辑」中指定章节。修改只会写入草稿，保存后可在「版本管理」中恢复旧版。</p>
          {saved && <button className="note-delete" disabled={busy} onClick={remove}>删除笔记</button>}
        </section>}
      </div>
    </div>}
    </div>
    {annotations.dialog}
    {reading && saved && !dirty && !blocked && <QuoteActions content={draft.content} onEdit={setEditing} onAnnotate={annotations.create}
      onSelect={suggestion => setChat({ open: true, suggestion })} />}
    {reading && saved && chat && <Suspense fallback={<p className="notes-empty" role="status">加载问答…</p>}>
      <NoteChat account={accountEmail} note={saved} source={source} open={chat.open} suggestion={chat.suggestion}
        onHide={hideChat} onPending={setAnswering} onAdd={addAnswer} saving={busy} />
    </Suspense>}
    </div>
    <Suspense fallback={<p className="notes-empty" role="status">正在加载工具…</p>}>
      {exporting && <ExportDialog account={accountEmail} notes={[saved ? { ...saved, ...draft } : draft]}
        onClose={() => setExporting(false)} />}
      {reviewing && saved && source && <AiReviewDialog account={accountEmail} note={saved} source={source}
        report={report && report.updatedAt === saved.updated_at && report.sourceVersion === source.version ? report : undefined}
        onReport={setReport} onClose={() => setReviewing(false)} onApply={applyEdit} />}
      {editing && <AiEditDialog account={accountEmail} note={saved} draft={{ ...draft, content: draft.content.replace(/\r\n?/g, '\n') }} selection={editing}
        sourceVersion={source?.version} hasSource={!!source?.transcript} onClose={() => setEditing(undefined)} onApply={applyEdit} />}
      {versions && saved && <VersionDialog account={accountEmail} note={saved} onClose={() => setVersions(false)}
        onMerge={applyEdit} onRestore={note => {
          acceptSaved(note)
          setChat(undefined)
          setVersions(false)
          setReading(true)
          setAttempt(n => n + 1)
        }} />}
    </Suspense>
  </section>
}
