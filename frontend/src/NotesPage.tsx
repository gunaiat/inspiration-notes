import { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { notesApi, type Note, type NoteInput } from './notesApi'
import { isRunning, taskMetrics, tasksApi, taskStatusNames, type Task } from './tasksApi'
import { useResumeTask, TaskDetails } from './TaskProgress'
import { isLocalMedia, platformName } from './videoLink'
import { buildLibrary, confirmNoteDeletion, deleteSavedNote, filterLibrary, formatDate, groupVersions, noFilters, noteExcerpt,
  noteType, selectedNote, splitTags, type Criteria, type Entry, type LibraryFilter } from './library'
import { folderOptions, organizationApi, type Changes, type Folder, type Organization, type Selected } from './organizationApi'
import { LibraryEditor, LibraryIcon, LibraryOptions, type LibraryDialog } from './LibraryTools'
import { clearProgress } from './videoTimeline'
import { batchApi, pending } from './batchApi'
import { detailNames } from './noteReview'
import NoteWorkspace from './NoteWorkspace'
import NoteTitle from './NoteTitle'
import './library.css'
import './organization.css'

const ExportDialog = lazy(() => import('./ExportDialog'))
const message = (error: unknown) => error instanceof Error ? error.message : '操作失败，请稍后重试。'

interface NotesPageProps {
  onBlockChange: (dirty: boolean, busy: boolean) => void
  accountEmail: string
  opened?: Note | NoteInput
  setOpened: (note?: Note | NoteInput) => void
  initialNoteId?: string
  history?: boolean
  onGenerate: (url: string, templateId?: string, sourceNoteId?: string) => void
  onAsk: (scope: { folderId?: string; noteIds?: string[] }) => void
  onStudy: (tab: 'practice' | 'cards', ids: string[]) => void
}

const filters = { all: '全部', notes: '笔记', favorites: '收藏', tasks: '任务记录', active: '进行中', paused: '已暂停' } as const

export default function NotesPage({ onBlockChange, accountEmail, opened, setOpened, initialNoteId, history, onGenerate, onAsk, onStudy }: NotesPageProps) {
  const requested = useRef(initialNoteId)
  const returnScroll = useRef(0)
  const [notes, setNotes] = useState<Note[]>([])
  const [tasks, setTasks] = useState<Task[]>([])
  const { resumeTask, resumeDialog } = useResumeTask(accountEmail)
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
  const [org, setOrg] = useState<Organization>({ folders: [], items: [] })
  const [criteria, setCriteria] = useState<Criteria>(noFilters)
  const [advanced, setAdvanced] = useState(false)
  const [cards, setCards] = useState(false)
  const [batch, setBatch] = useState(false)
  const [checked, setChecked] = useState<Selected[]>([])
  const [expanded, setExpanded] = useState<string[]>([])
  const [compareId, setCompareId] = useState<string>()
  const [dialog, setDialog] = useState<LibraryDialog>()
  const [exporting, setExporting] = useState<{ notes: Note[]; selected: Selected[] }>()
  const entries = useMemo(() => buildLibrary(notes, tasks, org.items), [notes, tasks, org.items])
  const visible = useMemo(() => filterLibrary(entries, filter, query, criteria, org.folders), [entries, filter, query, criteria, org.folders])
  const groups = useMemo(() => groupVersions(visible, !batch && filter !== 'tasks'), [visible, batch, filter])
  const options = useMemo(() => folderOptions(org.folders), [org.folders])
  const paths = useMemo(() => new Map(options.map(folder => [folder.id, folder.path])), [options])
  const folder = org.folders.find(item => item.id === criteria.folder)
  const tags = useMemo(() => splitTags(org.items.flatMap(item => item.tags).join(',')).sort((a, b) => a.localeCompare(b)), [org.items])
  const selected = useMemo(() => {
    const ids = new Set(visible.map(row => row.note?.id))
    return checked.filter(item => ids.has(item.id))
  }, [checked, visible])
  const selectable = visible.filter(row => row.note)
  const criteriaCount = Object.values({ ...criteria, folder: '' }).filter(Boolean).length
  const counts = { all: entries.length, notes: notes.length, tasks: tasks.length, active: tasks.filter(isRunning).length,
    paused: tasks.filter(task => task.status === 'paused').length, favorites: entries.filter(row => row.meta?.favorite).length }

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
          const [items, data] = await Promise.all([
            notesApi.list(accountEmail, signal),
            organizationApi.list(accountEmail, signal).catch((err: unknown) => {
              failures.push('整理信息加载失败。' + message(err))
              return null
            }),
          ])
          if (signal.aborted) return
          linked = new Set(items.map((item) => item.id))
          setNotes(items)
          if (data) {
            setOrg(data)
            setCriteria(old => old.folder && old.folder !== 'unfiled' && !data.folders.some(item => item.id === old.folder)
              ? { ...old, folder: '' } : old)
          }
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
      else if (jobs) {
        // Between consecutive jobs there can be a queued batch but no running task yet.
        const batch = await batchApi.latest(accountEmail, signal).catch(() => null)
        if (!signal.aborted && batch && ((!batch.paused && pending(batch)) ||
            batch.items.some(item => item.note_id && linked && !linked.has(item.note_id)))) {
          timer = window.setTimeout(load, 2500)
        }
      }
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
    onBlockChange(false, busy || !!exporting)
    return () => onBlockChange(false, false)
  }, [busy, opened, onBlockChange, exporting])

  function refresh() {
    setChecked([])
    setLoading(true)
    setError('')
    setNotice('')
    setLoadVersion((n) => n + 1)
  }

  function onDeleted(id: string) {
    setChecked(items => items.filter(item => item.id !== id))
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
    if (!resume && !window.confirm(cancel ? '确定取消这次生成吗？已处理的部分仍可能产生费用。'
      : task.resumable ? '删除这条任务记录后，已保存的进度也会删除，无法继续。确定删除吗？' : '确定删除这条任务记录吗？')) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      if (cancel || resume) {
        const updated = resume ? await resumeTask(task) : await tasksApi.cancel(accountEmail, task.id)
        if (!updated) return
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

  function open(note: Note | NoteInput, compare = false) {
    setCompareId(compare && 'id' in note ? note.id : undefined)
    setNotice('')
    setError('')
    returnScroll.current = window.scrollY
    setOpened(note)
  }

  function changeFilters(next: Criteria) {
    setChecked([])
    setCriteria(next)
  }

  async function mutate(action: () => Promise<void>, success: string) {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await action()
      setChecked([])
      setNotice(success)
    } finally { setBusy(false) }
  }

  function organize(items: Selected[], changes: Changes) {
    return mutate(async () => {
      await organizationApi.change(accountEmail, items, changes)
      // A second click on a different flag must use the new revision.
      try { setOrg(await organizationApi.list(accountEmail)) } catch {
        setLoadError('笔记已更新。请重新加载整理信息后再操作。')
      }
    }, '笔记已更新。')
  }

  function saveFolder(name: string, parent: string | null, current?: Folder) {
    return mutate(async () => {
      const saved = await organizationApi.saveFolder(accountEmail, name, parent, current)
      setOrg(data => ({ ...data, folders: [...data.folders.filter(item => item.id !== saved.id), saved] }))
    }, current ? '文件夹已更新。' : '已创建文件夹「' + name + '」。')
  }

  function removeFolder(current: Folder) {
    return mutate(async () => {
      await organizationApi.removeFolder(accountEmail, current)
      changeFilters({ ...criteria, folder: current.parent_id ?? '' })
    }, '已删除文件夹，笔记已保留。')
  }

  async function deleteSelected() {
    const titles = selectable.filter(row => selected.some(item => item.id === row.note?.id)).map(row => row.title)
    if (!selected.length || !window.confirm('永久删除所选的 ' + selected.length + ' 篇笔记？\n' +
      titles.slice(0, 6).map(title => '《' + title + '》').join('、') + (titles.length > 6 ? ' 等' : '') +
      '\n历史版本、原文、任务、相关知识库对话、摘录、练习题和记忆卡片及其学习记录也会删除。双向关联会解除，未选中的笔记保留。此操作无法撤销。')) return
    await mutate(async () => {
      await organizationApi.remove(accountEmail, selected)
      const removed = new Set(selected.map(item => item.id))
      removed.forEach(clearProgress)
      setNotes(items => items.filter(item => !removed.has(item.id)))
      setTasks(items => items.filter(item => !item.note_id || !removed.has(item.note_id)))
      setBatch(false)
    }, '已永久删除 ' + selected.length + ' 篇笔记。').catch(err => setError(message(err)))
  }

  function exportSelected() {
    const byId = new Map(notes.map(note => [note.id, note]))
    const snapshot: Note[] = []
    for (const item of selected) {
      const note = byId.get(item.id)
      if (!note || note.updated_at !== item.expected_updated_at) {
        setError('所选笔记已更新，请重新勾选后导出。')
        return
      }
      snapshot.push(note)
    }
    setExporting({ notes: snapshot, selected })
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
    onStudy={(tab, id) => onStudy(tab, [id])}
    showVersions={'id' in opened && compareId === opened.id}
    onGenerate={onGenerate}
    onClose={() => setOpened()}
    onSaved={(note) => {
      setNotes((items) => [note, ...items.filter((item) => item.id !== note.id)])
      if (!('id' in opened)) { setFilter('all'); setQuery(''); changeFilters(noFilters) }
    }}
    onDeleted={onDeleted} />

  const disabled = busy || loading || !!exporting
  const locked = disabled || !!loadError
  const limit = Math.min(500, selectable.length)
  function mark(row: Entry, action: 'favorite' | 'pinned') {
    void organize([selectedNote(row)], { [action]: !row.meta?.[action] }).catch(err => setError(message(err)))
  }
  return <>
    {resumeDialog}
    {exporting && <Suspense fallback={<p role="status">正在打开导出选项…</p>}>
      <ExportDialog account={accountEmail} {...exporting} batch onClose={() => setExporting(undefined)} />
    </Suspense>}
    <div className="heading-row library-heading">
      <div>
        <p className="eyebrow">YOUR LIBRARY <span>✳</span></p>
        <h1>我的笔记</h1>
        <p className="subtitle">共 {notes.length} 篇笔记 · {org.folders.length} 个文件夹 · {tags.length} 个标签</p>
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
            aria-pressed={filter === key} onClick={() => { setChecked([]); setFilter(key) }}>
            {filters[key]} <span>{counts[key]}</span>
          </button>)}
        </div>
        <input type="search" aria-label="搜索笔记与任务" placeholder="搜索标题、正文、标签或链接"
          value={query} onChange={(event) => { setChecked([]); setQuery(event.target.value) }} />
        <button className="text-button" disabled={disabled} onClick={refresh}>刷新列表</button>
      </div>
      <div className="library-organize">
        <div className="library-folder">
          <LibraryIcon name="folder" />
          <select aria-label="按文件夹筛选" value={criteria.folder} title={paths.get(criteria.folder)}
            onChange={event => changeFilters({ ...criteria, folder: event.target.value })}>
            <option value="">全部文件夹</option>
            <option value="unfiled">未分类</option>
            {options.map(item => <option key={item.id} value={item.id}>{item.path}</option>)}
          </select>
        </div>
        <button title="新建文件夹" aria-label="新建文件夹" disabled={locked} className="organize-icon"
          onClick={() => setDialog({ kind: 'folder', parent: folder?.id ?? null })}><LibraryIcon name="add" /></button>
        {folder && <>
          <button title="编辑文件夹" aria-label="编辑文件夹" disabled={locked} className="organize-icon"
            onClick={() => setDialog({ kind: 'folder', folder, parent: folder.parent_id })}><LibraryIcon name="edit" /></button>
          <button className="organize-control" disabled={locked} onClick={() => onAsk({ folderId: folder.id })}>
            <LibraryIcon name="ask" />文件夹问答</button>
        </>}
        <div className="library-display">
          <button className="organize-control" aria-expanded={advanced} onClick={() => setAdvanced(!advanced)}>
            <LibraryIcon name="filter" />筛选{criteriaCount > 0 && ' · ' + criteriaCount}</button>
          <button className="organize-control" aria-pressed={batch} disabled={locked && !batch}
            onClick={() => { setBatch(!batch); setChecked([]) }}>{batch ? '退出批量' : '批量操作'}</button>
          <div className="library-segment">
            <button title="列表视图" aria-label="列表视图" aria-pressed={!cards} onClick={() => setCards(false)}><LibraryIcon name="list" /></button>
            <button title="卡片视图" aria-label="卡片视图" aria-pressed={cards} onClick={() => setCards(true)}><LibraryIcon name="cards" /></button>
          </div>
        </div>
      </div>
      {advanced && <LibraryOptions entries={entries} filters={criteria} tags={tags} change={changeFilters} />}
      {batch && <div className="library-bulk" role="group" aria-label="批量操作">
        <label><input type="checkbox" checked={!!limit && selected.length === limit} disabled={locked || !limit}
          onChange={event => setChecked(event.target.checked ? selectable.slice(0, limit).map(selectedNote) : [])} />
          {selectable.length > 500 ? '选前 500 篇' : '全选'} · 已选 {selected.length} 篇</label>
        <button className="note-secondary" disabled={locked || !selected.length} onClick={() => setDialog({ kind: 'move', selected })}>移动到</button>
        <button className="note-secondary" disabled={locked || !selected.length} onClick={() => setDialog({ kind: 'tags', selected })}>修改标签</button>
        <button className="note-secondary" disabled={locked || !selected.length} onClick={exportSelected}>批量导出</button>
        <button className="note-delete" disabled={locked || !selected.length} onClick={deleteSelected}>永久删除</button>
        <button className="note-secondary" disabled={locked || !selected.length || selected.length > 100}
          onClick={() => onStudy('practice', selected.map(item => item.id))}>智能练习</button>
        <button className="note-secondary" disabled={locked || !selected.length || selected.length > 100}
          onClick={() => onStudy('cards', selected.map(item => item.id))}>生成卡片</button>
        <button className="note-primary" disabled={locked || !selected.length || selected.length > 100}
          onClick={() => onAsk({ noteIds: selected.map(item => item.id) })}>知识库提问</button>
        {selected.length > 100 && <small>练习、制卡和提问一次最多选择 100 篇。</small>}
      </div>}
      {dialog && <LibraryEditor dialog={dialog} folders={org.folders} tags={tags} busy={busy} close={() => setDialog(undefined)}
        onFolder={saveFolder} onRemove={removeFolder} onChange={organize} />}
      {counts.active > 0 && !loadError && <p className="library-progress" role="status">正在自动刷新生成进度</p>}
      {loading ? <p className="notes-empty" role="status">正在加载…</p>
        : !visible.length && !loadError && <p className="notes-empty">
          {query.trim() || criteriaCount || criteria.folder ? <>未找到匹配的笔记或任务。
            <button className="organize-control" onClick={() => { setQuery(''); changeFilters(noFilters); setFilter('all') }}>查看全部</button>
          </> : filter === 'active' ? '暂无进行中的任务。'
            : filter === 'favorites' ? '点亮笔记旁的星标，即可在这里快速查看。'
            : filter === 'tasks' ? '还没有任务记录。' : '还没有笔记，试试新建笔记或从视频生成。'}
        </p>}
      <ul className={cards ? 'library-list as-cards' : 'library-list'}>
        {groups.flatMap(group => {
          const head = group[0].id
          const show = expanded.includes(head)
          return (show ? group : group.slice(0, 1)).map((row, index) => ({ row, index, head, show, count: group.length }))
        }).map(({ row, index, head, show, count }) => {
          const { id, note, task, time, title, meta } = row
          const running = task && isRunning(task)
          const platform = platformName(task?.url ?? meta?.url ?? '')
          const chosen = selected.some(item => item.id === note?.id)
          return <li key={id} data-status={task?.status} className={chosen ? 'chosen' : index > 0 ? 'older-version' : ''}>
            <div className="library-info">
              <div className="library-meta">
                {batch && note && <input type="checkbox" aria-label={'选择笔记 ' + title} checked={chosen}
                  disabled={locked || (!chosen && selected.length >= 500)} onChange={() =>
                    setChecked(chosen ? selected.filter(item => item.id !== note.id) : [...selected, selectedNote(row)])} />}
                <span>{task ? taskStatusNames[task.status] : '笔记'}</span>
                {meta?.primary && <strong className="library-primary">主版本</strong>}
                {(task?.note_type || meta?.url) && <strong>{noteType(row)}</strong>}
                {platform && <small>{platform}</small>}
                {meta?.detail && Object.hasOwn(detailNames, meta.detail) &&
                  <small>{detailNames[meta.detail as keyof typeof detailNames]}{meta.prompt_version && ' · V' + meta.prompt_version}</small>}
                <time dateTime={time}>{formatDate(time)}</time>
                {note && <div className="library-flags">
                  <button className="organize-icon favorite" title={meta?.favorite ? '取消收藏' : '收藏'} aria-pressed={!!meta?.favorite}
                    disabled={locked} onClick={() => mark(row, 'favorite')}><LibraryIcon name="star" /></button>
                  <button className="organize-icon" title={meta?.pinned ? '取消置顶' : '置顶'} aria-pressed={!!meta?.pinned}
                    disabled={locked} onClick={() => mark(row, 'pinned')}><LibraryIcon name="pin" /></button>
                  <button className="organize-icon" title="整理笔记" aria-label="整理笔记" disabled={locked}
                    onClick={() => setDialog({ kind: 'organize', row, selected: [selectedNote(row)] })}><LibraryIcon name="organize" /></button>
                </div>}
              </div>
              <NoteTitle model={note?.model ?? task?.model}>
                {note ? <button disabled={disabled} onClick={() => open(note)}>{title}</button> : title}
              </NoteTitle>
              {note ? <p>{noteExcerpt(note.content) || '空白笔记'}</p> : task?.message && <p className="library-message">{task.message}</p>}
              {task?.title && !isLocalMedia(task.url) && <p title={task.url}>{task.url}</p>}
              {note && task?.message === '已复用系统缓存，笔记已保存' && <p className="library-message">{task.message}</p>}
              {task && task.status !== 'awaiting_integration' && <div className="task-summary">
                {taskMetrics(task)} <TaskDetails account={accountEmail} task={task} onRefresh={refresh} disabled={disabled} />
              </div>}
              {note && <div className="library-tags">
                {meta?.folder_id && <button title={paths.get(meta.folder_id)}
                  onClick={() => changeFilters({ ...criteria, folder: meta.folder_id! })}>
                  <LibraryIcon name="folder" />{paths.get(meta.folder_id)}</button>}
                {meta?.tags.map(tag => <button key={tag} onClick={() => {
                  setAdvanced(true); changeFilters({ ...criteria, tag: tags.find(value => value.toLowerCase() === tag.toLowerCase()) ?? tag })
                }}>#{tag}</button>)}
                {!index && count > 1 && <button className="show-versions" aria-expanded={show}
                  onClick={() => setExpanded(current => show ? current.filter(key => key !== head) : [...current, head])}>
                  {show ? '收起版本 ↑' : '同一视频 · ' + count + ' 个版本 ↓'}</button>}
                {!index && count > 1 && <button className="show-versions" disabled={disabled}
                  onClick={() => open(note, true)}>对比版本</button>}
              </div>}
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
