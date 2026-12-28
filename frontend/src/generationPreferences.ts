import { detailNames } from './noteReview.js'

export const layouts = { structured: '结构化', textbook: '教材式', compact: '简洁式' }
export const tableModes = { auto: '自动判断', prefer: '优先使用表格', avoid: '尽量不用表格' }
export interface WritingStyle {
  layout: keyof typeof layouts
  tables: keyof typeof tableModes
  explain_terms: boolean
  annotate_code: boolean
  keep_examples: boolean
  summary: boolean
  conclusion: boolean
  timestamps: boolean
}

export interface Preferences {
  revision: number
  detail: keyof typeof detailNames
  writing: WritingStyle
}

export const defaults: Preferences = {
  revision: 0, detail: 'standard',
  writing: {
    layout: 'structured', tables: 'prefer', explain_terms: true, annotate_code: false,
    keep_examples: true, summary: true, conclusion: true, timestamps: false,
  },
}

function valid(data: Preferences) {
  const style = data?.writing
  return style && Number.isSafeInteger(data.revision) && data.revision >= 0 &&
    Object.hasOwn(detailNames, data.detail) && Object.hasOwn(layouts, style.layout) && Object.hasOwn(tableModes, style.tables) &&
    [style.explain_terms, style.annotate_code, style.keep_examples, style.summary, style.conclusion, style.timestamps]
      .every(value => typeof value === 'boolean')
}

async function request(account: string, input?: Preferences, signal?: AbortSignal): Promise<Preferences> {
  const headers = new Headers({ 'X-Expected-Account': account })
  if (input) headers.set('Content-Type', 'application/json')
  const response = await fetch('/api/video-preferences', {
    method: input ? 'PUT' : 'GET', headers, signal, credentials: 'same-origin', cache: 'no-store',
    body: input && JSON.stringify(input),
  }).catch(() => {
    signal?.throwIfAborted()
    throw new Error('无法连接偏好服务，请检查后端。')
  })
  const data = await response.json().catch(() => null)
  signal?.throwIfAborted()
  if (response.status === 401 || data?.detail === 'Account changed') throw new Error('登录账号已变化，请刷新页面。')
  if (response.status === 409) throw new Error('偏好已在其他页面修改，请刷新页面后重新设置。')
  if (!response.ok || !valid(data)) throw new Error(input ? '偏好保存失败，请稍后重试。' : '无法读取账号的生成偏好。')
  return data
}

export const preferencesApi = {
  get: (account: string, signal: AbortSignal) => request(account, undefined, signal),
  save: (account: string, input: Preferences) => request(account, input),
}
