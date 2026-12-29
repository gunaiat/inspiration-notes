import { useEffect, useRef, useState, type ReactNode } from 'react'
import { aiApi, type AiStatus } from './aiApi'
import { courseApi, courseStats, type Course, type Lesson } from './courseApi'
import { knowledgeApi, type NoteRef } from './knowledgeApi'
import { extractVideoLink, supportedLink } from './videoLink'

const message = (err: unknown) => err instanceof Error ? err.message : '暂时无法处理，请重试。'

function Dialog({ title, busy, close, children }: {
  title: string; busy?: boolean; close: () => void; children: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = ref.current!
    element.showModal()
    return () => element.close()
  }, [])
  return <dialog ref={ref} className="course-dialog note-editor" aria-labelledby="course-dialog-title"
    onCancel={event => { event.preventDefault(); if (!busy) close() }}>
    <div className="note-editor-heading">
      <h2 id="course-dialog-title">{title}</h2>
      <button type="button" className="import-close" aria-label="关闭" disabled={busy} onClick={close}>×</button>
    </div>
    {children}
  </dialog>
}

function Picker({ items, limit, selection, change, placeholder }: {
  items: NoteRef[]; limit: number; selection: string[]; change: (ids: string[]) => void; placeholder: string
}) {
  const [query, setQuery] = useState('')
  const filtered = items.filter(i => i.title.toLowerCase().includes(query.trim().toLowerCase()))
  const selected = new Set(selection)
  const union = [...new Set([...selection, ...filtered.map(i => i.id)])].slice(0, limit)
  return <>
    <div className="course-row">
      <input type="search" value={query} onChange={e => setQuery(e.target.value)} placeholder={placeholder} aria-label={placeholder} />
      <button className="text-button" type="button" disabled={union.length === selection.length} onClick={() => change(union)}>
        {filtered.length > limit ? '选前 ' + limit + ' 项' : '全选匹配项'}
      </button>
      <button className="text-button" type="button" disabled={!selection.length} onClick={() => change([])}>清空</button>
    </div>
    <div className="course-choices">
      {filtered.map(item => <label className="course-choice" key={item.id}>
        <input type="checkbox" checked={selected.has(item.id)} disabled={!selected.has(item.id) && selection.length >= limit}
          onChange={e => change(e.target.checked ? [...selection, item.id] : selection.filter(id => id !== item.id))} />
        {item.title}
      </label>)}
      {!filtered.length && <p className="course-hint">{query ? '没有匹配项，试试其他关键词。' : '暂无可选笔记。'}</p>}
    </div>
    <p className="course-hint" role="status">已选 {selection.length} / {limit}</p>
  </>
}

interface EditorProps {
  account: string
  course?: Course
  action: 'link' | 'notes' | 'edit' | 'add'
  initialUrl?: string
  close: () => void
  saved: (course: Course) => void
  removed: () => void
}

export function CourseEditor({ account, course, action, initialUrl = '', close, saved, removed }: EditorProps) {
  const [fromLink, setFromLink] = useState(action === 'link')
  const [title, setTitle] = useState(course?.title ?? '')
  const [link, setLink] = useState(initialUrl)
  const [lessons, setLessons] = useState(course?.lessons ?? [])
  const [catalog, setCatalog] = useState<NoteRef[]>()
  const [ids, setIds] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const edit = action === 'edit'
  const pick = !fromLink && !edit
  const changed = !!course && (lessons.length !== course.lessons.length || lessons.some((l, i) => l.id !== course.lessons[i].id))
  const dirty = title !== (course?.title ?? '') || link !== initialUrl || changed || ids.length > 0

  useEffect(() => {
    if (!pick) return
    const controller = new AbortController()
    setError('')
    const existing = new Set(course?.lessons.map(l => l.note_id))
    knowledgeApi.catalog(account, controller.signal).then(items => {
      if (!controller.signal.aborted) setCatalog(items.filter(item => !existing.has(item.id)))
    }).catch(err => { if (!controller.signal.aborted) setError(message(err)) })
    return () => controller.abort()
  }, [pick, account, course, retry])

  useEffect(() => {
    if (!dirty && !busy) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty, busy])

  function cancel() {
    if (!busy && (!dirty || window.confirm('课程尚未保存，确定放弃修改吗？'))) close()
  }
  function move(index: number, step: number) {
    const next = lessons.slice()
    const [lesson] = next.splice(index, 1)
    next.splice(index + step, 0, lesson)
    setLessons(next)
  }
  async function save() {
    if (busy) return
    const url = fromLink ? extractVideoLink(link) : undefined
    if (fromLink && (!url || !supportedLink(url))) return setError('请粘贴一条支持的公开视频链接、分享文本或 BV 号。')
    if (!fromLink && !title.trim()) return setError('请填写课程名称。')
    if (Array.from(title.trim()).length > 200) return setError('课程名称最多 200 字。')
    setBusy(true)
    setError('')
    try {
      if (!course) saved(await courseApi.create(account, { title: title.trim() || undefined, url, note_ids: pick ? ids : undefined }))
      else if (edit) saved(await courseApi.update(account, course, { title: title.trim(), order: changed ? lessons.map(l => l.id) : undefined }))
      else saved(await courseApi.update(account, course, { note_ids: ids }))
    } catch (err) { setError(message(err)); setBusy(false) }
  }
  async function remove() {
    if (!course || busy || !window.confirm('删除「' + course.title + '」的目录和学习进度？所有笔记及课程总结都会保留。')) return
    setBusy(true)
    try { await courseApi.remove(account, course); removed() }
    catch (err) { setError(message(err)); setBusy(false) }
  }

  return <Dialog title={!course ? '新建课程' : edit ? '编辑课程' : '添加已有笔记'} busy={busy} close={cancel}>
    <form onSubmit={e => { e.preventDefault(); void save() }}>
      <fieldset disabled={busy}>
        {!course && <div className="course-tabs">
          <button type="button" aria-pressed={fromLink} onClick={() => { setFromLink(true); setError('') }}>从视频链接创建</button>
          <button type="button" aria-pressed={!fromLink} onClick={() => { setFromLink(false); setError('') }}>从已有笔记创建</button>
        </div>}
        {fromLink && <>
          <label htmlFor="course-link">公开视频链接</label>
          <input id="course-link" value={link} onChange={e => setLink(e.target.value)} maxLength={2048}
            placeholder="粘贴 B 站、YouTube、抖音、小红书或西瓜视频链接" autoFocus />
          <p className="course-hint">B 站支持分 P 和公开合集，其他平台按单课时导入。自动匹配已有笔记，不调用 AI。</p>
        </>}
        {(!course || edit) && <>
          <label htmlFor="course-name">课程名称{fromLink && <span>选填</span>}</label>
          <input id="course-name" value={title} autoFocus={!fromLink} onChange={e => setTitle(e.target.value)}
            placeholder={fromLink ? '默认使用视频或合集标题' : '例如，React 入门与实践'} />
        </>}
        {pick && <>
          <p className="course-hint">笔记按勾选顺序加入课程，保留所选版本。{!course && '也可以先建空课程。'}</p>
          {catalog ? <Picker items={catalog} selection={ids} change={setIds} placeholder="搜索笔记标题" limit={500 - lessons.length} />
            : error ? <button type="button" className="text-button" onClick={() => setRetry(n => n + 1)}>重新加载笔记</button>
              : <p role="status">正在读取笔记…</p>}
        </>}
        {edit && <>
          <p className="course-hint">调整课时顺序。移除课时会清除该课时的学习进度，原笔记仍会保留。</p>
          <div className="course-choices">
            {lessons.map((lesson, i) => <div className="course-sort" key={lesson.id}>
              <span>{i + 1}. {lesson.title}</span>
              <button type="button" aria-label={'上移第 ' + (i + 1) + ' 课'} disabled={!i} onClick={() => move(i, -1)}>↑</button>
              <button type="button" aria-label={'下移第 ' + (i + 1) + ' 课'} disabled={i === lessons.length - 1} onClick={() => move(i, 1)}>↓</button>
              <button type="button" aria-label={'移除第 ' + (i + 1) + ' 课'} onClick={() => setLessons(lessons.filter(l => l !== lesson))}>移除</button>
            </div>)}
            {!lessons.length && <p className="course-hint">目录为空，保存后可随时添加笔记。</p>}
          </div>
        </>}
        {error && <p role="alert" className="note-message note-error">{error}</p>}
        <div className="note-editor-actions">
          {edit && <button type="button" className="note-delete" onClick={remove}>删除课程</button>}
          <div>
            <button type="button" className="note-secondary" onClick={cancel}>取消</button>
            <button className="note-primary" type="submit" disabled={edit ? !dirty : action === 'add' && !ids.length}>
              {busy ? '处理中…' : !course ? '创建课程' : edit ? '保存修改' : '添加笔记'}
            </button>
          </div>
        </div>
      </fieldset>
    </form>
  </Dialog>
}

export function LessonPicker({ lessons, ask, close, submit }: {
  lessons: Lesson[]; ask: boolean; close: () => void; submit: (items: string[]) => void
}) {
  const limit = ask ? 100 : 30
  const refs = lessons.flatMap((lesson, i) => {
    const id = ask ? lesson.note_id : !lesson.note_id && lesson.url
    return id ? [{ title: (i + 1) + '. ' + lesson.title, id }] : []
  })
  const items = [...new Map(refs.map(item => [item.id, item])).values()]
  const [ids, setIds] = useState(() => items.slice(0, limit).map(i => i.id))
  return <Dialog title={ask ? '选择课程问答范围' : '选择待生成课时'} close={close}>
    <p className="course-hint">{ask ? '每次最多选 100 篇笔记。' : '每批最多添加 30 条视频链接，前往工作台后可核对分 P、模型与额度。'}</p>
    <Picker items={items} limit={limit} selection={ids} change={setIds} placeholder="搜索课时" />
    <div className="note-editor-actions">
      <button className="note-secondary" onClick={close}>取消</button>
      <button className="note-primary" disabled={!ids.length} onClick={() => submit(ids)}>{ask ? '进入知识库' : '去工作台'}</button>
    </div>
  </Dialog>
}

export function SummaryDialog({ account, course, close, saved }: {
  account: string; course: Course; close: () => void; saved: (noteId: string) => void
}) {
  const request = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [output, setOutput] = useState('')
  const [status, setStatus] = useState<AiStatus>()
  const [attempt, setAttempt] = useState(0)
  const { available } = courseStats(course)
  const exhausted = !!status && status.call_limit !== null && status.calls >= status.call_limit
  useEffect(() => {
    const controller = new AbortController()
    setError('')
    setStatus(undefined)
    aiApi.status(account, controller.signal).then(info => {
      if (!controller.signal.aborted) setStatus(info)
    }).catch(err => { if (!controller.signal.aborted) setError(message(err)) })
    return () => { controller.abort(); request.current?.abort() }
  }, [account, attempt])

  async function generate() {
    if (!status?.configured || busy || exhausted) return
    const controller = new AbortController()
    request.current = controller
    setError('')
    setOutput('')
    setBusy(true)
    try {
      const id = await courseApi.summarize(account, course, status.model_version, controller.signal, part => setOutput(s => s + part))
      if (!controller.signal.aborted) saved(id)
    } catch (err) {
      setError(controller.signal.aborted ? '已停止。发出的请求仍可能计费，请刷新确认保存情况。' : message(err))
      setBusy(false)
    }
  }

  return <Dialog title="AI 课程总结" busy={busy} close={close}>
    <strong>{course.title}</strong>
    <p className="course-hint">按课程顺序整理知识结构、重点、概念对比、易错点与自测题。总结将另存为一篇新笔记，原笔记和历次总结均保留。</p>
    <div className="course-notice">
      <b>已关联 {available.length} / {course.lessons.length} 课</b>
      {available.length !== course.lessons.length && ' · 跳过没有笔记的课时'}
      {status && <p>{status.configured ? '将发送课程名称、课时标题和笔记正文给' + (status.personal ? '个人' : '系统')
        + '模型 ' + status.model + (status.provider_host ? '（' + status.provider_host + '）' : '') + '。长课会节选各课内容。每次生成扣 1 次额度，停止后也可能计费。'
        : '请先在模型设置中配置文字模型。'}</p>}
      {exhausted && <p>当前账号的 AI 额度已用完。</p>}
      {!status && !error && <p role="status">正在读取模型信息…</p>}
      {!busy && <button className="text-button" onClick={() => setAttempt(n => n + 1)}>重新检查模型</button>}
    </div>
    {output && <pre className="course-preview">{output}</pre>}
    {error && <p role="alert" className="note-message note-error">{error}</p>}
    <div className="note-editor-actions">
      {busy ? <><span role="status">正在整理课程…</span><button className="note-secondary" onClick={() => request.current?.abort()}>停止生成</button></>
        : <><button className="note-secondary" onClick={close}>取消</button>
          <button className="note-primary" disabled={!status?.configured || exhausted} onClick={generate}>生成并保存总结</button></>}
    </div>
  </Dialog>
}
