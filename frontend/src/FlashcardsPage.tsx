import { useEffect, useState } from 'react'
import StudyGenerator, { type StudyInput } from './StudyGenerator'
import { studySources, type StudyNote } from './studyApi'
import { filters, flashcardsApi, ratings, reviewDelay, stages,
  type Board, type Flashcard, type QueueItem, type Search, type Stats } from './flashcardsApi'
import { formatDate } from './library'
import './flashcards.css'

interface Props {
  account: string
  initialNoteIds?: string[]
  initialCourseId?: string
  onOpen: (noteId: string) => void
  onBlockChange: (dirty: boolean, busy: boolean) => void
  hidden: boolean
}

const firstPage: Search = { query: '', page: 1, stage: 'all' }
const message = (err: unknown) => err instanceof Error ? err.message : '操作失败，请稍后再试。'

function StudyStats({ stats, start, disabled }: { stats: Stats; start: () => void; disabled: boolean }) {
  const { ready, total, mastered, week } = stats
  const high = Math.max(1, ...week.map(day => day.reviews))
  return <section className="fc-stats" aria-label="学习统计">
    <div className="fc-focus">
      <div>
        <span>今日待复习</span>
        <strong>{stats.due_today}<small> 张</small></strong>
        <small>{!ready && stats.next_due ? '下次 ' + formatDate(stats.next_due) :
          '现在可复习 ' + ready + ' 张' + (stats.due_today > ready ? ' · 稍后 ' + (stats.due_today - ready) + ' 张' : '')}</small>
      </div>
      <button className="note-primary" disabled={disabled || !ready} onClick={start}>开始复习</button>
    </div>
    <div className="fc-mastery">
      <span>已掌握</span>
      <strong>{mastered}<small> / {total} 张</small></strong>
      <progress value={mastered} max={total || 1} aria-label="已掌握比例" />
    </div>
    <div className="fc-activity">
      <span>近 7 天 <b>今日 {week.at(-1)!.reviews} 次</b></span>
      <div className="fc-week">
        {week.map((day, index) => <div key={day.date} title={day.date + ' · ' + day.reviews + ' 次'}>
          <i style={{ height: 2 + 28 * day.reviews / high }} data-active={day.reviews > 0} />
          <small>{index === 6 ? '今天' : Number(day.date.slice(-2))}</small>
          <span>{day.reviews} 次</span>
        </div>)}
      </div>
    </div>
  </section>
}

function SourceLink({ card, open, disabled }: { card: Flashcard; open: Props['onOpen']; disabled: boolean }) {
  return card.note_id && <button className="text-button fc-source" title={card.note_title ?? undefined}
    disabled={disabled} onClick={() => open(card.note_id!)}>原笔记 · {card.note_title} ↗</button>
}

function ReviewSession({ account, onOpen, close, busy, setBusy, hidden }: {
  account: string; onOpen: Props['onOpen']; close: () => void; busy: boolean; setBusy: (busy: boolean) => void; hidden: boolean
}) {
  const [current, setCurrent] = useState<QueueItem | null>()
  const [revealedId, setRevealedId] = useState('')
  const revealed = revealedId === current?.card.id
  const [done, setDone] = useState(0)
  const [retry, setRetry] = useState(0)
  const [nextDue, setNextDue] = useState('')
  const [error, setError] = useState('')
  useEffect(() => {
    // Reading the original note can delete it and all linked cards. Recheck on return.
    if (hidden) return
    const controller = new AbortController()
    setError('')
    setCurrent(undefined)
    flashcardsApi.next(account, controller.signal).then(item => {
      if (!controller.signal.aborted) setCurrent(item)
    }).catch(err => { if (!controller.signal.aborted) setError(message(err)) })
    return () => controller.abort()
  }, [account, retry, done, hidden])

  async function rate(rating: number) {
    if (!current || !revealed || busy) return
    setBusy(true)
    try {
      const result = await flashcardsApi.rate(account, current.card, rating)
      setNextDue(formatDate(result.due))
      setRevealedId('')
      setCurrent(undefined)
      setDone(n => n + 1)
    } catch (err) {
      setError(message(err))
    } finally { setBusy(false) }
  }

  return <section className="fc-session">
    <div className="fc-top">
      <strong>本轮已复习 {done} 张</strong>
      <button className="text-button" disabled={busy} onClick={close}>结束复习</button>
    </div>
    {error ? <div role="alert" className="note-message note-error">{error}
      <button onClick={() => setRetry(n => n + 1)}>重新读取</button>
    </div> : current === undefined ? <p role="status">正在读取下一张卡片…</p>
      : current === null ? <div className="fc-end">
        <strong>当前到期的卡片已全部完成</strong>
        <p>{done ? '本轮复习记录已保存。' : '暂无可复习的卡片。'}</p>
        <button className="note-primary" onClick={close}>返回卡片列表</button>
      </div> : <>
        <article key={current.card.id} className="fc-flip" aria-live="polite">
          <div className="fc-top">
            <small>{stages[current.card.stage]} · 第 {current.card.reviews + 1} 次学习</small>
            <SourceLink card={current.card} open={onOpen} disabled={busy} />
          </div>
          <h3>{current.card.front}</h3>
          {revealed ? <div className="fc-answer"><small>参考答案</small><p>{current.card.back}</p></div>
            : <button className="note-primary" onClick={() => setRevealedId(current.card.id)}>查看答案</button>}
        </article>
        {revealed && <div className="fc-ratings" role="group" aria-label="选择本次记忆程度">
          {ratings.map((label, i) => <button key={label} aria-label={label} disabled={busy} onClick={() => void rate(i + 1)}>
            {label}<small>{reviewDelay(current.intervals[i])}后</small>
          </button>)}
        </div>}
        <p className="fc-caption">{revealed ? '选择记忆程度后，FSRS 将安排下次复习。'
          : nextDue ? '上一张已保存，下次复习于 ' + nextDue : '先试着回忆，再翻看答案。'}</p>
      </>}
  </section>
}

function Editor({ account, card, busy, setBusy, onDirty, close }: {
  account: string; card?: Flashcard; busy: boolean; setBusy: (busy: boolean) => void
  onDirty: (dirty: boolean) => void; close: (saved?: string) => void
}) {
  const [front, setFront] = useState(card?.front ?? '')
  const [back, setBack] = useState(card?.back ?? '')
  const [noteId, setNoteId] = useState('')
  const [notes, setNotes] = useState<StudyNote[]>([])
  const [noteError, setNoteError] = useState('')
  const [error, setError] = useState('')
  const dirty = front !== (card?.front ?? '') || back !== (card?.back ?? '') || !!noteId
  useEffect(() => { onDirty(dirty) }, [dirty, onDirty])
  useEffect(() => {
    if (card) return
    const controller = new AbortController()
    studySources(account, controller.signal).then(data => {
      if (!controller.signal.aborted) setNotes(data)
    }).catch(err => { if (!controller.signal.aborted) setNoteError(message(err)) })
    return () => controller.abort()
  }, [account, card])
  async function save() {
    if (busy || !front.trim() || !back.trim()) return
    setBusy(true)
    const faces = { front: front.trim(), back: back.trim() }
    try {
      if (card) await flashcardsApi.edit(account, card, faces)
      else await flashcardsApi.create(account, faces, noteId)
      close(card ? '已保存修改，复习进度不变。' : '卡片已加入今日复习。')
    } catch (err) { setError(message(err)) }
    finally { setBusy(false) }
  }
  return <fieldset disabled={busy} className="fc-editor">
    <h2>{card ? '编辑卡片' : '手动制卡'}</h2>
    <label>正面 · 问题
      <textarea autoFocus aria-label="卡片正面" rows={2} placeholder="写下一个可以独立回答的问题"
        value={front} maxLength={500} onChange={e => setFront(e.target.value)} />
    </label>
    <label>背面 · 答案
      <textarea aria-label="卡片背面" rows={5} placeholder="用自己的话写出核心要点"
        value={back} maxLength={2400} onChange={e => setBack(e.target.value)} />
    </label>
    {!card && <label>关联笔记（可选）
      <select aria-label="关联笔记" value={noteId} onChange={e => setNoteId(e.target.value)}>
        <option value="">独立卡片</option>
        {notes.map(note => <option key={note.id} value={note.id}>{note.title} · {formatDate(note.updated_at)}</option>)}
      </select>
    </label>}
    {noteError && <p role="alert">{noteError}</p>}
    <small>{card ? '编辑不会重置复习进度。' : noteId ? '删除关联笔记时，这张卡片及其复习记录会一起删除。' : '独立卡片不关联笔记，手动创建不消耗 AI 额度。'}</small>
    {error && <p className="note-message note-error" role="alert">{error}</p>}
    <div className="fc-actions">
      <button className="note-secondary" onClick={() => { if (!dirty || window.confirm('放弃未保存的卡片修改？')) close() }}>取消</button>
      <button className="note-primary" disabled={!dirty || !front.trim() || !back.trim()} onClick={() => void save()}>
        {busy ? '保存中…' : '保存卡片'}</button>
    </div>
  </fieldset>
}

export default function FlashcardsPage({ account, initialNoteIds, initialCourseId, onOpen, onBlockChange, hidden }: Props) {
  const [mode, setMode] = useState<'library' | 'editor' | 'review' | 'generate'>(
    initialNoteIds?.length || initialCourseId ? 'generate' : 'library')
  const [editing, setEditing] = useState<Flashcard>()
  const [busy, setBusy] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [search, setSearch] = useState(firstPage)
  const [board, setBoard] = useState<Board>()
  const [reload, setReload] = useState(0)
  useEffect(() => {
    if (!hidden) onBlockChange(dirty, busy)
  }, [dirty, busy, hidden, onBlockChange])
  useEffect(() => () => onBlockChange(false, false), [onBlockChange])
  useEffect(() => {
    if (!dirty && !busy) return
    function warn(event: BeforeUnloadEvent) { event.preventDefault(); event.returnValue = true }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty, busy])
  useEffect(() => {
    if (mode !== 'library' || hidden) return
    const controller = new AbortController()
    const { signal } = controller
    setError('')
    const timer = window.setTimeout(async () => {
      try {
        const data = await flashcardsApi.search(account, search, signal)
        if (!signal.aborted) setBoard(data)
      } catch (err) { if (!signal.aborted) setError(message(err)) }
    }, search.query ? 240 : 0)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [account, search, mode, hidden, reload])
  useEffect(() => {
    if (hidden || mode !== 'library' || !board) return
    const { ready, next_due } = board.stats
    const refresh = () => setReload(n => n + 1)
    const delay = !ready && next_due ? Date.parse(next_due) - Date.now() : 60000
    const timer = window.setTimeout(refresh, Math.max(1000, Math.min(delay + 100, 60000)))
    window.addEventListener('focus', refresh)
    return () => { window.clearTimeout(timer); window.removeEventListener('focus', refresh) }
  }, [mode, hidden, board])

  function close(saved = '') {
    setDirty(false)
    setEditing(undefined)
    setNotice(saved)
    setError('')
    if (saved && !editing) setSearch(firstPage)
    setMode('library')
  }
  async function generate(input: StudyInput, version: number, signal: AbortSignal) {
    setBusy(true)
    try {
      const cards = await flashcardsApi.generate(account, input, version, signal)
      close('已生成 ' + cards.length + ' 张卡片，可先核对答案再复习。')
    } finally { setBusy(false) }
  }
  async function remove(card: Flashcard) {
    if (busy || !window.confirm('永久删除这张卡片和全部复习记录？不会删除原笔记。')) return
    setBusy(true)
    try {
      await flashcardsApi.remove(account, card)
      setReload(n => n + 1)
      setNotice('卡片已删除。')
    } catch (err) { setError(message(err)) }
    finally { setBusy(false) }
  }
  const page = board?.page ?? 1
  const pages = board && Math.ceil(board.matched / board.page_size)
  return <div className="flashcards" hidden={hidden}>
    {mode === 'review' ? <ReviewSession account={account} onOpen={onOpen} hidden={hidden} busy={busy} setBusy={setBusy} close={() => close()} />
      : mode === 'editor' ? <Editor account={account} card={editing} busy={busy} setBusy={setBusy} onDirty={setDirty} close={close} />
      : mode === 'generate' ? <>
        <div className="fc-top"><h2>AI 制卡</h2>
          <button disabled={busy} className="text-button" onClick={() => close()}>返回卡片列表</button></div>
        <StudyGenerator account={account} kind="cards" disabled={busy} initialNoteIds={initialNoteIds}
          initialCourseId={initialCourseId} onGenerate={generate} />
        <p className="fc-caption">卡片会关联对应的原笔记。删除原笔记时，关联卡片及复习记录会一起删除。</p>
      </> : <>
        <div className="fc-top">
          <h2>我的卡片{board && <small> {board.stats.total} 张</small>}</h2>
          <div className="fc-actions">
            <button className="note-secondary" disabled={busy} onClick={() => setMode('editor')}>手动制卡</button>
            <button className="note-primary" disabled={busy} onClick={() => setMode('generate')}>AI 制卡</button>
          </div>
        </div>
        {error ? <div role="alert" className="note-message note-error">{error}
          <button onClick={() => setReload(n => n + 1)}>重新读取</button></div>
          : notice && <p className="note-message note-success" role="status">{notice}</p>}
        {!board && !error && <p role="status">正在读取卡片…</p>}
        {board && (!board.stats.total ? <section className="fc-empty">
          <svg width="134" height="92" viewBox="0 0 134 92" aria-hidden="true">
            <rect x="15" y="17" width="78" height="55" rx="7" fill="#ccdecb" transform="rotate(-14 54 44)" />
            <rect x="30" y="12" width="80" height="56" rx="7" fill="#4c775f" transform="rotate(-4 70 40)" />
            <g transform="rotate(8 82 53)">
              <rect x="42" y="24" width="80" height="56" rx="7" fill="#fffdf6" stroke="#83a990" />
              <path d="M55 38h31M55 49h53M55 58h45M55 67h22" stroke="#9cb9a7" strokeWidth="3" strokeLinecap="round"/>
              <path d="M97 24v16l5-4 5 4V24" fill="#d7964c"/>
            </g>
          </svg>
          <h3>把知识点放进第一张卡片</h3>
          <p>手动写下问题和答案，或从笔记、课程中生成卡片。<br />复习时先尝试回忆，FSRS 会根据你的反馈安排下一次复习。</p>
        </section> : <>
          <StudyStats stats={board.stats} disabled={busy} start={() => setMode('review')} />
          <div className="fc-filter">
            <input type="search" aria-label="搜索卡片" placeholder="搜索正面、背面或原笔记标题" maxLength={100}
              value={search.query} onChange={e => setSearch({ ...search, query: e.target.value, page: 1 })} />
            <select aria-label="卡片状态" value={search.stage}
              onChange={e => setSearch({ ...search, stage: e.target.value as Search['stage'], page: 1 })}>
              {Object.entries(filters).map(([key, label]) => <option value={key} key={key}>{label}</option>)}
            </select>
          </div>
          <section className="fc-list" aria-label="卡片列表">
            {board.cards.map(item => <details key={item.id}>
              <summary><span className="fc-tag" data-stage={item.stage}>{stages[item.stage]}</span>
                <strong>{item.front}</strong>
                <time dateTime={item.due}>{Date.parse(item.due) <= Date.now() ? '现在可复习' : formatDate(item.due)}</time>
                <svg height="16" width="16" viewBox="0 0 16 16" aria-hidden="true"><path d="m3 6 5 5 5-5" fill="none" stroke="currentColor" strokeWidth="1.6"/></svg>
              </summary>
              <div className="fc-detail">
                <p>{item.back}</p>
                <small>已复习 {item.reviews} 次 · {item.model || '手动制卡'} · 下次复习 {formatDate(item.due)}</small>
                <div className="fc-actions">
                  <SourceLink card={item} open={onOpen} disabled={busy} />
                  <button className="text-button" disabled={busy} onClick={() => { setEditing(item); setMode('editor') }}>编辑</button>
                  <button className="text-button fc-danger" disabled={busy} onClick={() => void remove(item)}>删除</button>
                </div>
              </div>
            </details>)}
            {!board.matched && <p className="fc-caption">没有匹配的卡片，请调整关键词或筛选条件。</p>}
          </section>
          {!!pages && pages > 1 && <div className="fc-actions fc-pager">
            <button className="text-button" disabled={page === 1} onClick={() => setSearch({ ...search, page: page - 1 })}>上一页</button>
            <span>{page} / {pages}</span>
            <button className="text-button" disabled={page === pages} onClick={() => setSearch({ ...search, page: page + 1 })}>下一页</button>
          </div>}
          <p className="fc-caption">FSRS 目标记忆率 90%。进入巩固阶段且记忆稳定性达到 21 天时标为已掌握。到期卡片按时间先后复习。</p>
        </>)}
      </>}
  </div>
}
