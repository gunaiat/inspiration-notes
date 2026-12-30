import type { Preferences, WritingStyle } from './generationPreferences.js'
import type { Segment } from './videoSelection.js'
import { isInspection, isQuality, type Quality } from './sourceInspection.js'

export { isQuality, type Quality }
export type { Inspection } from './sourceInspection.js'

export const taskStatusNames = {
  awaiting_integration: '已收藏',
  resolving: '正在解析视频',
  transcribing: '正在转写音频',
  generating: '正在生成笔记',
  completed: '已完成',
  failed: '生成失败',
  cancelled: '已取消',
  paused: '已暂停',
}

export const stageNames = {
  resolve: '解析来源', download: '下载媒体', split: '提取音轨',
  transcribe: '语音转写', write: '撰写笔记', merge: '整合章节', save: '保存笔记',
}

export interface Stage {
  stage: keyof typeof stageNames
  seconds: number
  done?: number
  total?: number
}

export function stageProgress(stage: Stage, live: boolean) {
  const { done, total, seconds } = stage
  if (done == null) return {}
  const unit = (n: number) => stage.stage === 'download' ? (n / 1048576).toFixed(1) + ' MiB' : n + ' 段'
  if (!total || done > total) return { count: unit(done) }
  const percent = Math.floor(100 * done / total)
  const remaining = live && seconds >= 3 && done > 0 && done < total
    ? Math.ceil(seconds * (total - done) / done) : undefined
  return { count: unit(done) + ' / ' + unit(total), percent, remaining }
}

export interface Task {
  id: string
  url: string
  status: keyof typeof taskStatusNames
  created_at: string
  title?: string
  model?: string
  note_type?: string
  template_id?: string
  note_id?: string
  message?: string
  resumable?: boolean
  elapsed_seconds?: number
  total_tokens?: number
  usage_incomplete?: boolean
  completed_asr?: number
  completed_chapters?: number
  stages?: Stage[]
  asr_model?: string
  error_code?: string
  needs_file?: boolean
  batch?: boolean
}

export interface GenerateTaskInput {
  url: string
  note_type: string
  template_id: string
  template: string
  instructions: string
  source_note_id?: string
  source_mode?: string
  ranges?: Segment[]
  glossary?: string
  expected_source_version?: number
  fresh_audio?: boolean
  model_mode?: 'default' | 'system' | 'personal'
  detail?: Preferences['detail']
  prompt_version?: 1 | 2 | 3
  writing?: WritingStyle
  cache_mode?: 'auto' | 'only' | 'refresh'
  supplement?: {
    media_url?: string
    public_captions?: boolean
    subtitle?: string
    title: string
    author: string
    cover: string
    duration: number
  }
  repair_ranges?: Segment[]
}

export interface TranscriptChoices {
  tracks: { id: string; language: string; automatic: boolean; sample: string }[]
  saved: { note_id: string; title: string; kind: 'captions' | 'asr'; version: number; sample: string }[]
  error: string
}
export interface Dictionary { glossary: string; revision: number }

export interface VideoPreview {
  url: string
  title: string
  author: string
  cover: string
  part: number
  duration: number
  parts: { part: number; title: string; duration: number; url: string }[]
  notes: { id: string; title: string; updated_at: string; model: string | null; template_id: string }[]
  cache: 'full' | 'source' | 'none'
  cache_model: string | null
  offline: boolean
}

// On first generation the server resolves and stores the submitted short/av alias itself.
// A previewed snapshot is addressed directly, including when a redirect is no longer reachable.
export function generationLink(link: string, preview?: VideoPreview) {
  return preview && preview.cache !== 'none' ? preview.url : link
}

function isPreview(value: unknown): value is VideoPreview {
  if (!value || typeof value !== 'object') return false
  const p = value as VideoPreview
  return [p.title, p.author, p.cover, p.url].every((field) => typeof field === 'string')
    && Number.isInteger(p.part) && p.part > 0 && Number.isFinite(p.duration) && p.duration >= 0 && typeof p.offline === 'boolean'
    && ['full', 'source', 'none'].includes(p.cache) && (p.cache_model === null || typeof p.cache_model === 'string')
    && Array.isArray(p.parts) && p.parts.every((part) => part && Number.isInteger(part.part)
      && part.part > 0 && Number.isFinite(part.duration) && part.duration >= 0 && typeof part.title === 'string' && typeof part.url === 'string')
    && p.parts.some(part => part.part === p.part && part.url === p.url && part.duration === p.duration)
    && Array.isArray(p.notes) && p.notes.every((note) => note && typeof note.title === 'string'
      && typeof note.id === 'string' && typeof note.updated_at === 'string' && typeof note.template_id === 'string'
      && (note.model === null || typeof note.model === 'string'))
}

export function isRunning(task: Task) {
  return task.status === 'resolving' || task.status === 'transcribing' || task.status === 'generating'
}

export function taskMetrics(task: Task) {
  const metrics: string[] = []
  if (task.elapsed_seconds != null) {
    const minutes = Math.floor(task.elapsed_seconds / 60)
    metrics.push('用时 ' + (minutes ? minutes + ' 分 ' : '') + Math.floor(task.elapsed_seconds % 60) + ' 秒')
  }
  if (task.completed_asr) metrics.push('已转写 ' + task.completed_asr + ' 段')
  if (task.completed_chapters) metrics.push('已整理 ' + task.completed_chapters + ' 段')
  if (task.total_tokens) metrics.push(task.total_tokens.toLocaleString('zh-CN') + ' Token')
  if (task.usage_incomplete) metrics.push('用量不完整')
  return metrics.join(' · ')
}

export function confirmResume() {
  return window.confirm('沿用上次的模板和模型，从已保存的进度继续？已扣的应用额度不会重复扣除。未完成的请求可能由服务商再次计费。')
}

const httpErrors: Record<number, string> = {
  401: '登录已失效，请重新登录。',
  403: '当前访问环境已变化，请从本机访问。',
  404: '任务不存在或已被删除，请刷新列表。',
  413: '提交的内容过长，请精简模板或补充要求。',
  422: '请检查视频链接、笔记类型和提示词格式。',
  429: '当前账号已达到调用上限，请联系管理员调整额度。',
  503: '无法读取生成模型配置，请检查模型设置。',
}

function isTask(value: unknown): value is Task {
  if (!value || typeof value !== 'object') return false
  const item = value as Record<string, unknown>
  return typeof item.id === 'string' && typeof item.url === 'string' && typeof item.created_at === 'string'
    && typeof item.status === 'string' && Object.hasOwn(taskStatusNames, item.status)
    && ['resumable', 'usage_incomplete', 'needs_file', 'batch'].every((key) => item[key] == null || typeof item[key] === 'boolean')
    && (item.stages == null || Array.isArray(item.stages) && item.stages.every(s => s && Object.hasOwn(stageNames, s.stage)
      && Number.isInteger(s.seconds) && s.seconds >= 0 && [s.done, s.total].every(n => n == null || Number.isInteger(n) && n >= 0)))
    && ['elapsed_seconds', 'total_tokens', 'completed_asr', 'completed_chapters']
      .every((key) => item[key] == null || typeof item[key] === 'number' && item[key] >= 0)
    && ['title', 'model', 'asr_model', 'error_code', 'note_type', 'template_id', 'note_id', 'message'].every((key) => item[key] == null || typeof item[key] === 'string')
}

async function request<T>(account: string, path: string, options: RequestInit, valid: (value: unknown) => value is T): Promise<T> {
  options.signal?.throwIfAborted()
  let response: Response
  try {
    const headers = new Headers(options.headers)
    headers.set('X-Expected-Account', account)
    response = await fetch('/api/tasks' + path, { ...options, headers, credentials: 'same-origin', cache: 'no-store' })
  } catch {
    options.signal?.throwIfAborted()
    throw new Error('无法连接服务。请刷新列表确认操作结果后再重试。')
  }
  if (!response.ok) {
    if ((path === '/preview' || path === '/inspect-subtitle') && response.status === 422) {
      const reason = await response.json().catch(() => null)
      throw new Error(typeof reason?.detail === 'string' ? reason.detail :
        path === '/inspect-subtitle' ? '请检查字幕内容和所选区间。' : '无法读取视频信息。')
    }
    if (path === '/generate' && response.status === 404) throw new Error('未找到原笔记，请检查笔记是否已删除。')
    if (response.status === 409) {
      const details = await response.json().catch(() => null)
      if (details?.detail === 'Account changed') throw new Error('其他页面已切换账号，请刷新页面确认当前账号。')
      if (details?.detail === 'Local media unavailable') throw new Error('临时文件已清理或过期，请重新导入。')
      if (details?.detail === 'Attachment mismatch') throw new Error('文件内容与原任务不一致，请移除后重新导入。')
      if (details?.detail === 'Local media busy') throw new Error('文件正在使用，请等待当前任务完成。')
      if (details?.detail === 'Model changed') throw new Error('模型设置已在其他页面变更，请确认当前模型后重新生成。')
      if (details?.detail === 'Source unavailable') throw new Error('原文不可用或分 P 不匹配，请核对原笔记或选择重新解析。')
      if (details?.detail === 'Empty selection') throw new Error('所选范围内没有字幕，请调整时间或重新转写。')
      if (details?.detail === 'Source changed') throw new Error('所选原文已被修改，请重新检测并选择原文。')
      if (details?.detail === 'Dictionary changed') throw new Error('词典已在其他页面更新，请重新读取后再保存。')
      if (details?.detail === 'Cache unavailable') throw new Error('缓存已不可用，本次未扣额度。请重新检查后再试。')
      throw new Error('任务正在处理或状态已变化，请刷新任务记录。')
    }
    throw new Error(httpErrors[response.status] ?? `请求失败（${response.status}），请稍后重试。`)
  }
  const value: unknown = response.status === 204 ? undefined : await response.json().catch(() => null)
  options.signal?.throwIfAborted()
  if (!valid(value)) throw new Error('任务数据无效，请刷新任务记录。')
  return value
}

function dictionary(data: unknown): data is Dictionary {
  const d = data as Dictionary
  return !!d && typeof d.glossary === 'string' && Number.isInteger(d.revision)
}

export const tasksApi = {
  inspect: (account: string, url: string, ranges: Segment[], signal: AbortSignal,
    { preferredOnly = false, refresh = false } = {}) =>
    request(account, '/inspect', {
      method: 'POST', signal, headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url, ranges, preferred_only: preferredOnly || undefined, refresh: refresh || undefined }),
    }, isInspection),
  tracks: (account: string, url: string, ranges: Segment[], signal: AbortSignal) =>
    request(account, '/tracks', {
      method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url, ranges }),
    }, (data): data is TranscriptChoices => {
      const d = data as TranscriptChoices
      return !!d && Array.isArray(d.tracks) && Array.isArray(d.saved) && typeof d.error === 'string'
    }),
  inspectSubtitle: (account: string, text: string, duration: number, ranges: Segment[], signal: AbortSignal) =>
    request(account, '/inspect-subtitle', {
      method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text, duration, ranges }),
    }, (data): data is { sample: string; duration: number; quality: Quality } => {
      const d = data as { sample: string; duration: number; quality: Quality }
      return !!d && typeof d.sample === 'string' && Number.isInteger(d.duration) && d.duration > 0 && isQuality(d.quality)
    }),
  glossary: (account: string, signal?: AbortSignal) =>
    request(account, '/glossary', { method: 'GET', signal }, dictionary),
  saveGlossary: (account: string, input: Dictionary) =>
    request(account, '/glossary', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(input),
    }, dictionary),
  async list(account: string, signal?: AbortSignal) {
    const items = await request(account, '', { method: 'GET', signal }, (data): data is Task[] => Array.isArray(data) && data.every(isTask))
    // Older servers kept placeholder tasks after deleting a note.
    return items.filter((task) => !(task.status === 'completed' && !task.note_id && task.message === '笔记已删除'))
  },
  get: (account: string, id: string, signal?: AbortSignal) =>
    request(account, '/' + encodeURIComponent(id), { method: 'GET', signal }, isTask),
  preview: (account: string, { url, note_type, template_id, template, instructions, model_mode, detail, prompt_version, writing, source_mode, ranges }: GenerateTaskInput, modelVersion: number, signal: AbortSignal) =>
    request(account, '/preview', {
      method: 'POST', signal,
      headers: { 'Content-Type': 'application/json', 'X-Expected-Model-Version': String(modelVersion) },
      body: JSON.stringify({ url, note_type, template_id, template, instructions, model_mode, detail, prompt_version, writing, source_mode, ranges }),
    }, isPreview),
  generate: (account: string, { url, note_type, template_id, template, instructions, source_note_id, model_mode, detail, prompt_version, writing, cache_mode, source_mode, ranges, glossary, expected_source_version, fresh_audio, supplement, repair_ranges }: GenerateTaskInput, modelVersion: number) =>
    request(account, '/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Expected-Model-Version': String(modelVersion) },
      body: JSON.stringify({ url, note_type, template_id, template, instructions, source_note_id, model_mode, detail, prompt_version, writing, cache_mode, source_mode, ranges, glossary, expected_source_version, fresh_audio, supplement, repair_ranges }),
    }, isTask),
  pause: (account: string, id: string) =>
    request(account, '/' + encodeURIComponent(id) + '/pause', { method: 'POST' }, isTask),
  resume: (account: string, id: string, attachment?: string) =>
    request(account, '/' + encodeURIComponent(id) + '/resume', {
      method: 'POST', ...(attachment && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ attachment }) }),
    }, isTask),
  cancel: (account: string, id: string) =>
    request(account, `/${encodeURIComponent(id)}/cancel`, { method: 'POST' }, isTask),
  remove: (account: string, id: string) =>
    request(account, '/' + encodeURIComponent(id), { method: 'DELETE' }, (data): data is void => data === undefined),
}
