import type { NoteTemplate } from './noteTemplates'

export interface SavedTemplate extends NoteTemplate {
  created_at: string
  updated_at: string
}

type TemplateInput = Pick<NoteTemplate, 'name' | 'content'>

async function request<T>(account: string, path: string, options?: RequestInit): Promise<T> {
  const headers = new Headers(options?.headers)
  headers.set('X-Expected-Account', account)
  let response: Response
  try {
    response = await fetch('/api/templates' + path, { ...options, headers, credentials: 'same-origin' })
  } catch {
    throw new Error('无法连接服务，请检查网络后重试。')
  }
  if (!response.ok) {
    if (response.status === 401) throw new Error('登录已失效，请先复制未保存的内容，再重新登录。')
    if (response.status === 404) throw new Error('模板已不存在，请刷新列表。')
    const details = await response.json().catch(() => null)
    if (details?.detail === 'Account changed') throw new Error('其他页面已切换账号，请先复制未保存的内容，再刷新页面确认账号。')
    if (response.status === 403) throw new Error('当前访问环境已变化，请先复制未保存的内容，再重新登录。')
    if (response.status === 409) throw new Error('此模板已在其他页面修改，请先复制未保存的内容，再刷新列表。')
    if (response.status === 422) throw new Error('请检查模板名称、正文长度和原文占位符。')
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

export const templatesApi = {
  list: (account: string, signal?: AbortSignal) => request<SavedTemplate[]>(account, '', { signal }),
  create: (account: string, input: TemplateInput) => request<SavedTemplate>(account, '', json('POST', input)),
  update: (account: string, template: SavedTemplate, input: TemplateInput) =>
    request<SavedTemplate>(account, '/' + encodeURIComponent(template.id), json('PUT', { ...input, expected_updated_at: template.updated_at })),
  remove: (account: string, template: SavedTemplate) =>
    request<void>(account, `/${encodeURIComponent(template.id)}?${new URLSearchParams({ expected_updated_at: template.updated_at })}`, { method: 'DELETE' }),
}
