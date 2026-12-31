import { useEffect, useState } from 'react'
import { AnnotationEditor, BookmarkIcon } from './AnnotationTools'
import { annotationsApi, colors, type Annotation, type Color, type Excerpts, type MarkFilter } from './annotationsApi'
import { formatDate } from './library'

interface Props {
  account: string
  onOpen: (noteId: string, annotationId: string) => void
  hidden: boolean
}

const filters = { all: '全部摘录', favorite: '已收藏', commented: '有批注' }
const pageSize = 24

export default function AnnotationsPage({ account, hidden, onOpen }: Props) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<MarkFilter>('all')
  const [color, setColor] = useState<Color>()
  const [offset, setOffset] = useState(0)
  const [result, setResult] = useState<Excerpts>()
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [editing, setEditing] = useState<Annotation>()
  const [saving, setSaving] = useState(false)
  const filtered = !!query.trim() || filter !== 'all' || !!color
  function refresh() {
    setEditing(undefined)
    setRetry(n => n + 1)
  }

  useEffect(() => {
    if (hidden) return
    const controller = new AbortController()
    setError('')
    setResult(undefined)
    const timer = window.setTimeout(async () => {
      try {
        const data = await annotationsApi.search(account, { query, filter, color, offset }, controller.signal)
        if (controller.signal.aborted) return
        if (offset > 0 && offset >= data.total) {
          setOffset(Math.max(0, Math.floor((data.total - 1) / pageSize) * pageSize))
        } else setResult(data)
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '无法读取摘录。')
      }
    }, query.trim() ? 220 : 0)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [account, query, filter, color, offset, hidden, retry])

  async function favorite(item: Annotation) {
    if (saving) return
    setSaving(true)
    try {
      const { kind, color, comment, favorite } = item
      await annotationsApi.save(account, item, { kind, color, comment, favorite: !favorite })
      refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : '无法更新收藏。')
    } finally { setSaving(false) }
  }

  return <section className="excerpts" hidden={hidden} aria-label="我的摘录">
    <div className="excerpt-tools">
      <div className="mark-switch" role="group" aria-label="筛选摘录">
        {(Object.keys(filters) as MarkFilter[]).map(value => <button key={value} type="button" aria-pressed={filter === value}
          onClick={() => { setFilter(value); setOffset(0) }}>{filters[value]}</button>)}
      </div>
      <input type="search" aria-label="搜索摘录" placeholder="搜索笔记标题、摘录或批注" maxLength={200}
        value={query} onChange={event => { setQuery(event.target.value); setOffset(0) }} />
      <select value={color ?? ''} aria-label="按颜色筛选" onChange={event => {
        setColor((event.target.value || undefined) as Color | undefined)
        setOffset(0)
      }}>
        <option value="">全部颜色</option>
        {Object.entries(colors).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select>
    </div>
    {error && <p className="note-message note-error" role="alert">{error}
      <button type="button" className="text-button" onClick={refresh}>重新加载</button></p>}
    {!result && !error && <p role="status">正在读取摘录…</p>}
    {result && (result.total ? <>
      <p className="excerpt-count" role="status">共 {result.total} 条摘录，按最近修改排序</p>
      <div className="excerpt-cards">
        {result.items.map(item => <article className="excerpt-card" data-mark={item.color} key={item.id}>
          <header><strong title={item.title}>{item.title}</strong>
            <button type="button" className="mark-favorite" aria-pressed={item.favorite} aria-label="收藏这条摘录"
              title={item.favorite ? '取消收藏' : '收藏'} onClick={() => void favorite(item)} disabled={saving}>
              <BookmarkIcon filled={item.favorite} />
            </button>
          </header>
          <blockquote data-kind={item.kind}>{item.quote}</blockquote>
          {item.comment && <p>{item.comment}</p>}
          <footer>
            <time dateTime={item.updated_at}>{formatDate(item.updated_at)}</time>
            <button type="button" className="text-button" onClick={() => setEditing(item)} disabled={saving}>编辑摘录</button>
            <button type="button" className="text-button" onClick={() => onOpen(item.note_id, item.id)}>定位原文</button>
          </footer>
        </article>)}
      </div>
      {result.total > pageSize && <div className="excerpt-pages">
        <button type="button" className="note-secondary" disabled={!offset} onClick={() => setOffset(offset - pageSize)}>上一页</button>
        {Math.floor(offset / pageSize) + 1} / {Math.ceil(result.total / pageSize)}
        <button type="button" className="note-secondary" disabled={offset + pageSize >= result.total}
          onClick={() => setOffset(offset + pageSize)}>下一页</button>
      </div>}
    </> : <div className="excerpt-empty">
      <BookmarkIcon filled={false} />
      <strong>{filtered ? '没有匹配的摘录' : '把读到的重点留在这里'}</strong>
      {filtered ? <button type="button" className="text-button"
        onClick={() => { setQuery(''); setColor(undefined); setFilter('all'); setOffset(0) }}>清除筛选</button>
        : <p>打开一篇已保存的笔记，选中正文并点击「划线批注」。所有高亮、下划线和个人批注都会汇集到这里。</p>}
    </div>)}
    {editing && <AnnotationEditor account={account} target={editing} onClose={() => setEditing(undefined)} onSaved={refresh} />}
  </section>
}
