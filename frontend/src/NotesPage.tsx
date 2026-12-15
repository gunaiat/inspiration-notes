import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { notesApi, type Note, type NoteInput } from './notesApi'
import { confirmResume, isRunning, taskMetrics, tasksApi, taskStatusNames, type Task } from './tasksApi'
import { buildLibrary, confirmNoteDeletion, deleteSavedNote, filterLibrary, formatDate, noteExcerpt, type LibraryFilter } from './library'
import NoteWorkspace from './NoteWorkspace'
import NoteTitle from './NoteTitle'
import './library.css'

const message = (error: unknown) => error instanceof Error ? error.message : '操作失败，请稍后重试。'

interface NotesPageProps {
  onBlockChange: (dirty: boolean, busy: boolean) => void
  accountEmail: string
  opened?: Note | NoteInput
  setOpened: (note?: Note | NoteInput) => void
  initialNoteId?: string
  history?: boolean
  onGenerate: (url: string, templateId?: string, sourceNoteId?: string) => void
}

const filters = { all: '全部', notes: '笔记', tasks: '任务记录', active: '进行中' } as const

export default function NotesPage({ onBlockChange, accountEmail, opened, setOpened, initialNoteId, history, onGenerate }: NotesPageProps) {
  const requested = useRef(initialNoteId)
  const returnScroll = useRef(0)
  const [notes, setNotes] = useState<Note[]>([])
  const [tasks, setTasks] = useState<Task[]>([])
  const [filter, setFilter] = useState<LibraryFilter>(history ? 'tasks' : 'all')
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [loadVersion, setLoadVersion] = useState(0)
  const [legacyCount, setLegacyCount] = useState<number | null>(null)
  const [legacyError, setLegacyError] = useState('')
  const entries = useMemo(() => buildLibrary(notes, tasks), [notes, tasks])
  const visible = useMemo(() => filterLibrary(entries, filter, query), [entries, filter, query])
  const counts = { all: entries.length, notes: notes.length, tasks: tasks.length, active: tasks.filter(isRunning).length }

  useEffect(() => {
    // Pause list requests while editing or mutating. Refresh on return, including changes in other tabs.
    if (busy || opened) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number | undefined
    let linked: Set<string> | undefined
    async function load() {
      const failures: string[] = []
      const jobs = await tasksApi.list(accountEmail, signal).catch((err: unknown) => {
        failures.push(message(err))
        return null
      })
      if (signal.aborted) return
      // Poll only task metadata until a task produces a new note.
      if (!linked || jobs?.some(({ note_id }) => note_id && !linked?.has(note_id))) {
        try {
          const items = await notesApi.list(accountEmail, signal)
          if (signal.aborted) return
          linked = new Set(items.map((item) => item.id))
          setNotes(items)
          if (requested.current) {
            const note = items.find((item) => item.id === requested.current)
            requested.current = undefined
            if (note) setOpened(note)
            else setError('这篇笔记已被删除。')
          }
        } catch (err) { failures.push(message(err)) }
      }
      if (signal.aborted) return
      // A note may be deleted in another tab between the two requests.
      if (jobs) setTasks(jobs.filter((task) => !linked || !task.note_id || linked.has(task.note_id)))
      setLoadError(failures.join(' '))
      setLoading(false)
      if (jobs?.some(isRunning)) timer = window.setTimeout(load, 2500)
    }
    const recheck = () => setLoadVersion((version) => version + 1)
    window.addEventListener('focus', recheck)
    void load()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      window.removeEventListener('focus', recheck)
    }
  }, [accountEmail, busy, opened, loadVersion, setOpened])

  useEffect(() => {
    const controller = new AbortController()
    notesApi.legacyCount(accountEmail, controller.signal)
      .then((result) => { setLegacyCount(result.count); setLegacyError('') })
      .catch((err: unknown) => { if (!controller.signal.aborted) { setLegacyCount(null); setLegacyError(message(err)) } })
    return () => controller.abort()
  }, [accountEmail, loadVersion])

  useEffect(() => {
    if (opened) return
    onBlockChange(false, busy)
    return () => onBlockChange(false, false)
  }, [busy, opened, onBlockChange])

  function refresh() {
    setLoading(true)
    setError('')
    setNotice('')
    setLoadVersion((n) => n + 1)
  }

  function onDeleted(id: string) {
    setNotes((items) => items.filter((item) => item.id !== id))
    setTasks((items) => items.filter((item) => item.note_id !== id))
    if (opened) setOpened()
    setNotice('笔记已永久删除。')
  }

  async function removeNote(note: Note) {
    if (busy || !confirmNoteDeletion(note)) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await deleteSavedNote(accountEmail, note)
      onDeleted(note.id)
    } catch (err) { setError(message(err)) }
    finally { setBusy(false) }
  }

  async function changeTask(task: Task, resume = false) {
    const cancel = isRunning(task)
    if (resume) {
      if (!confirmResume()) return
    } else if (!window.confirm(cancel ? '确定取消这次生成吗？已处理的部分仍可能产生费用。'
      : task.resumable ? '删除这条任务记录后，已保存的进度也会删除，无法继续。确定删除吗？' : '确定删除这条任务记录吗？')) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      if (cancel || resume) {
        const updated = await (resume ? tasksApi.resume : tasksApi.cancel)(accountEmail, task.id)
        setTasks((items) => items.map((item) => item.id === updated.id ? updated : item))
        setNotice(resume ? '正在从上次保存的进度继续。' : '任务' + taskStatusNames[updated.status] + '。')
      } else {
        await tasksApi.remove(accountEmail, task.id)
        setTasks((items) => items.filter((item) => item.id !== task.id))
        setNotice('任务记录已删除。')
      }
    } catch (err) { setError(message(err)) }
    finally { setBusy(false) }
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

  useLayoutEffect(() => {
    if (!opened) window.scrollTo(0, returnScroll.current)
  }, [opened])

  function open(note: Note | NoteInput) {
    setNotice('')
    setError('')
    returnScroll.current = window.scrollY
    setOpened(note)
  }

  async function regenerate(task: Task) {
    if (!task.note_id) return onGenerate(task.url, task.template_id)
    setBusy(true)
    setError('')
    try {
      const source = await notesApi.source(accountEmail, task.note_id)
      onGenerate(task.url, task.template_id, source?.transcript && source.url === task.url ? task.note_id : undefined)
    } catch (err) { setError(message(err)) }
    finally { setBusy(false) }
  }

  if (opened) return <NoteWorkspace initial={opened} accountEmail={accountEmail} onBlockChange={onBlockChange}
    onGenerate={onGenerate}
    onClose={() => setOpened()}
    onSaved={(note) => {
      setNotes((items) => [note, ...items.filter((item) => item.id !== note.id)])
      if (!('id' in opened)) { setFilter('all'); setQuery('') }
    }}
    onDeleted={onDeleted} />

  const disabled = busy || loading
  return <>
    <div className="heading-row library-heading">
      <div>
        <p className="eyebrow">YOUR LIBRARY <span>✳</span></p>
        <h1>我的笔记</h1>
        <p className="subtitle">查看笔记、跟踪生成进度，或用同一视频重新生成。</p>
      </div>
      <div>
        <button className="note-secondary" disabled={disabled} onClick={() => open({ title: '', content: '' })}>＋ 新建笔记</button>
        <button className="note-primary" disabled={busy} onClick={() => onGenerate('')}>新建视频笔记</button>
      </div>
    </div>
    {!!legacyCount && <div className="legacy-banner"><span>发现 {legacyCount} 篇旧版本本地笔记，尚未分配给账号。</span>
      <button className="note-secondary" disabled={disabled} onClick={importLegacy}>导入到当前账号</button></div>}
    {(loadError || legacyError || error) && <div className="note-message note-error" role="alert">{loadError || legacyError || error}
      <button disabled={disabled} onClick={refresh}>重试</button></div>}
    {notice && <p className="note-message note-success" role="status">{notice}</p>}
    <section className="library" aria-label="笔记与任务">
      <div className="library-toolbar">
        <div className="library-filters" role="group" aria-label="筛选笔记与任务">
          {(Object.keys(filters) as LibraryFilter[]).map((key) => <button key={key}
            aria-pressed={filter === key} onClick={() => setFilter(key)}>
            {filters[key]} <span>{counts[key]}</span>
          </button>)}
        </div>
        <input type="search" aria-label="搜索笔记与任务" placeholder="搜索标题、正文、模型或链接"
          value={query} onChange={(event) => setQuery(event.target.value)} />
        <button className="text-button" disabled={disabled} onClick={refresh}>刷新列表</button>
      </div>
      {counts.active > 0 && !loadError && <p className="library-progress" role="status">正在自动刷新生成进度</p>}
      {loading ? <p className="notes-empty" role="status">正在加载…</p>
        : !visible.length && !loadError && <p className="notes-empty">
          {query.trim() ? '未找到匹配的笔记或任务。' : filter === 'active' ? '暂无进行中的任务。'
            : filter === 'tasks' ? '还没有任务记录。' : '还没有笔记，试试新建笔记或从视频生成。'}
        </p>}
      <ul className="library-list">
        {visible.map(({ id, note, task, time, title }) => {
          const running = task && isRunning(task)
          return <li key={id} data-status={task?.status}>
            <div className="library-info">
              <div className="library-meta">
                <span>{task ? taskStatusNames[task.status] : '笔记'}</span>
                {task?.note_type && <strong>{task.note_type}</strong>}
                <time dateTime={time}>{formatDate(time)}</time>
              </div>
              <NoteTitle model={note?.model ?? task?.model}>
                {note ? <button disabled={disabled} onClick={() => open(note)}>{title}</button> : title}
              </NoteTitle>
              {note ? <p>{noteExcerpt(note.content) || '空白笔记'}</p> : task?.message && <p className="library-message">{task.message}</p>}
              {task?.title && <p title={task.url}>{task.url}</p>}
              {note && task?.message === '已复用系统缓存，笔记已保存' && <p className="library-message">{task.message}</p>}
              {task && taskMetrics(task) && <p className="library-message">{taskMetrics(task)}</p>}
            </div>
            <div className="library-actions">
              {note && <button className="note-primary" disabled={disabled} onClick={() => open(note)}>打开笔记</button>}
              {task && <>
                {task.resumable && !running && <button className="note-primary" disabled={disabled || counts.active > 0}
                  onClick={() => changeTask(task, true)}>继续生成</button>}
                {!running && <button className={note || task.resumable ? 'note-secondary' : 'note-primary'} disabled={disabled}
                  onClick={() => regenerate(task)}>
                  {task.status === 'awaiting_integration' ? '选择笔记类型' : '重新生成'}
                </button>}
              </>}
              {note ? <button className="note-delete" disabled={disabled} onClick={() => removeNote(note)}>删除笔记</button>
                : task && !task.note_id && <button className="note-delete" disabled={disabled} onClick={() => changeTask(task)}>
                  {running ? '取消任务' : '删除记录'}
                </button>}
            </div>
          </li>
        })}
      </ul>
    </section>
  </>
}
