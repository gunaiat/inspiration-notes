import type { Note } from './notesApi.js'
import { isRunning, type Task } from './tasksApi.js'

export type LibraryFilter = 'all' | 'notes' | 'tasks' | 'active'
export interface Entry {
  id: string
  note?: Note
  task?: Task
  time: string
  title: string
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
