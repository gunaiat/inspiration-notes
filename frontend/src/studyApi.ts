import type { Note } from './notesApi.js'
import type { Course } from './courseApi.js'

export type StudyNote = Pick<Note, 'id' | 'title' | 'updated_at'>
export interface StudyInput {
  count: number
  note_ids?: string[]
  expected_revisions?: string[]
  course_id?: string
  expected_sources?: string
}

export async function studySources(account: string, signal: AbortSignal): Promise<StudyNote[]> {
  const response = await fetch('/api/study/sources', {
    headers: { 'X-Expected-Account': account }, signal, credentials: 'same-origin', cache: 'no-store',
  }).catch(() => {
    signal.throwIfAborted()
    throw new Error('无法连接学习中心，请检查本地服务。')
  })
  if ([401, 409].includes(response.status)) throw new Error('登录状态已变化，请刷新页面。')
  const items = await response.json().catch(() => null)
  signal.throwIfAborted()
  if (!response.ok || !Array.isArray(items) || !items.every(item => item &&
    [item.id, item.title, item.updated_at].every(field => typeof field === 'string'))) {
    throw new Error('无法读取笔记，请刷新后重试。')
  }
  return items
}

export function studyInput(count: number, notes: StudyNote[], selected: string[], course?: Course): StudyInput {
  if (!Number.isInteger(count) || count < 1 || count > 20) throw new Error('数量应为 1 到 20 的整数。')
  if (course) {
    if (!course.lessons.some(item => item.note_id)) throw new Error('这门课程还没有笔记。')
    return { count, course_id: course.id, expected_sources: course.sources_version }
  }
  if (!selected.length || selected.length > 100 || new Set(selected).size !== selected.length)
    throw new Error('请选择 1 到 100 篇笔记。')
  const versions = new Map(notes.map(n => [n.id, n.updated_at]))
  return { count, note_ids: selected, expected_revisions: selected.map(id => {
    const version = versions.get(id)
    if (!version) throw new Error('部分笔记已删除，请重新选择。')
    return version
  }) }
}
