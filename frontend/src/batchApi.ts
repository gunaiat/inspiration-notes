import { extractVideoLink, supportedLink } from './videoLink.js'
import { tasksApi, taskStatusNames, type GenerateTaskInput, type Inspection, type Task } from './tasksApi.js'
import { unavailable } from './sourceInspection.js'

export interface BatchPart {
  url: string
  title: string
  existing: boolean
  free: boolean
  source_cached?: boolean
  part: number
  duration: number
  selected: boolean
}

export interface Batch {
  id: string
  paused: boolean
  items: (Pick<Task, 'id' | 'title' | 'url' | 'note_id' | 'model' | 'message' | 'note_type'> & {
    free: boolean
    status: Task['status'] | 'queued'
  })[]
}

export type QueueAction = 'pause' | 'resume' | 'cancel' | 'retry'

export function batchLinks(input: string) {
  const urls = new Set<string>()
  const invalid: number[] = []
  input.split(/\r?\n/).forEach((raw, index) => {
    if (!raw.trim()) return
    const links = raw.match(/https?:\/\/[^\s<>"'，。！、；【】（）]+/gi) ?? raw.trim().split(/[\s,，]+/)
    for (const value of links) {
      const link = extractVideoLink(value)
      if (supportedLink(link)) urls.add(link)
      else { invalid.push(index + 1); break }
    }
  })
  return { urls: [...urls], invalid }
}

export function mergeParts(groups: BatchPart[][]) {
  const unique = new Map<string, BatchPart>()
  for (const part of groups.flat()) {
    const old = unique.get(part.url)
    unique.set(part.url, { ...part, selected: part.selected || !!old?.selected })
  }
  return [...unique.values()]
}

export interface PartCheck {
  status: Inspection['status']
  gaps: boolean
}

export function allowed(part: BatchPart, skip: boolean, check?: PartCheck) {
  return part.duration <= 7200 && (!skip || !part.existing)
    && (part.free || part.source_cached || !unavailable(check?.status))
}

export function canRecheck(part: BatchPart, skip: boolean, check?: PartCheck) {
  return !part.free && !part.source_cached && allowed(part, skip)
    && (check?.status === 'unknown' || unavailable(check?.status))
}

// Share both slots with manual retries. A retry gets the next free slot without
// cancelling either in-flight request or waiting behind the entire batch.
export function inspectionPool() {
  const waiting: (() => void)[] = []
  let active = 0
  return async (work: () => Promise<void>, priority: boolean) => {
    if (active < 2) active++
    else await new Promise<void>(next => {
      if (priority) waiting.unshift(next)
      else waiting.push(next)
    })
    try { await work() } finally {
      const next = waiting.shift()
      if (next) next()
      else active--
    }
  }
}

// Only probe selected links. A large multi-part video may list hundreds of unselected pages.
export async function inspectParts(account: string, urls: string[], signal: AbortSignal,
  onResult: (url: string, check: PartCheck) => void, { pool = inspectionPool(), refresh = false } = {}) {
  const pending = [...new Set(urls)].slice(0, 100)
  await Promise.all(pending.map(url => pool(async () => {
    if (signal.aborted) return
    let check: PartCheck
    try {
      const result = await tasksApi.inspect(account, url, [], signal, { preferredOnly: true, refresh })
      const first = result.tracks[0]
      check = { status: result.status, gaps: !!first && !!result.quality[first.id]?.gaps.length }
    } catch {
      check = { status: 'unknown', gaps: false }
    }
    if (!signal.aborted) onResult(url, check)
  }, refresh && pending.length === 1)))
}

export function estimate(parts: BatchPart[]) {
  const free = parts.filter(item => item.free).length
  return { free, paid: parts.length - free }
}

export function running(item: Batch['items'][number]) {
  return ['resolving', 'transcribing', 'generating'].includes(item.status)
}

export function pending(batch?: Batch | null) {
  return !!batch?.items.some(item => running(item) || item.status === 'queued')
}

function validPart(part: BatchPart) {
  return part && typeof part.url === 'string' && supportedLink(part.url)
    && typeof part.title === 'string' && Number.isInteger(part.part) && part.part > 0
    && Number.isFinite(part.duration) && part.duration >= 0
    && (part.source_cached === undefined || typeof part.source_cached === 'boolean')
    && [part.selected, part.free, part.existing].every(field => typeof field === 'boolean')
}

async function request(account: string, path: string, data?: object, version?: number, signal?: AbortSignal) {
  const headers = new Headers({ 'X-Expected-Account': account })
  if (version !== undefined) headers.set('X-Expected-Model-Version', String(version))
  if (data) headers.set('Content-Type', 'application/json')
  const response = await fetch('/api/video-batches' + path, {
    method: data ? 'POST' : 'GET', signal, cache: 'no-store', credentials: 'same-origin', headers,
    body: data ? JSON.stringify(data) : undefined,
  }).catch(() => {
    signal?.throwIfAborted()
    throw new Error('无法连接批量服务，请刷新确认任务状态后再试。')
  })
  const result = await response.json().catch(() => undefined)
  signal?.throwIfAborted()
  if (!response.ok) {
    if (result?.detail === 'Account changed' || response.status === 401) throw new Error('登录状态已变化，请刷新页面。')
    if (result?.detail === 'Model changed') throw new Error('模型已更新，请重新检查后再试。')
    if (typeof result?.detail === 'string' && /[\u3400-\u9fff]/.test(result.detail)) throw new Error(result.detail)
    throw new Error('批量操作失败，请刷新页面确认队列状态。')
  }
  return result
}

function batch(data: Batch | null): Batch | null {
  if (data === null) return null
  if (!data || typeof data.id !== 'string' || typeof data.paused !== 'boolean'
    || !Array.isArray(data.items) || !data.items.every(item => item && typeof item.id === 'string'
      && typeof item.url === 'string' && (item.status === 'queued' || Object.hasOwn(taskStatusNames, item.status))
      && typeof item.free === 'boolean'
      && [item.title, item.message, item.model, item.note_id, item.note_type].every(field => field == null || typeof field === 'string'))) {
    throw new Error('队列数据无效，请刷新。')
  }
  return data
}

export const batchApi = {
  async preview(account: string, input: GenerateTaskInput, version: number, signal: AbortSignal): Promise<BatchPart[]> {
    const parts = await request(account, '/preview', input, version, signal)
    if (!Array.isArray(parts) || !parts.length || !parts.every(validPart)) throw new Error('未获取到有效的视频信息。')
    return parts
  },
  async create(account: string, options: GenerateTaskInput, parts: BatchPart[], version: number, folder?: string) {
    const items = parts.map(({ url, title, existing, free }) => ({ url, title, existing, free }))
    return batch(await request(account, '', {
      options: { ...options, url: items[0].url }, items, folder_id: folder || null,
    }, version))
  },
  async latest(account: string, signal: AbortSignal) {
    return batch(await request(account, '', undefined, undefined, signal))
  },
  async control(account: string, id: string, action: QueueAction) {
    return batch(await request(account, '/' + encodeURIComponent(id) + '/' + action, {}))
  },
}
