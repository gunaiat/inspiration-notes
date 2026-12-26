export interface AiUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
}

export interface AiStatus extends AiUsage {
  configured: boolean
  personal: boolean
  model_version: number
  provider_host: string
  asr_configured: boolean
  asr_model: string
  asr_host: string
  model: string
  call_limit: number | null
  calls: number
  metered_calls: number
}

export interface AiInput {
  text: string
  template: string
  instructions: string
}

const httpErrors: Record<number, string> = {
  401: '登录已失效，请重新登录。',
  403: '当前访问环境不允许使用 AI 服务，请从本机访问。',
  409: '其他页面已切换账号，请刷新页面确认当前账号。',
  413: '提交的内容过长，请缩短原文或分段生成。',
  422: '原文不能为空，请检查原文、模板和补充要求的长度。',
  429: '当前账号已达到 AI 调用上限，请联系管理员调整额度。',
  503: 'AI 服务尚未配置或无法读取配置，请检查模型设置。',
}

async function request(account: string, path: string, signal?: AbortSignal, input?: AiInput, modelVersion?: number) {
  signal?.throwIfAborted()
  const headers = new Headers({ 'X-Expected-Account': account })
  if (input) headers.set('Content-Type', 'application/json')
  if (modelVersion !== undefined) headers.set('X-Expected-Model-Version', String(modelVersion))
  let response: Response
  try {
    response = await fetch('/api/ai/' + path, {
      method: input ? 'POST' : 'GET', headers, signal, credentials: 'same-origin', cache: 'no-store',
      body: input ? JSON.stringify({ text: input.text, template: input.template, instructions: input.instructions }) : undefined,
    })
  } catch {
    signal?.throwIfAborted()
    throw new Error('无法连接 AI 服务，请检查网络。')
  }
  signal?.throwIfAborted()
  if (!response.ok) {
    if (response.status === 409) {
      const details = await response.json().catch(() => null)
      if (details?.detail === 'Model changed') throw new Error('模型设置已在其他页面变更，请确认当前模型后重新生成。')
    } else void response.body?.cancel().catch(() => {})
    throw new Error(httpErrors[response.status] ?? 'AI 服务请求失败（' + response.status + '），请稍后重试。')
  }
  return response
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isCount(value: unknown) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function isUsage(value: unknown): value is AiUsage {
  return isRecord(value) && isCount(value.prompt_tokens) && isCount(value.completion_tokens) && isCount(value.total_tokens)
}

function hasStatusFields(value: unknown): value is Omit<AiStatus, 'asr_host' | 'asr_model'> & Record<string, unknown> {
  return isRecord(value) && typeof value.configured === 'boolean' && typeof value.model === 'string'
    && typeof value.personal === 'boolean' && typeof value.asr_configured === 'boolean'
    && isCount(value.model_version)
    && typeof value.provider_host === 'string' && (!value.personal || !!value.provider_host)
    && (value.call_limit === null || isCount(value.call_limit))
    && isCount(value.calls) && isCount(value.metered_calls) && isUsage(value)
}

// Bound incomplete lines separately from generated text. JSON escapes can
// take up to 12 characters per code point, and a stream may omit newlines.
const maxLine = 512 * 1024
const maxOutput = 32_000
const maxStreamBytes = 4 * 1024 * 1024

export async function* events(body: ReadableStream<Uint8Array>, signal: AbortSignal) {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  const cancel = () => { void reader.cancel().catch(() => {}) }
  signal.addEventListener('abort', cancel, { once: true })
  let pending = ''
  let bytes = 0
  try {
    for (;;) {
      signal.throwIfAborted()
      const { value, done } = await reader.read()
      signal.throwIfAborted()
      bytes += value?.length ?? 0
      if (bytes > maxStreamBytes) throw new Error()
      const lines = decoder.decode(value, { stream: !done }).split('\n')
      lines[0] = pending + lines[0]
      pending = done ? '' : lines.pop()!
      if (pending.length > maxLine) throw new Error()
      for (const line of lines) {
        if (line.length > maxLine) throw new Error()
        if (!line.trim()) continue
        const event: unknown = JSON.parse(line)
        if (!isRecord(event)) throw new Error()
        yield event
      }
      if (done) return
    }
  } catch {
    signal.throwIfAborted()
    throw new Error('AI 生成响应无效或连接中断，未收到完整结果。')
  } finally {
    signal.removeEventListener('abort', cancel)
    cancel()
    reader.releaseLock()
  }
}

export const aiApi = {
  async status(account: string, signal?: AbortSignal): Promise<AiStatus> {
    const response = await request(account, 'status', signal)
    const data: unknown = await response.json().catch(() => null)
    signal?.throwIfAborted()
    if (hasStatusFields(data)) {
      const { asr_host, asr_model } = data
      // Older servers also require a different video request and cannot honor the selected ASR service.
      if (asr_host === undefined && asr_model === undefined) {
        throw new Error('本机后端版本较旧，请用当前项目的代码重启后端，再重试。')
      }
      if (typeof asr_host === 'string' && typeof asr_model === 'string') return { ...data, asr_host, asr_model }
    }
    throw new Error('无法读取 AI 服务状态，请刷新后重试。')
  },

  async generate(account: string, input: AiInput, onDelta: (text: string) => void, signal: AbortSignal, modelVersion: number):
    Promise<{ model: string; usage: AiUsage | null }> {
    const response = await request(account, 'generate', signal, input, modelVersion)
    const type = response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase()
    if (!response.body || type !== 'application/x-ndjson') {
      void response.body?.cancel().catch(() => {})
      throw new Error('AI 生成响应格式无效。')
    }
    let length = 0
    let hasText = false
    for await (const event of events(response.body, signal)) {
      signal.throwIfAborted()
      if (event.type === 'delta' && typeof event.text === 'string') {
        length += Array.from(event.text).length
        if (length > maxOutput) throw new Error('AI 生成结果超过 32,000 字，请缩短原文或分段生成。')
        hasText ||= !!event.text.trim()
        if (event.text) onDelta(event.text)
      } else if (event.type === 'done' && typeof event.model === 'string' && event.model.trim()
        && (event.usage === null || isUsage(event.usage))) {
        if (!hasText) throw new Error('AI 未生成有效内容，请检查原文后重试。')
        return { model: event.model, usage: event.usage }
      } else if (event.type === 'error' && typeof event.message === 'string'
        && event.message.length <= 300 && /[\u3400-\u9fff]/.test(event.message)) {
        throw new Error(event.message)
      } else {
        throw new Error('AI 生成响应格式无效。')
      }
    }
    signal.throwIfAborted()
    throw new Error('AI 生成中断，未收到完整结果。')
  },
}
