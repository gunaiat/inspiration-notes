export interface Session {
  email: string
  is_admin: boolean
}

export class ApiError extends Error {
  constructor(public readonly status: number, message: string) {
    super(message)
    this.name = 'ApiError'
  }
}

type Endpoint = 'login' | 'request-code' | 'register' | 'setup-admin' | 'setup-status' | 'me' | 'logout'

function errorMessage(endpoint: Endpoint, status: number) {
  if (status === 429) return '操作过于频繁，请稍后重试。'
  if (status === 401) return endpoint === 'login' ? '邮箱或密码错误，或账号已停用。' : '登录已失效，请重新登录。'
  if (status === 403) return endpoint === 'setup-admin' ? '初始化凭证无效，请检查本机凭证文件。' : '暂时无法注册，请联系管理员。'
  if (status === 400 && endpoint === 'register') return '验证码不正确或已过期，请重试。'
  if (status === 409) {
    if (endpoint === 'logout') return '账号已在其他页面切换。请先导出或复制未保存的内容，再刷新页面。'
    if (endpoint === 'setup-admin') return '该邮箱已被使用，或管理员已完成初始化。请更换邮箱或刷新页面。'
    return '这个邮箱已经设置过密码，请直接登录。'
  }
  if (status === 422) return '请检查邮箱、密码和其他输入的格式。'
  if (status === 503 && endpoint === 'request-code') return '邮件服务暂不可用，请联系管理员检查发信设置。'
  return `请求失败（${status}），请稍后重试。`
}

async function request(endpoint: Endpoint, options?: RequestInit) {
  let response: Response
  try {
    response = await fetch('/api/auth/' + endpoint, {
      ...options, credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'error',
    })
  } catch {
    throw new ApiError(0, '无法连接服务，请确认后端已启动。')
  }
  if (!response.ok) throw new ApiError(response.status, errorMessage(endpoint, response.status))
  return response
}

const json = (value: object): RequestInit => ({
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value),
})

async function session(endpoint: Endpoint, body?: object): Promise<Session> {
  const response = await request(endpoint, body && json(body))
  return response.json()
}

export const authApi = {
  me: () => session('me'),
  login: (email: string, password: string) => session('login', { email, password }),
  register: (email: string, code: string, password: string) => session('register', { email, code, password }),
  setupAdmin: (email: string, password: string, token: string) => session('setup-admin', { email, password, token }),
  async setupRequired(): Promise<boolean> {
    const response = await request('setup-status')
    return (await response.json()).required
  },
  async requestCode(email: string) {
    const response = await request('request-code', json({ email }))
    return response.headers.get('X-Code-Delivery') === 'console' ? 'console' : 'email'
  },
  async logout(accountEmail: string) {
    await request('logout', { method: 'POST', headers: { 'X-Expected-Account': accountEmail } })
  },
}
