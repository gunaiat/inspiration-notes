import { useEffect, useRef, useState, type ReactNode } from 'react'
import { aiApi, type AiStatus } from './aiApi'
import { courseApi, courseStats, type Course } from './courseApi'
import { studyInput, studySources, type StudyInput, type StudyNote } from './studyApi'
import { formatDate } from './library'
import './studyGenerator.css'

export type { StudyInput }

interface Props {
  account: string
  initialNoteIds?: string[]
  initialCourseId?: string
  kind: 'practice' | 'cards'
  disabled?: boolean
  invalid?: string
  minCount?: number
  children?: ReactNode
  onGenerate: (input: StudyInput, version: number, signal: AbortSignal) => Promise<void>
}

interface Catalog { notes: StudyNote[]; courses: Course[]; status: AiStatus }

export default function StudyGenerator({ account, initialNoteIds, initialCourseId, kind, disabled,
  invalid, minCount = 1, children, onGenerate }: Props) {
  const [source, setSource] = useState(initialCourseId ? 'course' : 'notes')
  const [catalog, setCatalog] = useState<Catalog>()
  const [ids, setIds] = useState(initialNoteIds ?? [])
  const [courseId, setCourseId] = useState(initialCourseId ?? '')
  const [query, setQuery] = useState('')
  const [onlySelected, setOnlySelected] = useState(false)
  const [count, setCount] = useState('5')
  const [pending, setPending] = useState(false)
  const [page, setPage] = useState(1)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const job = useRef<AbortController | null>(null)
  const practice = kind === 'practice'
  const unit = practice ? '道题' : '张卡片'
  const { notes = [], courses = [], status } = catalog ?? {}
  const chosen = new Set(ids)
  const filtered = notes.filter(n => (!onlySelected || chosen.has(n.id)) &&
    n.title.toLowerCase().includes(query.trim().toLowerCase()))
  const course = source === 'course' ? courses.find(c => c.id === courseId) : undefined
  const courseNotes = course && courseStats(course).noteIds.length
  const outdated = source === 'notes' && ids.some(id => !notes.some(n => n.id === id))
  const exhausted = status?.call_limit != null && status.calls >= status.call_limit
  const valid = Number.isInteger(Number(count)) && Number(count) >= minCount && Number(count) <= 20
  const ready = status?.configured && !exhausted && valid && !invalid &&
    (source === 'course' ? !!courseNotes : !outdated && !!ids.length && ids.length <= 100)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setCatalog(undefined)
    setError('')
    Promise.all([studySources(account, signal), courseApi.list(account, signal), aiApi.status(account, signal)])
      .then(([notes, courses, status]) => { if (!signal.aborted) setCatalog({ notes, courses, status }) })
      .catch(err => { if (!signal.aborted) setError(err.message) })
    return () => { controller.abort(); job.current?.abort() }
  }, [account, retry])

  async function submit() {
    if (disabled || job.current || !ready || !status) return
    const scope = course ? '课程《' + course.title + '》的 ' + courseNotes + ' 篇笔记' : ids.length + ' 篇笔记'
    if (!window.confirm('根据' + scope + '生成 ' + count + ' ' + unit + '？\n将标题和正文节选发送给 ' +
      status.model + '，计 1 次 AI 额度。服务商可能另行计费。')) return
    const controller = new AbortController()
    job.current = controller
    setPending(true)
    setError('')
    try {
      await onGenerate(studyInput(Number(count), notes, ids, course), status.model_version, controller.signal)
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '生成失败，请重试。')
    } finally {
      job.current = null
      if (!controller.signal.aborted) setPending(false)
    }
  }

  return <fieldset className="study-generator" disabled={disabled || pending}>
    <div className="sg-head">
      <strong>学习材料</strong>
      <div className="sg-switch" role="group" aria-label="生成来源">
        <button type="button" aria-pressed={source === 'notes'} onClick={() => setSource('notes')}>选择笔记</button>
        <button type="button" aria-pressed={source === 'course'} onClick={() => setSource('course')}>整门课程</button>
      </div>
      <button className="text-button" type="button" disabled={!catalog && !error}
        onClick={() => setRetry(n => n + 1)}>刷新资料</button>
    </div>
    {!catalog && !error && <p role="status">正在读取笔记和课程…</p>}
    {catalog && (source === 'course' ? <div className="sg-course">
      <select aria-label="选择课程" value={courseId} onChange={e => setCourseId(e.target.value)}>
        <option value="">请选择课程</option>
        {courses.map(c => <option key={c.id} value={c.id}>{c.title} · {courseStats(c).noteIds.length} 篇</option>)}
      </select>
      <small>{!courses.length ? '先到「我的课程」添加一门课程。' : course
        ? (courseNotes ? '使用课程中的 ' + courseNotes + ' 篇笔记，跳过未生成笔记的课时。' : '请先给这门课程添加笔记。')
        : '选择要复习的课程。'}</small>
    </div> : <>
      <div className="sg-search">
        <input type="search" placeholder="搜索笔记标题" aria-label="搜索笔记标题" value={query}
          onChange={e => { setQuery(e.target.value); setPage(1) }} />
        <button type="button" className="text-button" aria-pressed={onlySelected}
          onClick={() => { setOnlySelected(!onlySelected); setQuery(''); setPage(1) }}>
          {onlySelected ? '显示全部' : '已选 ' + ids.length + ' / 100'}</button>
        {!!ids.length && <button type="button" className="text-button" onClick={() => {
          setIds([]); setOnlySelected(false); setPage(1)
        }}>清空</button>}
      </div>
      <div className="sg-notes" role="group" aria-label="选择学习笔记">
        {filtered.slice(0, page * 40).map(note => <label key={note.id}>
          <input type="checkbox" checked={chosen.has(note.id)} disabled={ids.length >= 100 && !chosen.has(note.id)}
            onChange={e => setIds(e.target.checked ? [...ids, note.id] : ids.filter(id => id !== note.id))} />
          <span>{note.title}</span><time>{formatDate(note.updated_at)}</time>
        </label>)}
        {!filtered.length && <p>{notes.length ? '没有匹配的笔记。' : '先在「我的笔记」保存一篇笔记。'}</p>}
        {filtered.length > page * 40 && <button className="text-button" type="button"
          onClick={() => setPage(p => p + 1)}>加载更多</button>}
      </div>
      {outdated && <p role="alert">部分笔记已删除，请清空后重新选择。</p>}
    </>)}
    {children}
    <div className="sg-foot">
      <label>生成数量 <input type="number" inputMode="numeric" min={minCount} max={20} step={1}
        value={count} onChange={e => setCount(e.target.value)} /> {practice ? '道' : '张'}</label>
      {status && <small>{!status.configured ? <>请先<a href="/?page=models" target="_blank" rel="noopener">配置文字模型</a></>
        : exhausted ? 'AI 额度已用完' : status.model + ' · 消耗 1 次额度'}</small>}
      <button type="button" className="note-primary" disabled={!ready || pending} onClick={submit}>
        {pending ? '正在生成…' : practice ? '生成练习' : '生成卡片'}
      </button>
    </div>
    {(error || invalid || !valid) && <p role="alert" className="sg-error">{error || invalid || '请输入 ' + minCount + ' 到 20 的整数。'}</p>}
  </fieldset>
}
