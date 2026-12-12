export const deepseekBase = 'https://api.deepseek.com'
export const deepseekModels = ['deepseek-flash', 'deepseek-v4-pro']

export interface ModelConfig {
  version: number
  enabled: boolean
  provider: 'deepseek' | 'custom'
  base_url: string
  model: string
  api_key_set: boolean
  system_configured: boolean
  system_model: string
}

type Connection = Pick<ModelConfig, 'provider' | 'base_url'>
export type ModelDraft = Connection & Pick<ModelConfig, 'enabled' | 'model'>

export class ModelError extends Error {
  constructor(message: string, readonly kind: 'session' | 'conflict' | 'error' = 'error') {
    super(message)
  }
}

const invalid = '无法读取模型设置，请刷新后重试。'
const errors: Record<number, string> = {
  400: '请检查服务商、请求地址、API Key 和模型名称。',
  403: '无法访问模型设置，请从本机访问。',
  422: '请检查模型名称和 API Key，并确认请求地址为公网 HTTPS 地址。',
  429: '操作过于频繁，请稍后重试。',
  502: '无法获取模型，请检查请求地址、API Key 和网络，或手动输入模型 ID。',
  503: '无法读取已保存的密钥，请联系管理员检查本机配置。',
}

const discoveryErrors = new Map([
  ['auth', '模型服务鉴权失败，请确认 API Key 有效且有权查看模型列表。'],
  ['quota', '服务商额度不足或请求过于频繁，请检查可用额度或稍后重试。'],
  ['endpoint', '无法访问模型列表接口，请核对请求地址，确认服务商支持 OpenAI 兼容的 /models 接口。'],
  ['network', '无法连接模型服务，请检查网络和请求地址。'],
  ['timeout', '获取模型列表超时，请稍后重试。'],
  ['address', '请求地址必须指向公网 HTTPS 服务，请检查地址和域名解析。'],
  ['invalid', '服务商返回的模型列表格式无效，请检查接口兼容性，或手动输入模型 ID。'],
  ['empty', '服务商未返回可用模型，请检查模型权限，或手动输入模型 ID。'],
  ['unavailable', '模型服务暂时不可用，请稍后重试。'],
])

async function request(account: string, method: 'GET' | 'PUT' | 'POST', data?: object, signal?: AbortSignal) {
  signal?.throwIfAborted()
  let response: Response
  try {
    const headers = new Headers({ 'X-Expected-Account': account })
    if (data) headers.set('Content-Type', 'application/json')
    response = await fetch(method === 'POST' ? '/api/me/model/models' : '/api/me/model', {
      method, headers, body: data ? JSON.stringify(data) : undefined, signal,
      credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'error',
    })
  } catch {
    signal?.throwIfAborted()
    throw new ModelError('无法连接服务，请检查网络并刷新设置。')
  }
  signal?.throwIfAborted()
  if (response.status === 409) {
    const problem = await response.json().catch(() => null)
    if (problem?.detail === 'Account changed') throw new ModelError('其他页面已切换账号，请刷新页面。', 'session')
    throw new ModelError('模型设置已在其他页面修改，请刷新设置后重试。', 'conflict')
  }
  if (!response.ok) {
    void response.body?.cancel().catch(() => {})
    if (response.status === 401) throw new ModelError('登录已失效，请刷新页面后重新登录。', 'session')
    if (method === 'POST' && response.status === 502) {
      const reason = discoveryErrors.get(response.headers.get('X-Model-Error') ?? '')
      if (reason) throw new ModelError(reason)
    }
    throw new ModelError(errors[response.status] ?? '请求失败，请稍后重试。')
  }
  const result: unknown = await response.json().catch(() => null)
  signal?.throwIfAborted()
  return result
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value) && !('api_key' in value)
}

function isModel(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 200 && !/[\s\p{C}]/u.test(value)
}

function validBase(provider: Connection['provider'], base: string) {
  if (provider === 'deepseek') return base === deepseekBase
  if (provider !== 'custom' || base.length > 2048 || !/^https:\/\/[^/]/i.test(base) || /[\s?#\\]/.test(base)) return false
  try {
    const url = new URL(base)
    return !!url.hostname && !url.username && !url.password
  } catch { return false }
}

function settings(data: unknown, key?: string): ModelConfig {
  if (!isRecord(data)) throw new ModelError(invalid)
  const { version, enabled, provider, base_url, model, api_key_set, system_configured, system_model } = data
  if (typeof version !== 'number' || !Number.isSafeInteger(version) || version < 0 || typeof enabled !== 'boolean'
    || (provider !== 'deepseek' && provider !== 'custom') || typeof base_url !== 'string' || !validBase(provider, base_url)
    || !isModel(model) || typeof api_key_set !== 'boolean' || (enabled && !api_key_set)
    || typeof system_configured !== 'boolean' || typeof system_model !== 'string'
    || (key && [base_url, model, system_model].some((value) => value.includes(key)))) throw new ModelError(invalid)
  return { version, enabled, provider, base_url, model, api_key_set, system_configured, system_model }
}

export function canUseSavedKey(saved: ModelConfig, draft: Connection) {
  return saved.api_key_set && saved.provider === draft.provider && saved.base_url === draft.base_url.trim()
}

function connection(saved: ModelConfig, draft: Connection, input: string) {
  const base_url = draft.base_url.trim()
  const key = input.trim()
  if (!validBase(draft.provider, base_url)) {
    throw new ModelError('请填写公网 HTTPS 请求地址，不要包含账号、密码、查询参数或片段。')
  }
  if (input && (!/^[!-~]{1,512}$/.test(key) || base_url.includes(key))) {
    throw new ModelError('API Key 最多 512 个可见 ASCII 字符，不能含空格或换行，也不能写入请求地址。')
  }
  if (!key && !canUseSavedKey(saved, draft)) {
    throw new ModelError(saved.api_key_set ? '服务商或地址已更改，请重新输入 API Key。' : '请填写 API Key。')
  }
  return { version: saved.version, provider: draft.provider, base_url, api_key: key || undefined }
}

export const modelApi = {
  async get(account: string, signal?: AbortSignal) {
    return settings(await request(account, 'GET', undefined, signal))
  },
  async save(account: string, saved: ModelConfig, draft: ModelDraft, key: string, clear: boolean, signal?: AbortSignal) {
    // System mode never submits credentials or edits from the hidden personal form.
    if (!draft.enabled) {
      const { version, provider, base_url, model } = saved
      return settings(await request(account, 'PUT', {
        version, enabled: false, provider, base_url, model, api_key: clear ? '' : undefined,
      }, signal))
    }
    const fields = connection(saved, draft, key)
    const model = draft.model.trim()
    if (!isModel(model) || (fields.api_key && model.includes(fields.api_key))) throw new ModelError('请填写有效的模型 ID，最多 200 个字符且不能包含空格或密钥。')
    return settings(await request(account, 'PUT', { ...fields, enabled: true, model }, signal), fields.api_key)
  },
  async models(account: string, saved: ModelConfig, draft: Connection, key: string, signal?: AbortSignal) {
    const fields = connection(saved, draft, key)
    const result = await request(account, 'POST', fields, signal)
    const secret = fields.api_key
    if (!isRecord(result) || !Array.isArray(result.models) || !result.models.every(isModel)
      || (secret && result.models.some((name) => name.includes(secret)))) {
      throw new ModelError('模型列表格式无效，请重试或手动输入模型 ID。')
    }
    return [...new Set(result.models)]
  },
}
