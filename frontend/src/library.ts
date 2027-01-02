import { notesApi, type Note } from './notesApi.js'
import { isRunning, type Task } from './tasksApi.js'
import { clearProgress } from './videoTimeline.js'
import { descendants, type Folder, type OrganizationItem, type Selected } from './organizationApi.js'
import { videoTypes } from './videoTypes.js'
import { isLocalMedia, platformName, videoUrl } from './videoLink.js'

export type LibraryFilter = 'all' | 'notes' | 'tasks' | 'active' | 'paused' | 'favorites'
export interface Entry {
  id: string
  note?: Note
  task?: Task
  meta?: OrganizationItem
  time: string
  title: string
}

export function formatDate(value: string) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
}

export function confirmNoteDeletion(note: Note, dirty = false) {
  const warning = dirty ? '未保存的修改也会丢失。' : ''
  return window.confirm(`确定永久删除《${note.title}》（${formatDate(note.updated_at)}）吗？\n这篇笔记的历史版本、原文、关联任务和使用它的知识库对话也会删除。关联的摘录、练习题、记忆卡片及其学习记录将一并删除。双向关联会解除，其他笔记保留。${warning}此操作无法撤销。`)
}

export async function deleteSavedNote(account: string, note: Note) {
  // The note endpoint deletes its source and tasks atomically, guarded by the saved version.
  await notesApi.remove(account, note.id, note.updated_at)
  clearProgress(note.id)
}

export function buildLibrary(notes: Note[], tasks: Task[], items: OrganizationItem[] = []): Entry[] {
  const remaining = new Map(notes.map((note) => [note.id, note]))
  const rows: Entry[] = tasks.map((task) => {
    const note = task.note_id ? remaining.get(task.note_id) : undefined
    if (note) remaining.delete(note.id)
    return {
      id: 'task-' + task.id, note, task, time: note?.updated_at ?? task.created_at,
      title: note?.title || task.title || (isLocalMedia(task.url) ? '音视频文件' : task.url),
    }
  })
  for (const note of remaining.values()) rows.push({ id: 'note-' + note.id, note, title: note.title, time: note.updated_at })
  const metadata = new Map(items.map(item => [item.id, item]))
  for (const row of rows) if (row.note) row.meta = metadata.get(row.note.id)
  return rows.sort((a, b) => Number(!!b.meta?.pinned) - Number(!!a.meta?.pinned) || Date.parse(b.time) - Date.parse(a.time))
}

export function noteExcerpt(content: string) {
  return content.slice(0, 4096)
    .replace(/^视频来源：<[^>]+>\s*/, '')
    .replace(/^[ \t]*(?:#{1,6}|[-*+>])\s+/gm, '')
    .replace(/!?\[([^\]\n]+)\]\([^)]+\)/g, '$1')
    .replace(/\*\*|__|~~|\x60/g, '')
    .replace(/\s+/g, ' ').trim().slice(0, 110)
}

export const noFilters = { folder: '', type: '', tag: '', model: '', from: '', to: '' }
export type Criteria = typeof noFilters

export const noteType = ({ task, meta }: Entry) =>
  task?.note_type || videoTypes.find(type => type.id === meta?.template_id)?.name || (meta?.url ? '视频笔记' : '普通笔记')

export function filterLibrary(rows: Entry[], filter: LibraryFilter, query: string, options: Criteria = noFilters, folders: Folder[] = []) {
  const term = query.trim().toLowerCase()
  const group = options.folder && options.folder !== 'unfiled' ? descendants(folders, options.folder) : null
  const start = options.from ? new Date(options.from + 'T00:00:00').getTime() : -Infinity
  const end = options.to ? new Date(options.to + 'T23:59:59.999').getTime() : Infinity
  return rows.filter(row => {
    const { note, task, meta, time } = row
    if ((filter === 'notes' && !note) || (filter === 'tasks' && !task)) return false
    if (filter === 'active' && (!task || !isRunning(task))) return false
    if (filter === 'paused' && task?.status !== 'paused') return false
    if (filter === 'favorites' && !meta?.favorite) return false
    if (options.folder === 'unfiled' && (!note || meta?.folder_id)) return false
    if (group && (!meta?.folder_id || !group.has(meta.folder_id))) return false
    if (options.tag && !meta?.tags.some(tag => tag.toLowerCase() === options.tag.toLowerCase())) return false
    if (options.model && options.model !== (note?.model ?? task?.model)) return false
    if (options.type && options.type !== noteType(row)) return false
    if ((options.from || options.to) && (Date.parse(time) < start || Date.parse(time) > end)) return false
    return !term || [note?.title, note?.model ?? task?.model, task?.title, noteType(row), task?.url, meta?.url,
      platformName(task?.url ?? meta?.url ?? ''), ...(meta?.tags ?? []), note?.content]
      .some((field) => field?.toLowerCase().includes(term))
  })
}

export function groupVersions(rows: Entry[], group: boolean) {
  const versions = new Map<string, Entry[]>()
  for (const row of rows) {
    const url = row.meta?.url || row.task?.url || /^视频来源：<([^>\r\n]+)>/.exec(row.note?.content ?? '')?.[1]
    const match = group && row.note && url && /^https?:\/\/(?:www\.|m\.)?bilibili\.com\/video\/(BV\w{10}|av\d+)\/?(?:[?#]|$)/.exec(url)
    let key = row.id
    if (match && url) {
      const part = new URL(url).searchParams.get('p') || '1'
      if (/^[1-9]\d*$/.test(part)) key = match[1] + ':' + part
    } else if (group && row.note && url && (videoUrl(url) || isLocalMedia(row.meta?.url || row.task?.url))) {
      key = url
    }
    const existing = versions.get(key)
    if (existing && row.meta?.primary) existing.unshift(row)
    else if (existing) existing.push(row)
    else versions.set(key, [row])
  }
  return Array.from(versions.values())
}

export function selectedNote(row: Entry): Selected {
  if (!row.note) throw new Error('只能选择已保存的笔记。')
  return { id: row.note.id, expected_updated_at: row.note.updated_at, revision: row.meta?.revision ?? 0 }
}

export function splitTags(text: string) {
  const tags = new Map<string, string>()
  for (const part of text.split(/[,，、]/)) {
    const tag = part.trim()
    if (tag && !tags.has(tag.toLowerCase())) tags.set(tag.toLowerCase(), tag)
  }
  return [...tags.values()]
}
