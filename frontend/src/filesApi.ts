export interface LibraryFile {
  id: string
  name: string
  size: number
  created_at: string
  updated_at: string
}

async function request(account: string, path: string, options?: RequestInit): Promise<Response> {
  const headers = new Headers(options?.headers)
  headers.set('X-Expected-Account', account)
  let response: Response
  try {
    response = await fetch('/api/files' + path, {
      ...options, headers, credentials: 'same-origin', cache: 'no-store',
    })
  } catch {
    throw new Error('无法连接服务，请刷新列表确认操作结果后再重试。')
  }
  if (response.ok) return response
  if (response.status === 401) throw new Error('登录已失效，请重新登录。')
  if (response.status === 403) throw new Error('当前访问环境已变化，请重新登录。')
  if (response.status === 404) throw new Error('文件不存在或已被删除，请刷新列表。')
  if (response.status === 409) {
    const details = await response.json().catch(() => null)
    if (details?.detail === 'Account changed') throw new Error('其他页面已切换账号，请刷新页面确认当前账号。')
    throw new Error('文件已在其他页面修改，请刷新列表后重试。')
  }
  if (response.status === 413) throw new Error(`文件超过 ${uploadLimit(response)} MB，请分段上传。`)
  if (response.status === 422) throw new Error('文件名或文件内容无效，请使用 UTF-8 编码的 SRT、VTT 或 TXT 文件。')
  throw new Error(`文件请求失败（${response.status}），请稍后重试。`)
}

function uploadLimit(response: Response) {
  const value = Number(response.headers.get('X-Upload-Limit-MB'))
  return Number.isInteger(value) && value >= 1 && value <= 4 ? value : 4
}

const filePath = (file: LibraryFile) => '/' + encodeURIComponent(file.id)

export const filesApi = {
  async list(account: string, signal?: AbortSignal): Promise<{ items: LibraryFile[]; limitMB: number }> {
    const response = await request(account, '', { signal })
    return { items: await response.json(), limitMB: uploadLimit(response) }
  },
  async upload(account: string, file: File, name: string): Promise<LibraryFile> {
    const response = await request(account, '', {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream', 'X-File-Name': encodeURIComponent(name) },
      body: file,
    })
    return response.json()
  },
  async read(account: string, file: LibraryFile, signal?: AbortSignal): Promise<File> {
    const response = await request(account, filePath(file), { signal })
    const bytes = await response.blob()
    if (bytes.size !== file.size) throw new Error('读取的文件大小不符，请刷新列表后重试。')
    return new File([bytes], file.name, { type: 'application/octet-stream' })
  },
  async rename(account: string, file: LibraryFile, name: string): Promise<LibraryFile> {
    const response = await request(account, filePath(file), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, expected_updated_at: file.updated_at }),
    })
    return response.json()
  },
  async remove(account: string, file: LibraryFile): Promise<void> {
    const query = new URLSearchParams({ expected_updated_at: file.updated_at })
    await request(account, filePath(file) + '?' + query, { method: 'DELETE' })
  },
}
