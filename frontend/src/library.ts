import { notesApi, type Note } from './notesApi.js'
import { isRunning, type Task } from './tasksApi.js'
import { clearProgress } from './videoTimeline.js'

export type LibraryFilter = 'all' | 'notes' | 'tasks' | 'active'
export interface Entry {
  id: string
  note?: Note
  task?: Task
  time: string
  title: string
}

export function formatDate(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
}

export function confirmNoteDeletion(note: Note, dirty = false) {
  const warning = dirty ? '未保存的修改也会丢失。' : ''
  return window.confirm(`确定永久删除《${note.title}》（${formatDate(note.updated_at)}）吗？\n这篇笔记的原文和关联任务也会删除。${warning}此操作无法撤销。`)
}

export async function deleteSavedNote(account: string, note: Note) {
  // The note endpoint deletes its source and tasks atomically, guarded by the saved version.
  await notesApi.remove(account, note.id, note.updated_at)
  clearProgress(note.id)
}

export function buildLibrary(notes: Note[], tasks: Task[]): Entry[] {
  const remaining = new Map(notes.map((note) => [note.id, note]))
  const rows: Entry[] = tasks.map((task) => {
    const note = task.note_id ? remaining.get(task.note_id) : undefined
    if (note) remaining.delete(note.id)
    return {
      id: 'task-' + task.id, note, task, time: note?.updated_at ?? task.created_at,
      title: note?.title || task.title || task.url,
    }
  })
  for (const note of remaining.values()) rows.push({ id: 'note-' + note.id, note, title: note.title, time: note.updated_at })
  return rows.sort((a, b) => Date.parse(b.time) - Date.parse(a.time))
}

export function noteExcerpt(content: string) {
  return content.slice(0, 4096)
    .replace(/^视频来源：<[^>]+>\s*/, '')
    .replace(/^[ \t]*(?:#{1,6}|[-*+>])\s+/gm, '')
    .replace(/!?\[([^\]\n]+)\]\([^)]+\)/g, '$1')
    .replace(/\*\*|__|~~|\x60/g, '')
    .replace(/\s+/g, ' ').trim().slice(0, 110)
}

export function filterLibrary(rows: Entry[], filter: LibraryFilter, query: string) {
  const term = query.trim().toLowerCase()
  return rows.filter(({ note, task }) => {
    if ((filter === 'notes' && !note) || (filter === 'tasks' && !task)) return false
    if (filter === 'active' && (!task || !isRunning(task))) return false
    return !term || [note?.title, note?.model ?? task?.model, task?.title, task?.note_type, task?.url, note?.content]
      .some((field) => field?.toLowerCase().includes(term))
  })
}
