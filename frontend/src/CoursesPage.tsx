import { useEffect, useState } from 'react'
import { courseApi, courseMarkdown, courseStats, type Course, type Lesson } from './courseApi'
import { CourseEditor, LessonPicker, SummaryDialog } from './courseDialogs'
import { notesApi } from './notesApi'
import './courses.css'
import { platformName } from './videoLink'

interface Props {
  account: string
  initialCourseId?: string
  initialUrl?: string
  onBlockChange: (dirty: boolean, busy: boolean) => void
  onOpen: (noteId: string, courseId: string, lessonId?: string) => void
  onGenerate: (urls: string[], courseId: string) => void
  onAsk: (ids: string[]) => void
  onStudy: (tab: 'practice' | 'cards', courseId: string) => void
}

type Modal = 'link' | 'notes' | 'edit' | 'add' | 'summary' | 'generate' | 'ask'
const message = (e: unknown) => e instanceof Error ? e.message : '课程操作失败，请刷新重试。'
const icons = {
  book: 'M3 4c3-1 6-1 9 1 3-2 6-2 9-1v15c-3-1-6-1-9 1-3-2-6-2-9-1V4Zm9 1v15m-6-11 3 .5m6 0 3-.5m-12 4 3 .5m6 0 3-.5',
  add: 'M12 4v16M4 12h16',
  refresh: 'M3 11a9 9 0 0 1 15-6l3 3m0-5v5h-5m5 5a9 9 0 0 1-15 6l-3-3m0 5v-5h5',
  next: 'm9 6 6 6-6 6',
  back: 'M20 12H4m7-7-7 7 7 7',
  check: 'm5 12 4 4L19 6',
  chat: 'M5 19H3V4h18v15h-9l-5 3v-3Zm2-10h10m-10 5h6',
  star: 'm10 3 2.2 6.8L19 12l-6.8 2.2L10 21l-2.2-6.8L1 12l6.8-2.2L10 3Zm9 0v5m-2.5-2.5h5',
  save: 'M5 15v5h14v-5M12 3v12m-5-5 5 5 5-5',
  play: 'm7 4 12 8-12 8V4Z',
  edit: 'm4 16 12-12q2-2 4 0t0 4L8 20l-5 1 1-5Zm10-10 4 4',
}

function Icon({ name, size = 16 }: { name: keyof typeof icons; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={icons[name]} /></svg>
}

function Progress({ course }: { course: Course }) {
  const { completed, percentage } = courseStats(course)
  return <div className="course-progress">
    <div><span>已学 {completed} / {course.lessons.length} 课</span><b>{percentage}%</b></div>
    <progress value={completed} max={course.lessons.length || 1} aria-label={course.title + ' 学习进度'} />
  </div>
}

function Shelf({ courses, create, open }: {
  courses: Course[]; create: (from: 'link' | 'notes') => void; open: (id: string) => void
}) {
  const [query, setQuery] = useState('')
  if (!courses.length) return <section className="course-welcome">
    <svg viewBox="0 0 180 112" height="108" width="180" aria-hidden="true" fill="none">
      <ellipse cx="92" cy="95" rx="73" ry="7" fill="#e9f0e8"/>
      <path d="M30 36h120v50q-2 5-6 5H97l-7 3-7-3H36q-6 0-6-6Z" fill="#3f6954"/>
      <path d="M36 30q28-6 54 7 25-13 54-7v55q-27-6-54 5-27-11-54-5Z" fill="#fffdf6" stroke="#85a48c" strokeWidth="1.5"/>
      <path d="M90 37v53M48 43q16-2 30 3m-30 6q16-2 30 3m-30 6q16-2 23 2m32-17q13-5 29-3m-29 12q13-5 29-3m-29 12q8-3 19-3" stroke="#b1c7b3" strokeWidth="2.5" strokeLinecap="round"/>
      <path d="M117 28v21l6-5 6 4V27Z" fill="#d09351"/>
      <path d="m61 8 2 7 7 2-7 2-2 7-2-7-7-2 7-2Z" fill="#6d9879"/>
      <path d="m154 17 1 5 5 1-5 1-1 5-1-5-5-1 5-1Z" fill="#c7a166"/>
    </svg>
    <h2>把系列视频整理成一门课</h2>
    <p>粘贴公开视频链接，B 站支持整理分 P 或公开合集目录。<br />也可以从已有笔记开始，按自己的顺序学习。</p>
    <div className="course-row">
      <button className="note-primary" onClick={() => create('link')}><Icon name="play" />从视频链接创建</button>
      <button className="note-secondary" onClick={() => create('notes')}><Icon name="book" />从已有笔记创建</button>
    </div>
  </section>
  const filtered = courses.filter(c => c.title.toLowerCase().includes(query.trim().toLowerCase()))
  return <>
    <div className="course-row course-shelf-tools">
      <strong>全部课程 <span>{courses.length}</span></strong>
      <input type="search" placeholder="搜索课程名称" aria-label="搜索课程名称" value={query} onChange={e => setQuery(e.target.value)} />
    </div>
    <div className="course-grid">
      {filtered.map(course => {
        const { available, missing, resume, percentage } = courseStats(course)
        return <button className="course-tile" key={course.id} onClick={() => open(course.id)}>
          <span className="course-row">
            <span className="course-book"><Icon name="book" size={21}/></span>
            {course.url ? platformName(course.url) + ' 课程' : '自选课程'} · {available.length} 篇笔记
            <Icon name="next" />
          </span>
          <strong>{course.title}</strong>
          <Progress course={course} />
          <span className="course-tile-foot">{percentage === 100 ? '已学完' : resume
            ? (course.last_lesson_id ? '继续学习' : '开始学习') + ' · ' + resume.title
            : missing.length ? '待生成 ' + missing.length + ' 篇笔记' : '添加笔记，开始学习'}</span>
        </button>
      })}
    </div>
    {!filtered.length && <p className="course-hint">没有找到相关课程，请换个关键词。</p>}
  </>
}

function Lessons({ course, open, complete, show, generate }: {
  course: Course
  open: (lesson: Lesson) => void
  complete: (lesson: Lesson) => void
  show: (value: Modal) => void
  generate: (urls: string[]) => void
}) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('全部')
  const { available, missing } = courseStats(course)
  const listed = course.lessons.map((lesson, i) => ({ lesson, index: i + 1 }))
    .filter(({ lesson }) => (filter === '全部' || (filter === '未学完' ? !lesson.completed : !lesson.note_id))
      && (lesson.title + ' ' + (lesson.note_title ?? '')).toLowerCase().includes(query.trim().toLowerCase()))
  return <section className="lesson-panel">
    <div className="course-row lesson-heading">
      <h2>课程目录</h2>
      <span>{available.length} / {course.lessons.length} 课已有笔记</span>
      <button className="text-button" disabled={course.lessons.length >= 500} onClick={() => show('add')}><Icon name="add" />添加已有笔记</button>
    </div>
    {!!missing.length && <div className="course-row course-gap">
      <span>还有 {missing.length} 课待生成笔记</span>
      <button className="text-button" onClick={() => show('generate')}>批量补齐 <Icon name="next" size={13} /></button>
    </div>}
    {!!course.lessons.length && <div className="course-row lesson-tools">
      <div className="course-tabs">{['全部', '未学完', '待生成'].map(f =>
        <button key={f} aria-pressed={filter === f} onClick={() => setFilter(f)}>{f}</button>)}</div>
      <input type="search" placeholder="搜索课时或笔记" aria-label="搜索课时或笔记" value={query} onChange={e => setQuery(e.target.value)} />
    </div>}
    <ol>{listed.map(({ lesson, index }) => {
      const last = lesson.id === course.last_lesson_id
      return <li key={lesson.id} value={index} data-last={last}>
        <button className="lesson-check" aria-pressed={lesson.completed}
          aria-label={'第 ' + index + ' 课已学完'} title={lesson.completed ? '取消学完' : '标记为已学完'}
          onClick={() => complete(lesson)}>{lesson.completed && <Icon name="check" size={14} />}</button>
        <span className="lesson-index">{String(index).padStart(2, '0')}</span>
        <button disabled={!lesson.note_id} className="lesson-title" onClick={() => open(lesson)}>
          <strong>{lesson.title}</strong>
          {lesson.note_title && lesson.note_title !== lesson.title && <span>{lesson.note_title}</span>}
        </button>
        {last && <span className="lesson-last">上次阅读</span>}
        {lesson.note_id ? <button className="text-button" onClick={() => open(lesson)}>阅读 <Icon name="next" size={14} /></button>
          : lesson.url && <button className="text-button" onClick={() => generate([lesson.url!])}>去生成 <Icon name="next" size={14} /></button>}
      </li>
    })}</ol>
    {!listed.length && <p className="course-hint">{course.lessons.length ? '没有符合筛选条件的课时。' : '还没有课时，先添加几篇笔记吧。'}</p>}
  </section>
}

export function CoursesPage({ account, initialCourseId, initialUrl, onBlockChange, onOpen, onGenerate, onAsk, onStudy }: Props) {
  const [list, setList] = useState<Course[]>()
  const [selected, setSelected] = useState(initialCourseId)
  const [dialog, setDialog] = useState<Modal | undefined>(initialUrl ? 'link' : undefined)
  const [operation, setOperation] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [retry, setRetry] = useState(0)
  const [refreshing, setRefreshing] = useState(true)
  const [prefill, setPrefill] = useState(initialUrl)
  const course = list?.find(c => c.id === selected)
  const stats = course && courseStats(course)

  useEffect(() => {
    const controller = new AbortController()
    setError('')
    setNotice('')
    setRefreshing(true)
    courseApi.list(account, controller.signal).then(data => {
      if (controller.signal.aborted) return
      setList(data)
    }).catch(err => { if (!controller.signal.aborted) setError(message(err)) })
      .finally(() => { if (!controller.signal.aborted) setRefreshing(false) })
    return () => controller.abort()
  }, [account, retry])

  useEffect(() => {
    if (selected && list && !course) {
      setSelected(undefined)
      setNotice('这门课程已被删除。')
    }
  }, [list, selected, course])

  useEffect(() => {
    onBlockChange(false, !!operation)
    return () => onBlockChange(false, false)
  }, [operation, onBlockChange])

  function select(id?: string) {
    setError('')
    setNotice('')
    setSelected(id)
    window.scrollTo(0, 0)
  }
  function saved(next: Course) {
    setList(old => [next, ...(old ?? []).filter(c => c.id !== next.id)])
    close()
    select(next.id)
  }
  function open(lesson: Lesson) {
    if (course && lesson.note_id) onOpen(lesson.note_id, course.id, lesson.id)
  }
  async function run(label: string, action: () => Promise<void>) {
    if (operation) return
    setOperation(label)
    setError('')
    setNotice('')
    try { await action() }
    catch (err) { setError(message(err)) }
    finally { setOperation('') }
  }
  async function exportCourse(item: Course) {
    const markdown = courseMarkdown(item, await notesApi.list(account))
    const name = item.title.replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').replace(/[. ]+$/g, '').slice(0, 120)
    const link = document.createElement('a')
    link.download = (name || '课程笔记') + '.md'
    link.href = URL.createObjectURL(new Blob([markdown], { type: 'text/markdown;charset=utf-8' }))
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000)
  }
  function close() {
    setPrefill(undefined)
    setDialog(undefined)
  }
  return <div className="courses">
    <fieldset disabled={!!operation || refreshing}>
      <div className="heading-row">
        <div>
          {course ? <button className="text-button" onClick={() => select()}><Icon name="back" />返回全部课程</button>
            : <p className="eyebrow">COURSES <span>✳</span></p>}
          <h1>{course ? course.title : '我的课程'}</h1>
        </div>
        <div className="course-row">
          <button className="text-button" onClick={() => setRetry(n => n + 1)}><Icon name="refresh" />{refreshing ? '刷新中…' : '刷新'}</button>
          {course ? <button className="note-secondary" onClick={() => setDialog('edit')}><Icon name="edit" />编辑课程</button>
            : <button className="note-primary" onClick={() => setDialog('link')}><Icon name="add" />新建课程</button>}
        </div>
      </div>
      {error && <div role="alert" className="note-message note-error">{error}
        <button className="text-button" onClick={() => setRetry(n => n + 1)}>重试</button></div>}
      {(operation || notice) && <p role="status" className="course-notice">{operation || notice}</p>}
      {!list && !error && <p className="course-hint" role="status">正在读取课程…</p>}
      {list && !course && <Shelf courses={list} create={setDialog} open={select} />}
      {course && stats && <>
        <section className="course-overview">
          <div className="course-row">
            <Progress course={course} />
            <button className="note-primary" disabled={!stats.resume} onClick={() => stats.resume && open(stats.resume)}>
              <Icon name="play" />{stats.percentage === 100 ? '复习课程' : course.last_lesson_id ? '继续学习' : '开始学习'}
            </button>
          </div>
          <div className="course-row course-actions">
            <button className="note-secondary" disabled={!stats.available.length} onClick={() => setDialog('summary')}><Icon name="star" />AI 课程总结</button>
            <button className="note-secondary" disabled={!stats.available.length} onClick={() => stats.noteIds.length > 100 ? setDialog('ask') : onAsk(stats.noteIds)}><Icon name="chat" />课程问答</button>
            <button className="note-secondary" disabled={!stats.available.length} onClick={() => onStudy('practice', course.id)}>智能练习</button>
            <button className="note-secondary" disabled={!stats.available.length} onClick={() => onStudy('cards', course.id)}>生成卡片</button>
            <button className="note-secondary" disabled={!stats.available.length} onClick={() => run('正在合并导出…', () => exportCourse(course))}><Icon name="save" />导出 Markdown</button>
            {course.url && <button className="text-button" onClick={() => run('正在检查公开目录…', async () => {
              const next = await courseApi.sync(account, course.id)
              const added = next.lessons.filter(l => !course.lessons.some(prev => prev.id === l.id)).length
              saved(next)
              setNotice(added ? '已追加 ' + added + ' 节课。' : '已核对公开目录，没有新增课时。')
            })}><Icon name="refresh" size={14} />检查更新</button>}
          </div>
          {course.summary_note_id && <button className="text-button course-latest" onClick={() => onOpen(course.summary_note_id!, course.id)}>查看最近的课程总结 <Icon name="next" /></button>}
        </section>
        <Lessons key={course.id} course={course} open={open} show={setDialog} generate={urls => onGenerate(urls, course.id)}
          complete={lesson => void run('正在保存进度…', async () => {
            const next = await courseApi.progress(account, course.id, lesson.id, { completed: !lesson.completed })
            setList(old => old?.map(c => c.id === next.id ? next : c))
          })} />
      </>}
    </fieldset>
    {!refreshing && (dialog === 'link' || dialog === 'notes' || dialog === 'edit' || dialog === 'add') &&
      <CourseEditor account={account} course={course} action={dialog} initialUrl={prefill} close={close} saved={saved}
        removed={() => { setList(old => old?.filter(c => c.id !== selected)); close(); select() }} />}
    {course && dialog === 'summary' && <SummaryDialog account={account} course={course} close={close}
      saved={id => { close(); onOpen(id, course.id) }} />}
    {course && stats && (dialog === 'ask' || dialog === 'generate') &&
      <LessonPicker lessons={course.lessons} ask={dialog === 'ask'} close={close}
        submit={items => dialog === 'ask' ? onAsk(items) : onGenerate(items, course.id)} />}
  </div>
}
