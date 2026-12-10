export interface Task {
  id: string
  url: string
  status: 'awaiting_integration'
  created_at: string
}

async function request<T>(account: string, path: string, options?: RequestInit): Promise<T> {
  let response: Response
  try {
    const headers = new Headers(options?.headers)
    headers.set('X-Expected-Account', account)
    response = await fetch(path, { ...options, headers, credentials: 'same-origin' })
  } catch {
    throw new Error('无法连接服务。请刷新列表确认操作结果后再重试。')
  }
  if (!response.ok) {
    if (response.status === 401) throw new Error('登录已失效，请重新登录。')
    if (response.status === 403 || response.status === 409) throw new Error('当前账号或访问环境已发生变化，请重新登录。')
    if (response.status === 404) throw new Error('任务不存在或已被删除，请刷新列表。')
    if (response.status === 422) throw new Error('链接无效，请检查 B 站视频链接。')
    throw new Error(`请求失败（${response.status}），请稍后重试。`)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

export const tasksApi = {
  list: (account: string, signal?: AbortSignal) => request<Task[]>(account, '/api/tasks', { signal }),
  create: (account: string, url: string) => request<Task>(account, '/api/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url }) }),
  remove: (account: string, id: string) => request<void>(account, `/api/tasks/${encodeURIComponent(id)}`, { method: 'DELETE' }),
}
