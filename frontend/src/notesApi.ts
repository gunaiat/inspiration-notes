export interface Note {
  id: string
  title: string
  content: string
  created_at: string
  updated_at: string
}

export interface NoteInput {
  title: string
  content: string
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, options)
  } catch {
    throw new Error('无法连接服务，请确认后端已启动。')
  }
  if (!response.ok) {
    if (response.status === 404) throw new Error('笔记不存在，可能已被删除。')
    if (response.status === 409) throw new Error('这篇笔记已在其他页面修改。当前草稿仍保留，请先复制内容，再刷新页面查看最新版本。')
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
  list: (signal?: AbortSignal) => request<Note[]>('/api/notes', { signal }),
  create: (input: NoteInput) => request<Note>('/api/notes', json('POST', input)),
  update: (id: string, input: NoteInput, expectedUpdatedAt: string) => request<Note>(`/api/notes/${encodeURIComponent(id)}`, json('PUT', { ...input, expected_updated_at: expectedUpdatedAt })),
  remove: (id: string, expectedUpdatedAt: string) => request<void>(`/api/notes/${encodeURIComponent(id)}?${new URLSearchParams({ expected_updated_at: expectedUpdatedAt })}`, { method: 'DELETE' }),
}
