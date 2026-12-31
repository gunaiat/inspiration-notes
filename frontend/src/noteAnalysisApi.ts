import type { Note } from './notesApi.js'

const errors: Record<number, string> = {
  401: '登录已失效，请重新登录。',
  403: '请从本机访问 AI 服务。',
  404: '无法找到笔记，请检查笔记是否已删除或后端是否为最新版本。',
  409: '笔记或原文已更新，请重新打开笔记后再试。',
  422: '没有足够的内容，请检查正文和原文。',
  429: '当前账号的 AI 额度已用完。',
  502: '模型返回的内容无法核实，请稍后重试。',
  503: 'AI 服务暂不可用，请检查模型设置。',
  504: '模型响应超时，请稍后重试。',
}

export async function requestAnalysis(
  kind: 'review' | 'mindmap', account: string, note: Pick<Note, 'id' | 'updated_at'>,
  params: { headings: string[] } | { expected_source_version: number }, modelVersion: number, signal: AbortSignal,
): Promise<unknown> {
  signal.throwIfAborted()
  const response = await fetch('/api/notes/' + encodeURIComponent(note.id) + '/' + kind, {
    method: 'POST', signal, credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Expected-Account': account, 'X-Expected-Model-Version': String(modelVersion) },
    body: JSON.stringify({ ...params, expected_updated_at: note.updated_at }),
  }).catch(() => {
    signal.throwIfAborted()
    throw new Error('无法连接服务，请检查本机后端是否已启动。')
  })
  const data = await response.json().catch(() => null)
  signal.throwIfAborted()
  if (!response.ok) {
    const detail = data?.detail
    if (detail === 'Model changed') throw new Error('模型设置已在其他页面变更，请刷新模型信息再试。')
    if (detail === 'Account changed') throw new Error('当前账号已切换，请刷新页面。')
    if (typeof detail === 'string' && detail.length < 220 && /[\u3400-\u9fff]/.test(detail)) throw new Error(detail)
    throw new Error(errors[response.status] ?? 'AI 服务请求失败，请稍后重试。')
  }
  return data
}
