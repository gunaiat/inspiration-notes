export interface Note {
  id: string
  model?: string | null
  title: string
  content: string
  created_at: string
  updated_at: string
}

export interface NoteInput {
  title: string
  content: string
  model?: string
}

export interface VideoSource {
  title: string
  url: string
  transcript: string
  duration: number
  kind: 'captions' | 'asr' | 'legacy'
  template_id: string
  detail?: 'concise' | 'standard' | 'deep' | null
  prompt_version?: number | null
  version: number
  precise: boolean
}

async function request<T>(accountEmail: string, path: string, options?: RequestInit): Promise<T> {
  let response: Response
  try {
    const headers = new Headers(options?.headers)
    headers.set('X-Expected-Account', accountEmail)
    response = await fetch(path, { ...options, headers, credentials: 'same-origin' })
  } catch {
    throw new Error('无法连接服务，请确认后端已启动。')
  }
  if (!response.ok) {
    if (response.status === 401) throw new Error('登录已失效。当前草稿仍保留，请先导出或复制内容，再退出并重新登录。')
    if (response.status === 403) throw new Error('当前账号或访问环境已发生变化。草稿仍保留，请先导出或复制，再退出并重新登录。')
    if (response.status === 404) throw new Error('笔记不存在，可能已被删除。')
    if (response.status === 409) {
      const details: unknown = await response.json().catch(() => null)
      if (details && typeof details === 'object' && 'detail' in details && details.detail === 'Account changed') {
        throw new Error('当前账号已在其他页面切换。草稿仍保留，请先导出或复制，再退出并重新登录。')
      }
      if (path.endsWith('/source')) throw new Error('原文已在其他页面修改。请复制当前内容，重开笔记后再校对。')
      throw new Error('这篇笔记已在其他页面修改。当前草稿仍保留，请先复制内容，再刷新页面查看最新版本。')
    }
    if (response.status === 422 && path.endsWith('/source')) throw new Error('请填写一条不含时间戳的字幕，原文总长不能超过 24 万字。')
    if (response.status === 422) throw new Error('笔记内容无效，请检查标题和正文长度。')
    throw new Error(`请求失败（${response.status}），请稍后重试。`)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

const json = (method: string, input: object): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(input),
})

export const notesApi = {
  get: (account: string, id: string, signal?: AbortSignal) => request<Note>(account, '/api/notes/' + encodeURIComponent(id), { signal, cache: 'no-store' }),
  correct: (account: string, id: string, version: number, index: number, text: string) =>
    request<VideoSource>(account, '/api/notes/' + encodeURIComponent(id) + '/source',
      json('PATCH', { expected_version: version, index, text })),
  source: (account: string, id: string, signal?: AbortSignal) =>
    request<VideoSource | null>(account, '/api/notes/' + encodeURIComponent(id) + '/source', { signal, cache: 'no-store' }),
  list: (account: string, signal?: AbortSignal) => request<Note[]>(account, '/api/notes', { signal }),
  create: (account: string, input: NoteInput) => request<Note>(account, '/api/notes', json('POST', input)),
  update: (account: string, id: string, input: NoteInput, expectedUpdatedAt: string) => request<Note>(account, `/api/notes/${encodeURIComponent(id)}`, json('PUT', { ...input, expected_updated_at: expectedUpdatedAt })),
  remove: (account: string, id: string, expectedUpdatedAt: string) => request<void>(account, `/api/notes/${encodeURIComponent(id)}?${new URLSearchParams({ expected_updated_at: expectedUpdatedAt })}`, { method: 'DELETE' }),
  legacyCount: (account: string, signal?: AbortSignal) => request<{ count: number }>(account, '/api/notes/legacy-count', { signal }),
  importLegacy: (account: string) => request<{ imported: number }>(account, '/api/notes/import-legacy', { method: 'POST' }),
}
