import { useEffect, useMemo, useRef, useState } from 'react'
import { passagePreview } from './knowledgePassages'
import { knowledgeApi, type NoteRef, type Passage } from './knowledgeApi'
import { linkCandidates, relationsApi, type Relation, type RelationAction, type Relations } from './knowledgeRelations'
import { notesApi, type Note } from './notesApi'
import { formatTime } from './videoTimeline'
import './relatedNotes.css'

interface Props {
  account: string
  note: Note
  blocked: boolean
  onPending: (busy: boolean) => void
  onLocate: (passage: Passage) => void
  onFollow: (note: Note, passage?: Passage) => void
}

const feedback = {
  link: '已建立双向关联，两篇笔记都能看到。',
  unlink: '已解除双向关联，两篇笔记均已保留。',
  ignore: '已忽略这条推荐。仍可通过「手动关联」找到它。',
}
const message = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试。'

function Excerpt({ passage, label, disabled, onClick }: {
  passage: Passage; label: string; disabled: boolean; onClick: () => void
}) {
  const preview = useMemo(() => passagePreview(passage), [passage])
  return <button className="related-excerpt" disabled={disabled} title={preview} onClick={onClick}>
    <small>{label} · {passage.kind === 'note' ? '笔记正文' : '原文字幕'}
      {passage.seconds != null && ' ' + formatTime(passage.seconds)}
      <span>定位原文 ↗</span>
    </small>
    <span>{preview}</span>
  </button>
}

export default function RelatedNotes({ account, note, blocked, onFollow, onLocate, onPending }: Props) {
  const [data, setData] = useState<Relations>()
  const [catalog, setCatalog] = useState<NoteRef[]>()
  const [manual, setManual] = useState(false)
  const [query, setQuery] = useState('')
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [reload, setReload] = useState(0)
  const active = useRef<AbortController | null>(null)
  const panel = useRef<HTMLElement>(null)
  const id = note.id
  const disabled = blocked || !data

  useEffect(() => () => active.current?.abort(), [])
  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setError('')
    relationsApi.read(account, id, signal)
      .then(next => { if (!signal.aborted) setData(next) })
      .catch(err => {
        if (!signal.aborted) { setData(undefined); setError(message(err)) }
      })
    function refresh() { if (!active.current) setReload(n => n + 1) }
    window.addEventListener('focus', refresh)
    return () => { controller.abort(); window.removeEventListener('focus', refresh) }
  }, [account, id, reload, note.updated_at])

  // A reader may be the first place to start indexing. Keep keyword suggestions
  // usable and recompute the expensive passage comparison only when indexing ends.
  useEffect(() => {
    if (!data?.indexing) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    async function check() {
      try {
        const state = await knowledgeApi.index(account, signal)
        if (signal.aborted) return
        if (state.status === 'indexing' || active.current) timer = window.setTimeout(check, 1500)
        else setReload(n => n + 1)
      } catch (err) {
        if (!signal.aborted) { setError(message(err)); setData(prev => prev && { ...prev, indexing: false }) }
      }
    }
    timer = window.setTimeout(check, 1500)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [account, data?.indexing])

  useEffect(() => {
    if (!manual) return
    const controller = new AbortController()
    const { signal } = controller
    setCatalog(undefined)
    knowledgeApi.catalog(account, signal).then(all => {
      if (!signal.aborted) setCatalog(all)
    }).catch(err => { if (!signal.aborted) setError(message(err)) })
    return () => controller.abort()
  }, [account, manual, reload])

  async function run(work: (signal: AbortSignal) => Promise<void>) {
    if (disabled || active.current) return
    const controller = new AbortController()
    active.current = controller
    onPending(true)
    setNotice('')
    setError('')
    try { await work(controller.signal) }
    catch (err) {
      if (!controller.signal.aborted) {
        setError(message(err))
        panel.current?.scrollTo(0, 0)
      }
    } finally {
      active.current = null
      if (!controller.signal.aborted) onPending(false)
    }
  }
  function change(other: string, action: RelationAction) {
    void run(async signal => {
      await relationsApi.change(account, id, other, action, signal)
      if (signal.aborted) return
      setNotice(feedback[action])
      setManual(false)
      setQuery('')
      setData(undefined)
      setReload(n => n + 1)
      panel.current?.scrollTo(0, 0)
    })
  }
  function open(other: string, hit?: Passage | null) {
    void run(async signal => {
      const target = await notesApi.get(account, other, signal)
      if (!signal.aborted) onFollow(target, hit ?? undefined)
    })
  }
  function row(item: Relation, linked: boolean) {
    const topics = item.topics.join('、')
    return <article key={item.id} className="related-entry">
      <header>
        <h4><button className="related-title" disabled={disabled} onClick={() => open(item.id, item.target)}>
          {item.title}<span aria-hidden="true"> ↗</span></button></h4>
        <div>
          {linked ? <button className="text-button" disabled={disabled} onClick={() => change(item.id, 'unlink')}
            title="移除双向关联，保留两篇笔记">解除关联</button> : <>
            <button className="text-button" disabled={disabled} onClick={() => change(item.id, 'ignore')}>忽略推荐</button>
            <button className="note-secondary" disabled={disabled} onClick={() => change(item.id, 'link')}>确认关联</button>
          </>}
        </div>
      </header>
      <p className="related-why">
        {topics && item.reason.endsWith(topics) ? item.reason.slice(0, -topics.length) : item.reason}
        {item.topics.map(topic => <span key={topic}>{topic}</span>)}
      </p>
      {(item.source || item.target) && <div className="related-pair">
        {item.source && <Excerpt passage={item.source} label="本篇" disabled={disabled} onClick={() => onLocate(item.source!)} />}
        {item.target && <Excerpt passage={item.target} label="对方" disabled={disabled} onClick={() => open(item.id, item.target)} />}
      </div>}
    </article>
  }

  const candidates = catalog && data && linkCandidates(catalog, id, data.links, query)
  return <section className="related-notes" aria-label="相关笔记" ref={panel}>
    <div>
      <header>
        <div><h2>{note.title}</h2><p>关联后，可以在两篇笔记之间来回查看。</p></div>
        <button className="note-primary" disabled={blocked} aria-expanded={manual}
          onClick={() => { setManual(!manual); setNotice(''); setQuery('') }}>
          {!manual && <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
            strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M5 12h14M12 5v14" /></svg>}
          {manual ? '取消选择' : '手动关联'}
        </button>
      </header>
      {error && <p className="note-message note-error" role="alert">
        {error}<button disabled={blocked} onClick={() => setReload(n => n + 1)}>重新加载</button>
      </p>}
      {notice && <p className="related-notice" role="status">{notice}</p>}
      {manual && <div className="related-picker">
        <input autoFocus type="search" aria-label="按标题查找笔记" placeholder="按标题查找笔记" value={query}
          onChange={event => setQuery(event.target.value)} disabled={blocked} onKeyDown={event => {
            if (event.key === 'Escape' && !event.nativeEvent.isComposing) { event.preventDefault(); setManual(false) }
          }} />
        {candidates ? <div>{candidates.length ? candidates.map(item => <div key={item.id}>
          <button className="related-title" disabled={disabled} onClick={() => open(item.id)}>{item.title}</button>
          <button className="note-secondary" onClick={() => change(item.id, 'link')} disabled={disabled}>关联此篇</button>
        </div>) : <p>{query.trim() ? '没有找到其他匹配的笔记。' : '暂无其他可关联的笔记。'}</p>}</div>
          : !error && <p role="status">正在读取笔记列表…</p>}
      </div>}
      {data ? <>
        <h3>已关联 <span>{data.links.length}</span></h3>
        {data.links.length ? data.links.map(item => row(item, true))
          : <p>还没有关联。可以手动选择笔记，也可以确认下方推荐。</p>}
        <h3>相关推荐 <span>{data.suggestions.length}</span></h3>
        {data.indexing && <p role="status">正在本机建立索引，完成后会自动更新推荐。</p>}
        {data.suggestions.length ? data.suggestions.map(item => row(item, false))
          : !data.indexing && <p>暂时没有足够相近的其他笔记。</p>}
      </> : !error && <p className="notes-empty" role="status">正在查找相关笔记…</p>}
    </div>
  </section>
}
