import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { notesApi } from './notesApi'
import type { Note, NoteInput } from './notesApi'

const NoteReader = lazy(() => import('./NoteReader'))

type Draft = { id: string | null; updatedAt: string | null; title: string; content: string; original: NoteInput }
const blankDraft = (): Draft => ({ id: null, updatedAt: null, title: '', content: '', original: { title: '', content: '' } })
const draftFrom = (note: Note): Draft => ({ id: note.id, updatedAt: note.updated_at, title: note.title, content: note.content, original: { title: note.title, content: note.content } })
const isDirty = (draft: Draft | null) => !!draft && (draft.title !== draft.original.title || draft.content !== draft.original.content)
const message = (error: unknown) => error instanceof Error ? error.message : '操作失败，请稍后重试。'

function formatDate(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
}

interface NotesPageProps {
  onBlockChange: (dirty: boolean, busy: boolean) => void
  accountEmail: string
  initialDraft?: NoteInput
  initialNoteId?: string
}

export default function NotesPage({ onBlockChange, accountEmail, initialDraft, initialNoteId }: NotesPageProps) {
  const requested = useRef(initialNoteId)
  const [reading, setReading] = useState(false)
  const [notes, setNotes] = useState<Note[]>([])
  const [draft, setDraft] = useState<Draft | null>(() => initialDraft ? { ...blankDraft(), ...initialDraft } : null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState(initialDraft ? '已载入草稿，编辑后点击「保存笔记」即可保存到当前账号。' : '')
  const [loadVersion, setLoadVersion] = useState(0)
  const [legacyCount, setLegacyCount] = useState<number | null>(null)
  const [legacyError, setLegacyError] = useState('')
  const dirty = isDirty(draft)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    notesApi.list(accountEmail, controller.signal)
      .then((items) => {
        if (controller.signal.aborted) return
        setNotes(items)
        if (!requested.current) return
        const note = items.find((item) => item.id === requested.current)
        requested.current = undefined
        if (!note) { setError('这篇笔记已被删除。'); return }
        setDraft(draftFrom(note))
        setReading(true)
      })
      .catch((err: unknown) => { if (!controller.signal.aborted) setError(message(err)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    notesApi.legacyCount(accountEmail, controller.signal)
      .then((result) => { setLegacyCount(result.count); setLegacyError('') })
      .catch((err: unknown) => { if (!controller.signal.aborted) { setLegacyCount(null); setLegacyError(message(err)) } })
    return () => controller.abort()
  }, [accountEmail, loadVersion])

  useEffect(() => {
    onBlockChange(dirty, busy)
    return () => onBlockChange(false, false)
  }, [dirty, busy, onBlockChange])

  useEffect(() => {
    if (!dirty && !busy) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty, busy])

  const switchDraft = (next: Draft) => {
    if (busy || (dirty && !window.confirm('当前笔记有未保存的修改，确定放弃吗？'))) return
    setError('')
    setNotice('')
    setReading(!!next.id && next.content.startsWith('视频来源：<https://www.bilibili.com/'))
    setDraft(next)
  }

  const save = async () => {
    if (!draft || busy || loading) return
    const title = draft.title.trim()
    if (!title) { setError('请输入笔记标题。'); return }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const input = { title, content: draft.content }
      if (draft.id && !draft.updatedAt) throw new Error('无法确认笔记版本，请复制内容后刷新页面。')
      const saved = draft.id ? await notesApi.update(accountEmail, draft.id, input, draft.updatedAt!) : await notesApi.create(accountEmail, input)
      setNotes((current) => [saved, ...current.filter((item) => item.id !== saved.id)])
      setDraft(draftFrom(saved))
      setNotice('笔记已保存。')
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }

  const remove = async () => {
    if (!draft?.id || busy) return
    if (!window.confirm(dirty ? '确定删除这篇笔记吗？未保存的修改也会丢失。' : '确定删除这篇笔记吗？此操作无法撤销。')) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      if (!draft.updatedAt) throw new Error('无法确认笔记版本，请复制内容后刷新页面。')
      await notesApi.remove(accountEmail, draft.id, draft.updatedAt)
      setNotes((current) => current.filter((item) => item.id !== draft.id))
      setDraft(null)
      setNotice('笔记已删除。')
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }

  const importLegacy = async () => {
    if (busy || !legacyCount) return
    if (!window.confirm(`确定将 ${legacyCount} 篇旧版本笔记导入账号 ${accountEmail} 吗？导入后这些笔记将归属于当前账号。`)) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const result = await notesApi.importLegacy(accountEmail)
      setNotice(`已导入 ${result.imported} 篇旧笔记。`)
      setLoadVersion((n) => n + 1)
    } catch (err) {
      setError(message(err))
    } finally { setBusy(false) }
  }

  const exportMarkdown = () => {
    if (!draft) return
    const filename = draft.title.trim().replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').replace(/[. ]+$/g, '').slice(0, 100) || '未命名笔记'
    const url = URL.createObjectURL(new Blob([draft.content], { type: 'text/markdown;charset=utf-8' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `${filename}.md`
    link.click()
    URL.revokeObjectURL(url)
  }

  return (
    <>
      <div className="heading-row">
        <div><p className="eyebrow">YOUR LIBRARY <span>✳</span></p><h1>我的笔记</h1><p className="subtitle">记录、整理，随时找回你的想法。</p></div>
        <button className="note-primary" disabled={busy || loading || !!error && !draft} onClick={() => switchDraft(blankDraft())}>＋ 新建笔记</button>
      </div>
      <p className="note-local-info">当前账号：{accountEmail}。笔记保存在本机。</p>
      {legacyCount !== null && legacyCount > 0 && <div className="legacy-banner"><span>发现 {legacyCount} 篇旧版本本地笔记，尚未分配给账号。</span><button className="note-secondary" disabled={busy || loading} onClick={importLegacy}>导入到当前账号</button></div>}
      {legacyError && <div className="note-message note-error" role="alert">无法检查旧版笔记：{legacyError}<button onClick={() => setLoadVersion((n) => n + 1)}>重试</button></div>}
      {error && <div className="note-message note-error" role="alert">{error}{!draft && <button onClick={() => setLoadVersion((n) => n + 1)}>重试</button>}</div>}
      {notice && <p className="note-message note-success" role="status">{notice}</p>}
      <div className={reading && draft ? 'notes-layout reading' : 'notes-layout'}>
        <section className="notes-list-panel" aria-label="笔记列表">
          <div className="notes-list-heading"><h2>全部笔记</h2><span>{loading ? '加载中' : `${notes.length} 篇`}</span></div>
          {loading ? <p className="notes-empty">正在加载笔记…</p> : notes.length === 0 ? <p className="notes-empty">还没有笔记，点击右上角开始记录。</p> : (
            <ul className="notes-list">{notes.map((note) => (
              <li key={note.id}><button className={draft?.id === note.id ? 'note-list-item selected' : 'note-list-item'} disabled={busy} onClick={() => { if (draft?.id !== note.id) switchDraft(draftFrom(note)) }}>
                <strong>{note.title}</strong><span>{note.content.replace(/^视频来源：<[^>]+>\s*/, '').trim().slice(0, 48) || '空白笔记'}</span><time dateTime={note.updated_at}>{formatDate(note.updated_at)}</time>
              </button></li>
            ))}</ul>
          )}
        </section>
        <section className="note-editor" aria-label="笔记编辑器">
          {draft && reading ? <>
            <div className="note-editor-heading">
              <span className="note-save-state">{dirty ? '未保存' : '已保存'}</span>
              <div className="reader-actions">
                <button className="note-secondary" onClick={exportMarkdown}>导出 Markdown</button>
                <button className="note-primary" onClick={() => setReading(false)}>编辑笔记</button>
              </div>
            </div>
            <Suspense fallback={<p role="status">正在打开笔记…</p>}>
              <NoteReader title={draft.title} content={draft.content} />
            </Suspense>
          </> : draft ? <>
            <div className="note-editor-heading"><div><p className="eyebrow">{draft.id ? 'EDIT NOTE' : 'NEW NOTE'}</p><h2>{draft.id ? '编辑笔记' : '新建笔记'}</h2></div>
              {draft.id && <button className="text-button" disabled={busy} onClick={() => setReading(true)}>阅读模式</button>}
              <span className="note-save-state">{busy ? '处理中…' : dirty ? '未保存' : draft.id ? '已保存' : '新笔记'}</span></div>
            <label htmlFor="note-title">标题 <span>{draft.title.length} / 200</span></label>
            <input id="note-title" autoFocus={!!initialDraft} value={draft.title} maxLength={200} disabled={busy} placeholder="给笔记起个名字" onChange={(event) => { setDraft({ ...draft, title: event.target.value }); setNotice('') }} />
            <label htmlFor="note-content">正文 <span>支持 Markdown · {draft.content.length.toLocaleString('zh-CN')} / 1,000,000</span></label>
            <textarea id="note-content" value={draft.content} maxLength={1000000} disabled={busy} placeholder="从一个想法开始…" onChange={(event) => { setDraft({ ...draft, content: event.target.value }); setNotice('') }} />
            <div className="note-editor-actions"><div><button className="note-primary" disabled={busy || loading} onClick={save}>{busy ? '处理中…' : '保存笔记'}</button><button className="note-secondary" disabled={busy} onClick={exportMarkdown}>导出 Markdown</button></div>{draft.id && <button className="note-delete" disabled={busy} onClick={remove}>删除笔记</button>}</div>
          </> : <div className="note-editor-empty"><div className="empty-icon">✳</div><h2>让想法有处安放</h2><p>选择一篇笔记，或新建一篇开始记录。</p></div>}
        </section>
      </div>
    </>
  )
}
