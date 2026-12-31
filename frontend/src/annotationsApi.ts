export const colors = { yellow: '浅黄', green: '浅绿', blue: '浅蓝', rose: '浅粉' }
export type Color = keyof typeof colors
export type MarkFilter = 'all' | 'commented' | 'favorite'

export interface Anchor {
  position: number
  quote: string
  prefix: string
  suffix: string
  unique_quote: boolean
}

export interface AnnotationStyle {
  kind: 'highlight' | 'underline'
  color: Color
  comment: string
  favorite: boolean
}

export interface NewAnnotation extends Anchor {
  note_id: string
  note_updated_at: string
}

export interface Annotation extends NewAnnotation, AnnotationStyle {
  id: string
  revision: number
  title: string
  updated_at: string
  created_at: string
}

export interface Excerpts {
  items: Annotation[]
  total: number
}

// DOM text offsets are UTF-16 code units. Never split a surrogate pair when
// collecting context, since it will travel through JSON and SQLite as Unicode.
export function describeSelection(text: string, start: number, end: number): Anchor | undefined {
  const selected = text.slice(start, end)
  const quote = selected.trim()
  if (!quote || quote.length > 4000) return
  const position = start + selected.length - selected.trimStart().length
  const after = position + quote.length
  return {
    quote, position,
    prefix: text.slice(Math.max(0, position - 48), position).replace(/^[\uDC00-\uDFFF]/, ''),
    suffix: text.slice(after, after + 48).replace(/[\uD800-\uDBFF]$/, ''),
    unique_quote: text.indexOf(quote) === position && text.indexOf(quote, position + 1) === -1,
  }
}

// A numeric position is reliable only on the original version. On edits, require
// a unique match in both versions or an unambiguous match including context.
export function resolveSelection(text: string, anchor: Anchor, sameVersion: boolean) {
  const { quote, prefix, suffix, position, unique_quote } = anchor
  if (sameVersion && text.startsWith(quote, position)) return position
  const first = text.indexOf(quote)
  if (first < 0) return -1
  if (unique_quote && text.indexOf(quote, first + 1) < 0) return first
  if (!prefix && !suffix) return -1
  const context = prefix + quote + suffix
  const match = text.indexOf(context)
  return match < 0 || text.indexOf(context, match + 1) >= 0 ? -1 : match + prefix.length
}

function valid(item: Annotation) {
  return !!item && [item.id, item.note_id, item.note_updated_at, item.title, item.quote, item.prefix,
    item.suffix, item.comment, item.updated_at, item.created_at].every(value => typeof value === 'string')
    && !!item.quote.trim() && Number.isSafeInteger(item.position) && item.position >= 0
    && Number.isSafeInteger(item.revision) && item.revision > 0
    && (item.kind === 'highlight' || item.kind === 'underline') && Object.hasOwn(colors, item.color)
    && typeof item.favorite === 'boolean' && typeof item.unique_quote === 'boolean'
}

const messages: Record<string, string> = {
  'Account changed': '登录账号已变更，请刷新页面。',
  'Note changed': '笔记已修改，请重新打开笔记再划线。',
  'Annotation changed': '这条摘录在其他页面有修改，请重新加载后再试。',
  'Already annotated': '已标记过这段文字，请在批注栏编辑原摘录。',
  'Annotation limit': '每篇笔记最多可保存 500 条摘录。',
}

async function request(account: string, path: string, method: string, data?: object, signal?: AbortSignal) {
  signal?.throwIfAborted()
  const headers = new Headers({ 'X-Expected-Account': account })
  if (data) headers.set('Content-Type', 'application/json')
  const response = await fetch('/api/annotations' + path, {
    method, headers, signal, credentials: 'same-origin', cache: 'no-store',
    body: data && JSON.stringify(data),
  }).catch(() => {
    signal?.throwIfAborted()
    throw new Error('无法连接摘录服务，请检查网络后再试。')
  })
  const result = response.status === 204 ? null : await response.json().catch(() => null)
  signal?.throwIfAborted()
  if (!response.ok) {
    if (response.status === 401) throw new Error('登录已失效，请重新登录。')
    if (response.status === 404) throw new Error('笔记或摘录已删除，请刷新。')
    throw new Error(messages[result?.detail] ?? '操作失败，请检查内容或刷新后重试。')
  }
  return result
}

function checked(item: Annotation) {
  if (!valid(item)) throw new Error('返回的摘录无效，请刷新页面。')
  return item
}

export const annotationsApi = {
  async read(account: string, noteId: string, signal: AbortSignal): Promise<Annotation[]> {
    const items = await request(account, '?note_id=' + encodeURIComponent(noteId), 'GET', undefined, signal)
    if (!Array.isArray(items) || !items.every(entry => valid(entry) && entry.note_id === noteId)) {
      throw new Error('无法读取笔记批注，请重试。')
    }
    return items
  },
  async search(account: string, filters: { query: string; color?: Color; filter: MarkFilter; offset: number },
    signal: AbortSignal): Promise<Excerpts> {
    const page = await request(account, '/search', 'POST', filters, signal)
    if (!Array.isArray(page?.items) || !page.items.every(valid) || !Number.isSafeInteger(page.total)
      || page.total < page.items.length) throw new Error('无法读取摘录列表，请重试。')
    return page
  },
  async save(account: string, item: NewAnnotation | Annotation, style: AnnotationStyle): Promise<Annotation> {
    return checked('id' in item
      ? await request(account, '/' + encodeURIComponent(item.id), 'PUT', { ...style, revision: item.revision })
      : await request(account, '', 'POST', { ...item, ...style }))
  },
  async remove(account: string, item: Annotation) {
    await request(account, '/' + encodeURIComponent(item.id) + '?revision=' + item.revision, 'DELETE')
  },
}
