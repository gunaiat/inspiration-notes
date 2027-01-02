import { isPassage, isRef, nonempty, record, request, type NoteRef, type Passage } from './knowledgeApi.js'

export interface Relation extends NoteRef {
  reason: string
  topics: string[]
  source: Passage | null
  target: Passage | null
}

export interface Relations { links: Relation[]; suggestions: Relation[]; indexing?: boolean }
export type RelationAction = 'link' | 'unlink' | 'ignore'

const path = (id: string) => '/relations/' + encodeURIComponent(id)

export const relationsApi = {
  async read(account: string, id: string, signal: AbortSignal): Promise<Relations> {
    const response = await request(account, path(id), signal)
    const data: unknown = await response.json().catch(() => null)
    signal.throwIfAborted()
    const seen = new Set([id])
    function valid(item: unknown): item is Relation {
      if (!record(item) || !isRef(item) || seen.has(item.id) || !nonempty(item.reason)
        || !Array.isArray(item.topics) || !item.topics.every(nonempty)
        || !(item.source === null || isPassage(item.source) && item.source.note_id === id)
        || !(item.target === null || isPassage(item.target) && item.target.note_id === item.id)) return false
      seen.add(item.id)
      return true
    }
    if (!record(data) || !Array.isArray(data.links) || !Array.isArray(data.suggestions)
      || !data.links.every(valid) || !data.suggestions.every(valid)) {
      throw new Error('关联数据不完整，请重新加载。')
    }
    return { links: data.links, suggestions: data.suggestions, ...(data.indexing === true && { indexing: true }) }
  },
  async change(account: string, id: string, other: string, action: RelationAction, signal: AbortSignal) {
    if (!id || !other || id === other) throw new Error('请选择另一篇笔记。')
    const target = path(id) + '/' + encodeURIComponent(other) + (action === 'ignore' ? '/ignore' : '')
    const response = await request(account, target, signal, action === 'unlink' ? 'DELETE' : 'PUT')
    if (response.status !== 204) throw new Error('无法确认关联状态，请重新加载。')
  },
}

export function linkCandidates(catalog: NoteRef[], current: string, linked: NoteRef[], query: string) {
  const exclude = new Set([current, ...linked.map(item => item.id)])
  const needle = query.trim().toLowerCase()
  return catalog.filter(item => !exclude.has(item.id) && item.title.toLowerCase().includes(needle))
}
