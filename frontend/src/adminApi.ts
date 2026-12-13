export interface AdminSettings {
  version: number
  registration_enabled: boolean
  upload_limit_mb: number
  ai_model: string
  vision_model: string
  ai_key_set: boolean
  mail_backend: 'console' | 'smtp' | 'disabled'
  smtp_host: string
  smtp_port: number
  smtp_security: 'ssl' | 'starttls'
  smtp_from: string
  smtp_username: string
  smtp_password_set: boolean
}

export interface AdminUser {
  id: string
  email: string
  created_at: number
  is_admin: boolean
  is_active: boolean
  calls: number
  total_tokens: number
  ai_call_limit: number | null
}

export interface AdminOverview {
  users: AdminUser[]
  note_count: number
  file_count: number
  events: {
    actor: string
    action: 'settings_saved' | 'user_updated'
    target: string | null
    created_at: number
  }[]
}

export const maxCallLimit = 1_000_000_000
export class AdminError extends Error {}

function failure(status: number, path: string) {
  switch (status) {
    case 401: return '登录已失效，请刷新页面后重新登录。'
    case 403: return '无权访问管理后台，请确认使用本机管理员账号。'
    case 404: return '找不到该记录，请刷新页面。'
    case 409: return '账号或配置已在其他页面变更，请刷新后重新确认。'
    case 429: return '操作过于频繁，请稍后重试。'
    case 503: return '配置暂不可用，请检查本机配置密钥和数据库。'
    case 400:
    case 422:
    case 502:
      if (path.endsWith('test-smtp')) return '测试邮件发送失败，请检查已保存的 SMTP 配置和网络。'
      if (path.endsWith('test-ai')) return 'AI 测试失败，请检查北京地域的密钥、模型权限和网络。'
      return path === 'settings' ? '请检查模型名称、密钥格式和 SMTP 设置。' : '请检查账号状态和 AI 调用上限。'
    default: return '管理请求失败，请稍后重试。'
  }
}

const invalidResponse = '无法读取后台数据，请刷新后重试。'

async function request(account: string, path: string, method: string, data?: object, signal?: AbortSignal) {
  signal?.throwIfAborted()
  let response: Response
  try {
    const headers = new Headers({ 'X-Expected-Account': account })
    if (data) headers.set('Content-Type', 'application/json')
    response = await fetch('/api/admin/' + path, {
      method, headers, signal, body: data ? JSON.stringify(data) : undefined,
      credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'error',
    })
  } catch {
    signal?.throwIfAborted()
    throw new AdminError('无法连接管理服务，请检查网络。')
  }
  signal?.throwIfAborted()
  if (!response.ok) {
    void response.body?.cancel().catch(() => {})
    throw new AdminError(failure(response.status, path))
  }
  if (method === 'POST' || method === 'PATCH') {
    if (response.status !== 204) throw new AdminError(invalidResponse)
    return
  }
  const result: unknown = await response.json().catch(() => null)
  signal?.throwIfAborted()
  return result
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function count(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function timestamp(value: unknown) {
  return count(value) && value <= 8_640_000_000_000
}

function validOverview(data: unknown): data is AdminOverview {
  return record(data) && count(data.note_count) && count(data.file_count)
    && Array.isArray(data.users) && data.users.every((user) => record(user)
      && typeof user.id === 'string' && typeof user.email === 'string' && timestamp(user.created_at)
      && typeof user.is_admin === 'boolean' && typeof user.is_active === 'boolean'
      && count(user.calls) && count(user.total_tokens) && (user.ai_call_limit === null || count(user.ai_call_limit)))
    && Array.isArray(data.events) && data.events.every((event) => record(event)
      && typeof event.actor === 'string' && timestamp(event.created_at)
      && (event.action === 'user_updated' || event.action === 'settings_saved')
      && (event.target === null || typeof event.target === 'string'))
}

function settings(data: unknown): AdminSettings {
  if (!record(data) || 'ai_key' in data || 'smtp_password' in data
    || !count(data.version) || typeof data.registration_enabled !== 'boolean'
    || !count(data.upload_limit_mb) || data.upload_limit_mb < 1 || data.upload_limit_mb > 4
    || typeof data.ai_model !== 'string' || typeof data.vision_model !== 'string' || typeof data.ai_key_set !== 'boolean'
    || (data.mail_backend !== 'console' && data.mail_backend !== 'smtp' && data.mail_backend !== 'disabled')
    || typeof data.smtp_host !== 'string' || !count(data.smtp_port) || data.smtp_port < 1 || data.smtp_port > 65535
    || (data.smtp_security !== 'ssl' && data.smtp_security !== 'starttls')
    || typeof data.smtp_from !== 'string' || typeof data.smtp_username !== 'string'
    || typeof data.smtp_password_set !== 'boolean') throw new AdminError(invalidResponse)
  return {
    version: data.version, registration_enabled: data.registration_enabled, upload_limit_mb: data.upload_limit_mb,
    ai_model: data.ai_model, vision_model: data.vision_model, ai_key_set: data.ai_key_set, mail_backend: data.mail_backend,
    smtp_host: data.smtp_host, smtp_port: data.smtp_port, smtp_security: data.smtp_security, smtp_from: data.smtp_from,
    smtp_username: data.smtp_username, smtp_password_set: data.smtp_password_set,
  }
}

// Keep secrets out of React state. Only an explicit clear action sends an empty string.
function settingsUpdate(saved: AdminSettings, fields: FormData) {
  const value = (name: string) => String(fields.get(name) ?? '')
  const secret = (name: string) => fields.has('clear_' + name) ? '' : value(name) || undefined
  const input = {
    version: saved.version,
    registration_enabled: fields.has('registration_enabled'),
    upload_limit_mb: Number(value('upload_limit_mb')),
    ai_model: value('ai_model').trim(), ai_key: secret('ai_key'),
    vision_model: value('vision_model').trim(),
    mail_backend: value('mail_backend'),
    smtp_host: value('smtp_host').trim(), smtp_port: Number(value('smtp_port')),
    smtp_security: value('smtp_security'), smtp_from: value('smtp_from').trim(),
    smtp_username: value('smtp_username'), smtp_password: secret('smtp_password'),
  }
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/.test(input.ai_model)) {
    throw new AdminError('请填写有效的模型名称，例如 qwen-plus。')
  }
  if (input.ai_key && !/^[!-~]{1,512}$/.test(input.ai_key)) {
    throw new AdminError('请检查百炼 API Key，确保没有空格或换行。')
  }
  if (input.vision_model && !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/.test(input.vision_model)) {
    throw new AdminError('请填写有效的视觉模型名称，留空可关闭识别。')
  }
  if (input.smtp_host && !/^[a-zA-Z0-9][a-zA-Z0-9.-]*$/.test(input.smtp_host)) {
    throw new AdminError('SMTP 服务器请填写主机名或 IP 地址，端口单独填写。')
  }
  const destinationChanged = input.smtp_host !== saved.smtp_host || input.smtp_port !== saved.smtp_port
    || input.smtp_security !== saved.smtp_security || input.smtp_username !== saved.smtp_username
  if (saved.smtp_password_set && destinationChanged && input.smtp_password === undefined) {
    throw new AdminError('SMTP 服务器、端口、加密方式或用户名已更改，请重新输入密码或勾选清除。')
  }
  if (input.mail_backend === 'smtp' && !!input.smtp_username !== !!(input.smtp_password ?? saved.smtp_password_set)) {
    throw new AdminError('SMTP 用户名和密码需要同时填写或同时留空。')
  }
  return input
}

export const adminApi = {
  async overview(account: string, signal?: AbortSignal) {
    const data = await request(account, 'overview', 'GET', undefined, signal)
    if (!validOverview(data)) throw new AdminError(invalidResponse)
    return data
  },
  async settings(account: string, signal?: AbortSignal) {
    return settings(await request(account, 'settings', 'GET', undefined, signal))
  },
  async saveSettings(account: string, saved: AdminSettings, fields: FormData) {
    return settings(await request(account, 'settings', 'PUT', settingsUpdate(saved, fields)))
  },
  async test(account: string, service: 'ai' | 'smtp') {
    await request(account, 'settings/test-' + service, 'POST')
  },
  async updateUser(account: string, user: AdminUser, active: boolean, limit: number | null) {
    if (user.is_admin && !active) throw new AdminError('不能禁用管理员账号。')
    if (limit !== null && (!count(limit) || limit > maxCallLimit)) throw new AdminError('请输入 0 到 10 亿之间的整数，或留空。')
    await request(account, 'users/' + encodeURIComponent(user.id), 'PATCH', {
      is_active: active, ai_call_limit: limit,
      expected: { is_active: user.is_active, ai_call_limit: user.ai_call_limit },
    })
  },
}
