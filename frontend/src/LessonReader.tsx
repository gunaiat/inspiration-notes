import { useEffect, useState } from 'react'
import { courseApi, type Course, type Lesson } from './courseApi'
import { notesApi, type Note } from './notesApi'
import NoteWorkspace from './NoteWorkspace'
import './lessonReader.css'

interface Props {
  account: string
  courseId: string
  noteId: string
  lessonId?: string
  blocked: boolean
  onBlockChange: (dirty: boolean, busy: boolean) => void
  onBack: () => void
  onJump: (lesson: Lesson) => void
  onStudy: (tab: 'practice' | 'cards', id: string) => void
  onGenerate: (url: string, templateId?: string, sourceNoteId?: string) => void
}

export default function LessonReader({ account, courseId, noteId, lessonId, blocked, onBlockChange, onBack, onJump, onGenerate, onStudy }: Props) {
  const [course, setCourse] = useState<Course>()
  const [note, setNote] = useState<Note>()
  const [message, setMessage] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    async function open() {
      try {
        const next = await notesApi.get(account, noteId, signal)
        if (signal.aborted) return
        if (lessonId) {
          const data = await courseApi.progress(account, courseId, lessonId, { current: true })
          if (signal.aborted) return
          if (data.lessons.find(l => l.id === lessonId)?.note_id !== noteId) throw new Error('这节课的笔记已变更，请返回课程重新打开。')
          setCourse(data)
        }
        setNote(next)
      } catch (err) {
        if (!signal.aborted) setMessage(err instanceof Error ? err.message : '暂时无法打开课程。')
      }
    }
    void open()
    return () => controller.abort()
  }, [account, courseId, noteId, lessonId])

  async function toggle(lesson: Lesson) {
    setSaving(true)
    setMessage('')
    try {
      setCourse(await courseApi.progress(account, courseId, lesson.id, { completed: !lesson.completed }))
    } catch (err) {
      setMessage(err instanceof Error ? err.message : '未保存学习进度，请重试。')
    } finally { setSaving(false) }
  }
  const lessons = course?.lessons ?? []
  const index = lessons.findIndex(l => l.id === lessonId)
  const current = lessons[index]
  const previous = lessons.slice(0, index).reverse().find(l => l.note_id)
  const next = lessons.slice(index + 1).find(l => l.note_id)
  return <div className="lesson-view">
    {message && <p className="note-message note-error" role="alert">{message}</p>}
    {!note ? <div className="notes-empty">
      {!message && <p role="status">正在打开课程笔记…</p>}
      <button className="note-secondary" onClick={onBack}>返回课程</button>
    </div> : <>
      {current && <nav className="lesson-strip" aria-label="课程导航">
        <span title={course?.title}>第 {index + 1} / {lessons.length} 课　{current.title}</span>
        <button type="button" className="text-button" disabled={!previous || blocked || saving}
          title={previous?.title} onClick={() => previous && onJump(previous)}>← 上一课</button>
        <button type="button" className="note-secondary" aria-pressed={current.completed} disabled={saving}
          onClick={() => void toggle(current)}>{current.completed ? '✓ 已学完' : '标记学完'}</button>
        <button type="button" className="text-button" disabled={!next || blocked || saving}
          title={next?.title} onClick={() => next && onJump(next)}>下一课 →</button>
      </nav>}
      <NoteWorkspace accountEmail={account} initial={note} backLabel="课程目录" onBlockChange={onBlockChange}
        onClose={onBack} onDeleted={onBack} onSaved={setNote} onGenerate={onGenerate} onStudy={onStudy} />
    </>}
  </div>
}
