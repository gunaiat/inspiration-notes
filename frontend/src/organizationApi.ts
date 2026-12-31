export interface Folder {
  id: string
  parent_id: string | null
  name: string
  version: number
}

export interface OrganizationItem {
  id: string
  folder_id: string | null
  favorite: boolean
  pinned: boolean
  primary?: boolean
  tags: string[]
  revision: number
  url?: string | null
  template_id?: string | null
  detail?: string | null
  prompt_version?: number | null
}

export interface Organization {
  folders: Folder[]
  items: OrganizationItem[]
}

export interface Changes {
  folder_id?: string | null
  favorite?: boolean
  pinned?: boolean
  tags?: string[]
  tag_mode?: 'set' | 'add' | 'remove'
}

export interface Selected {
  id: string
  expected_updated_at: string
  revision: number
}

export function folderOptions(folders: Folder[]) {
  const children = new Map<string | null, Folder[]>()
  for (const folder of folders) {
    const siblings = children.get(folder.parent_id) ?? []
    siblings.push(folder)
    children.set(folder.parent_id, siblings)
  }
  const results: (Folder & { path: string; depth: number })[] = []
  function visit(parent: Folder | null, path: string, depth: number) {
    for (const folder of children.get(parent?.id ?? null) ?? []) {
      const full = path ? path + ' / ' + folder.name : folder.name
      results.push({ ...folder, path: full, depth })
      visit(folder, full, depth + 1)
    }
  }
  visit(null, '', 0)
  return results
}

export function descendants(folders: Folder[], root: string) {
  const ids = new Set([root])
  for (const folder of folderOptions(folders)) {
    if (folder.parent_id && ids.has(folder.parent_id)) ids.add(folder.id)
  }
  return ids
}

const conflicts: Record<string, string> = {
  'Account changed': '账号已在其他页面切换，请刷新页面。',
  'Duplicate folder': '同一层级已存在同名文件夹。',
  'Folder cycle': '不能将文件夹移到自身或其子文件夹中。',
  'Folder has children': '请先移走或删除子文件夹。',
  'Folder changed': '文件夹已在其他页面修改，请刷新后重试。',
  'Too many tags': '每篇笔记最多可添加 30 个标签。',
}

async function request<T>(account: string, path: string, method: string, body?: object, signal?: AbortSignal): Promise<T> {
  signal?.throwIfAborted()
  const headers = new Headers({ 'X-Expected-Account': account })
  if (body) headers.set('Content-Type', 'application/json')
  let response: Response
  try {
    response = await fetch('/api/organization' + path, {
      method, headers, body: body && JSON.stringify(body), signal, credentials: 'same-origin', cache: 'no-store',
    })
  } catch {
    signal?.throwIfAborted()
    throw new Error('无法连接笔记服务，请刷新列表确认结果。')
  }
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    const hint = error?.detail
    if (typeof hint === 'string' && Object.hasOwn(conflicts, hint)) throw new Error(conflicts[hint])
    if (response.status === 401) throw new Error('登录已失效，请重新登录。')
    if (response.status === 404 || response.status === 409) throw new Error('笔记或文件夹已变更，请刷新后重试。')
    if (response.status === 422) throw new Error('请检查文件夹名称、标签和所选笔记数量。')
    throw new Error('操作失败，请刷新后重试。')
  }
  if (response.status === 204) return undefined as T
  if (path === '/export') return await response.blob() as T
  return response.json()
}

const folderPath = (id: string) => '/folders/' + encodeURIComponent(id)

export const organizationApi = {
  folders: (account: string, signal?: AbortSignal) => request<Folder[]>(account, '/folders', 'GET', undefined, signal),
  list: (account: string, signal?: AbortSignal) => request<Organization>(account, '', 'GET', undefined, signal),
  saveFolder: (account: string, name: string, parent_id: string | null, folder?: Folder) =>
    request<Folder>(account, folder ? folderPath(folder.id) : '/folders', folder ? 'PUT' : 'POST',
      { name, parent_id, version: folder?.version }),
  removeFolder: (account: string, folder: Folder) =>
    request<void>(account, folderPath(folder.id) + '?version=' + folder.version, 'DELETE'),
  change: (account: string, notes: Selected[], changes: Changes) =>
    request<void>(account, '/notes', 'PATCH', { notes, ...changes }),
  remove: (account: string, notes: Selected[]) => request<void>(account, '/delete', 'POST', { notes }),
  export: (account: string, notes: Selected[], signal?: AbortSignal) =>
    request<Blob>(account, '/export', 'POST', { notes }, signal),
}
