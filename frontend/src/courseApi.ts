import { events } from './aiApi.js'
import { noteSections } from './noteSections.js'
import type { Note } from './notesApi.js'

export interface Lesson {
  id: string
  title: string
  url: string | null
  note_id: string | null
  note_title: string | null
  completed: boolean
}

export interface Course {
  id: string
  title: string
  url: string | null
  updated_at: string
  last_lesson_id: string | null
  summary_note_id: string | null
  sources_version: string
  lessons: Lesson[]
}

export function courseStats(course: Course) {
  const lessons = course.lessons
  const completed = lessons.filter(l => l.completed).length
  const available = lessons.filter(l => l.note_id)
  const previous = available.find(l => l.id === course.last_lesson_id)
  // Completing a lesson should take the reader to the next available one.
  const resume = (previous?.completed
    ? available.slice(available.indexOf(previous) + 1).find(l => !l.completed)
    : previous) ?? available.find(l => !l.completed) ?? previous ?? available[0]
  return {
    completed, available, resume,
    percentage: lessons.length ? Math.floor(completed * 100 / lessons.length) : 0,
    missing: lessons.filter(l => !l.note_id && l.url),
    noteIds: [...new Set(available.map(l => l.note_id!))],
  }
}

const errors: Record<number, string> = {
  401: '登录已失效，请重新登录。', 403: '请从本机访问课程。',
  404: '课程或笔记已删除，请刷新后重试。', 409: '课程已在其他页面更新，请刷新后重试。',
  422: '请检查课程名、链接和所选笔记。', 429: '账号的 AI 额度已用完。', 503: '请先检查模型设置。',
}
function detail(value: unknown) {
  return typeof value === 'string' && value.length <= 300 && /[\u3400-\u9fff]/.test(value) ? value : undefined
}

async function request(account: string, path: string, method: string, input?: object, signal?: AbortSignal, version?: number) {
  signal?.throwIfAborted()
  const headers = new Headers({ 'X-Expected-Account': account })
  if (input) headers.set('Content-Type', 'application/json')
  if (version !== undefined) headers.set('X-Expected-Model-Version', String(version))
  const response = await fetch('/api/courses' + path, {
    method, headers, signal, body: input && JSON.stringify(input), credentials: 'same-origin', cache: 'no-store',
  }).catch(() => {
    signal?.throwIfAborted()
    throw new Error('无法连接课程服务，请检查网络并刷新确认。')
  })
  signal?.throwIfAborted()
  if (!response.ok) {
    const problem = (await response.json().catch(() => null))?.detail
    if (problem === 'Account changed') throw new Error('其他页面已切换账号，请刷新后重试。')
    if (problem === 'Model changed') throw new Error('模型设置已更改，请重新确认模型。')
    throw new Error(detail(problem) ?? errors[response.status] ?? '课程服务暂时不可用，请稍后再试。')
  }
  return response
}

const path = (id: string) => '/' + encodeURIComponent(id)
const nullable = (value: unknown) => value === null || typeof value === 'string'

function isCourse(value: unknown): value is Course {
  if (!value || typeof value !== 'object') return false
  const c = value as Course
  return [c.id, c.title, c.updated_at, c.sources_version].every(field => typeof field === 'string' && field.length > 0)
    && nullable(c.url) && nullable(c.last_lesson_id) && nullable(c.summary_note_id)
    && Array.isArray(c.lessons) && c.lessons.every(l => l && typeof l.id === 'string' && typeof l.title === 'string'
      && nullable(l.url) && nullable(l.note_id) && nullable(l.note_title) && typeof l.completed === 'boolean'
      && (!!l.url || !!l.note_id))
}

async function single(account: string, url: string, method: string, input?: object, signal?: AbortSignal): Promise<Course> {
  const course = await (await request(account, url, method, input, signal)).json().catch(() => null)
  signal?.throwIfAborted()
  if (!isCourse(course)) throw new Error('课程信息不完整，请刷新重试。')
  return course
}

export const courseApi = {
  async list(account: string, signal?: AbortSignal): Promise<Course[]> {
    const list = await (await request(account, '', 'GET', undefined, signal)).json().catch(() => null)
    signal?.throwIfAborted()
    if (!Array.isArray(list) || !list.every(isCourse)) throw new Error('课程目录不完整，请刷新重试。')
    return list
  },
  get: (account: string, id: string, signal?: AbortSignal) => single(account, path(id), 'GET', undefined, signal),
  create: (account: string, data: { title?: string; url?: string; note_ids?: string[] }) =>
    single(account, '', 'POST', data),
  update: (account: string, course: Course, data: { title?: string; order?: string[]; note_ids?: string[] }) =>
    single(account, path(course.id), 'PATCH', { ...data, expected_updated_at: course.updated_at }),
  sync: (account: string, id: string) => single(account, path(id) + '/sync', 'POST'),
  progress: (account: string, id: string, lessonId: string, input: { completed?: boolean; current?: boolean }) =>
    single(account, path(id) + '/lessons' + path(lessonId), 'PUT', input),
  async remove(account: string, course: Course) {
    await request(account, path(course.id) + '?' + new URLSearchParams({ expected_updated_at: course.updated_at }), 'DELETE')
  },
  async summarize(account: string, course: Course, modelVersion: number, signal: AbortSignal, onDelta: (text: string) => void) {
    const response = await request(account, path(course.id) + '/summary', 'POST',
      { expected_updated_at: course.updated_at, expected_sources: course.sources_version }, signal, modelVersion)
    if (!response.body || response.headers.get('Content-Type')?.split(';')[0].trim() !== 'application/x-ndjson') {
      void response.body?.cancel().catch(() => {})
      throw new Error('课程总结响应无效，请刷新确认。')
    }
    let size = 0
    for await (const event of events(response.body, signal)) {
      signal.throwIfAborted()
      if (event.type === 'delta' && typeof event.text === 'string') {
        size += event.text.length
        if (size > 128_000) throw new Error('课程总结过长，请缩小课程范围后重试。')
        onDelta(event.text)
      } else if (event.type === 'done' && typeof event.note_id === 'string' && event.note_id.trim()) {
        return event.note_id
      } else if (event.type === 'error') {
        throw new Error(detail(event.message) ?? '生成课程总结失败。')
      } else throw new Error('课程总结响应无效，请刷新确认。')
    }
    throw new Error('生成中断，请刷新并检查是否已保存总结。')
  },
}

// Fold note headings below the two course levels, leaving fenced code untouched.
function chapter(content: string) {
  const sections = noteSections(content)
  if (!sections.length) return content
  const min = sections.reduce((lowest, s) => Math.min(lowest, s.level), 6)
  const output: string[] = []
  let cursor = 0
  for (const section of sections) {
    const end = content.indexOf('\n', section.start)
    const line = content.slice(section.start, end === -1 ? undefined : end)
    const level = Math.min(6, section.level - min + 3)
    output.push(content.slice(cursor, section.start), '#'.repeat(level) + ' ' + section.title)
    // A Setext heading occupies two lines, an ATX heading just one.
    const last = /^ {0,3}#{1,6}(?:\s|$)/.test(line) ? end : content.indexOf('\n', end + 1)
    cursor = last === -1 ? content.length : last
  }
  return output.join('') + content.slice(cursor)
}

const plain = (title: string) => title.replace(/[\r\n]+/g, ' ').replace(/[\\*_[\]<>#`~]/g, '\\$&')
export function courseMarkdown(course: Course, notes: Pick<Note, 'id' | 'content'>[]) {
  const contents = new Map(notes.map(n => [n.id, n.content]))
  const toc: string[] = []
  const chapters = course.lessons.map((lesson, i) => {
    const title = plain(lesson.title)
    const content = lesson.note_id ? contents.get(lesson.note_id) : null
    if (content === undefined) throw new Error('有笔记已被删除，请刷新课程后重新导出。')
    const anchor = 'lesson-' + (i + 1)
    toc.push((i + 1) + '. [' + title + '](#' + anchor + ')' + (content === null ? '（暂无笔记）' : ''))
    const body = content === null ? '> 暂无笔记' : chapter(content.replace(/\r\n?/g, '\n'))
    return '<a id="' + anchor + '"></a>\n\n## ' + (i + 1) + '. ' + title + '\n\n' + body
  })
  return ['# ' + plain(course.title), '## 课程目录', toc.join('\n'), ...chapters].join('\n\n') + '\n'
}
