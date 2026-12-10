export interface Session {
  email: string
}

export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message)
    this.name = 'ApiError'
  }
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, { ...options, credentials: 'same-origin' })
  } catch {
    throw new ApiError(0, '无法连接服务，请确认后端已启动。')
  }
  if (!response.ok) {
    if (response.status === 400 && path.endsWith('/verify-code')) throw new ApiError(400, '验证码不正确或已过期，请重试。')
    if (response.status === 409 && path.endsWith('/logout')) throw new ApiError(409, '当前账号已在其他页面切换。请先导出或复制未保存的内容，再刷新页面。')
    if (response.status === 401) throw new ApiError(401, '登录已失效。当前内容仍保留，请先导出或复制，再重新登录。')
    if (response.status === 422) throw new ApiError(422, '请检查邮箱和验证码格式。')
    if (response.status === 429) throw new ApiError(429, '操作过于频繁，请稍后重试。')
    if (response.status === 503) throw new ApiError(503, '邮件服务暂不可用，请检查服务配置后重试。')
    throw new ApiError(response.status, `请求失败（${response.status}），请稍后重试。`)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

const json = (value: object): RequestInit => ({
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value),
})

export const authApi = {
  me: () => request<Session>('/api/auth/me'),
  requestCode: (email: string) => request<void>('/api/auth/request-code', json({ email })),
  verifyCode: (email: string, code: string) => request<Session>('/api/auth/verify-code', json({ email, code })),
  logout: (accountEmail: string) => request<void>('/api/auth/logout', { method: 'POST', headers: { 'X-Expected-Account': accountEmail } }),
}
