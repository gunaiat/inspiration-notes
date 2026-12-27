import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { notesApi, type Note, type NoteInput, type VideoSource } from './notesApi'
import { confirmNoteDeletion, deleteSavedNote } from './library'
import { appendAnswer, type ChatInput, type Turn } from './chatApi'
import QuoteActions from './QuoteActions'
import './noteChat.css'

const NoteReader = lazy(() => import('./NoteReader'))
const VideoReader = lazy(() => import('./VideoReader'))
const NoteChat = lazy(() => import('./NoteChat'))

interface Props {
  backLabel?: string
  accountEmail: string
  initial: Note | NoteInput
  onBlockChange: (dirty: boolean, busy: boolean) => void
  onClose: () => void
  onSaved: (note: Note) => void
  onDeleted: (id: string) => void
  onGenerate: (url: string, templateId?: string, sourceNoteId?: string) => void
}

export default function NoteWorkspace({ accountEmail, initial, onBlockChange, onClose, onSaved, onDeleted, onGenerate, backLabel = '我的笔记' }: Props) {
  const scroller = useRef<HTMLDivElement>(null)
  const back = useRef<HTMLButtonElement>(null)
  const [saved, setSaved] = useState<Note | null>('id' in initial ? initial : null)
  const [reading, setReading] = useState(!!saved)
  const [draft, setDraft] = useState<NoteInput>({ title: initial.title, content: initial.content })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [source, setSource] = useState<VideoSource | null>()
  const [sourceError, setSourceError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [chat, setChat] = useState<{ open: boolean; suggestion?: ChatInput }>()
  const [answering, setAnswering] = useState(false)
  const toggle = useRef<HTMLButtonElement>(null)
  const noteId = saved?.id
  const model = saved ? saved.model : initial.model
  const dirty = draft.title !== (saved?.title ?? '') || draft.content !== (saved?.content ?? '')
  const blocked = busy || answering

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
      setSaved(note)
      setDraft({ title: note.title, content: note.content })
      onSaved(note)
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

  function close() {
    if (!blocked && (!dirty || window.confirm('当前笔记有未保存的修改，确定放弃吗？'))) onClose()
  }

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return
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
      setSaved(note)
      setDraft({ title: note.title, content: note.content })
      onSaved(note)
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

  const exportMarkdown = () => {
    const filename = draft.title.trim().replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').replace(/[. ]+$/g, '').slice(0, 100) || '未命名笔记'
    const url = URL.createObjectURL(new Blob([draft.content], { type: 'text/markdown;charset=utf-8' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `${filename}.md`
    link.click()
    URL.revokeObjectURL(url)
  }

  return <section className="note-workspace" aria-label={reading ? '笔记预览' : '笔记编辑器'}>
    <header className="note-toolbar">
      <button ref={back} type="button" className="text-button note-back" onClick={close} disabled={blocked} aria-label={'返回' + backLabel}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><path d="M21 12H3m7-7-7 7 7 7" /></svg>
        <span>{backLabel}</span>
      </button>
      <span role="status">{busy ? '处理中…' : dirty ? '未保存' : saved ? '已保存' : '新笔记'}</span>
      <div className="note-tools">
        {reading && saved && <button type="button" ref={toggle} aria-expanded={!!chat?.open}
          className="note-secondary chat-toggle" disabled={dirty} title={dirty ? '请先保存修改，再使用 AI 问答' : '针对已保存的笔记提问'}
          onClick={() => setChat({ open: !chat?.open })}>
          <svg width="16" height="16" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.7" fill="none" strokeLinejoin="round" aria-hidden="true">
            <path d="M17 2l1.5 4.5L23 8l-4.5 1.5L17 14l-1.5-4.5L11 8l4.5-1.5L17 2Z"/><path d="M10 4H6a3 3 0 0 0-3 3v14l5-3h9a3 3 0 0 0 3-3"/>
          </svg>
          {answering && !chat?.open ? '回答中…' : 'AI 问答'}
        </button>}
        <button className="note-secondary" onClick={exportMarkdown} disabled={busy}>导出<span> Markdown</span></button>
        {!reading && <button className="note-secondary" disabled={busy} onClick={() => setReading(true)}>预览</button>}
        {reading ? <button className="note-primary" disabled={blocked} onClick={() => { setChat(undefined); setReading(false) }}>编辑笔记</button>
          : <button className="note-primary" disabled={busy} onClick={save}>保存笔记</button>}
      </div>
    </header>
    <div className="note-content-area">
    <div className="reading-surface">
    {reading && source && noteId ? <Suspense fallback={<p className="notes-empty" role="status">正在打开笔记…</p>}>
      <VideoReader id={noteId} title={draft.title} content={draft.content} source={source} account={accountEmail} onSource={setSource}
        model={model} blocked={blocked}
        onGenerate={() => {
          if (dirty && !window.confirm('当前笔记有未保存的修改，确定放弃并前往工作台吗？')) return
          onGenerate(source.url, source.template_id || undefined, source.transcript ? noteId : undefined)
        }} />
    </Suspense> : <div className="note-scroll" ref={scroller}>
      <div className={reading ? 'note-sheet' : 'note-sheet editing'}>
        {error && <div className="note-message note-error" role="alert">{error}</div>}
        {sourceError && reading && <p className="note-message note-error" role="alert">{sourceError}
          <button onClick={() => setAttempt((n) => n + 1)}>重试</button></p>}
        {reading ? <Suspense fallback={<p role="status">正在打开笔记…</p>}>
          {noteId && source === undefined ? <p className="notes-empty" role="status">正在打开笔记…</p>
            : <NoteReader noteId={noteId} model={model} title={draft.title || '未命名笔记'} content={draft.content} />}
        </Suspense> : <section className="note-editor" aria-label="编辑笔记">
          <label htmlFor="note-title">标题 <span>{draft.title.length} / 200</span></label>
          <input id="note-title" value={draft.title} maxLength={200} disabled={busy} placeholder="给笔记起个名字"
            onChange={(event) => { setDraft({ ...draft, title: event.target.value }); setError('') }} />
          <label htmlFor="note-content">正文 <span>支持 Markdown · {draft.content.length.toLocaleString('zh-CN')} / 1,000,000</span></label>
          <textarea id="note-content" value={draft.content} maxLength={1000000} disabled={busy} placeholder="从一个想法开始…"
            onChange={(event) => { setDraft({ ...draft, content: event.target.value }); setError('') }} />
          {saved && <button className="note-delete" disabled={busy} onClick={remove}>删除笔记</button>}
        </section>}
      </div>
    </div>}
    </div>
    {reading && saved && !dirty && !blocked && <QuoteActions onSelect={suggestion => setChat({ open: true, suggestion })} />}
    {reading && saved && chat && <Suspense fallback={<p className="notes-empty" role="status">加载问答…</p>}>
      <NoteChat account={accountEmail} note={saved} source={source} open={chat.open} suggestion={chat.suggestion}
        onHide={hideChat} onPending={setAnswering} onAdd={addAnswer} saving={busy} />
    </Suspense>}
    </div>
  </section>
}
