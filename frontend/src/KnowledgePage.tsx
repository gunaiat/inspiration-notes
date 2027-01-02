import { useCallback, useEffect, useEffectEvent, useRef, useState } from 'react'
import { aiApi, type AiStatus } from './aiApi'
import { notesApi, type Note } from './notesApi'
import { organizationApi, type Folder } from './organizationApi'
import {
  knowledgeApi, sessionScope, answerNote, type Answer, type Conversation, type NoteRef, type Passage, type Search, type Scope,
} from './knowledgeApi'
import { History, KIcon, ScopePicker, scopeName } from './KnowledgeDialogs'
import { KnowledgeIndex } from './KnowledgeIndex'
import { Evidence, KnowledgeAnswer, Welcome } from './KnowledgeResults'
import './knowledge.css'

interface Props {
  account: string
  initialScope?: Scope
  hidden: boolean
  onBlockChange: (dirty: boolean, busy: boolean) => void
  onOpen: (note: Note, passage?: Passage) => void
  onLibrary: () => void
}
type Action = 'ask' | 'search' | 'history' | 'remove' | 'save' | 'read'
const message = (e: unknown) => e instanceof Error ? e.message : '操作失败，请稍后重试。'

export default function KnowledgePage({ account, initialScope, hidden, onBlockChange, onOpen, onLibrary }: Props) {
  const [scope, setScope] = useState<Scope>(initialScope ?? {})
  const [catalog, setCatalog] = useState<NoteRef[]>([])
  const [folders, setFolders] = useState<Folder[]>([])
  const [sessions, setSessions] = useState<Conversation[]>([])
  const [session, setSession] = useState<string>()
  const [turns, setTurns] = useState<Answer[]>([])
  const [search, setSearch] = useState<(Search & { query: string })>()
  const [saved, setSaved] = useState<Record<string, string>>({})
  const [modal, setModal] = useState<'scope' | 'history'>()
  const [status, setStatus] = useState<AiStatus>()
  const [ready, setReady] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [reload, setReload] = useState(0)
  const [error, setError] = useState('')
  const [draft, setDraft] = useState('')
  const [stream, setStream] = useState('')
  const [action, setAction] = useState<Action>()
  const input = useRef<HTMLTextAreaElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const request = useRef<AbortController | null>(null)
  const follow = useRef(true)
  const busy = !!action
  const asking = action === 'ask'
  const empty = ready && !catalog.length
  const stale = ready && (scope.noteIds?.some(id => !catalog.some(note => note.id === id)) ||
    !!scope.folderId && !folders.some(folder => folder.id === scope.folderId))
  const disabled = !ready || busy || stale || empty || !draft.trim()
  const exhausted = status?.call_limit != null && status.calls >= status.call_limit
  const canAsk = !disabled && !!status?.configured && !exhausted

  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    if (hidden) return
    onBlockChange(false, busy)
    return () => onBlockChange(false, false)
  }, [busy, hidden, onBlockChange])

  const reset = useCallback((next: Scope, nextDraft = '') => {
    setSession(undefined)
    setScope(next)
    setTurns([])
    setSearch(undefined)
    setDraft(nextDraft)
    setStream('')
    setError('')
    setModal(undefined)
    follow.current = true
  }, [])

  // Reading a match can also edit the note or its transcript. Re-run the local
  // query on return, without replacing a newer search or reopening closed results.
  async function refreshMatches(signal: AbortSignal) {
    if (!search || request.current) return
    try {
      const result = await knowledgeApi.search(account, scope, search.query, signal)
      if (!signal.aborted) setSearch(prev => prev === search ? { ...result, query: search.query } : prev)
    } catch (err) {
      if (!signal.aborted && !request.current) {
        setSearch(prev => prev === search ? undefined : prev)
        setError(message(err))
      }
    }
  }
  const refreshOnLoad = useEffectEvent(refreshMatches)

  useEffect(() => {
    if (hidden) return
    const controller = new AbortController()
    const { signal } = controller
    async function load() {
      try {
        const [all, groups, history, model] = await Promise.all([
          knowledgeApi.catalog(account, signal), organizationApi.folders(account, signal),
          knowledgeApi.sessions(account, signal), aiApi.status(account, signal).catch(() => undefined),
        ])
        if (signal.aborted) return
        setCatalog(all)
        const available = new Set(all.map(note => note.id))
        setSaved(prev => Object.fromEntries(Object.entries(prev).filter(([, id]) => available.has(id))))
        setFolders(groups)
        setSessions(history)
        setStatus(model)
        setLoadError('')
        if (session && !history.some(item => item.id === session)) {
          reset({})
          setError('原对话或关联的笔记已被删除。')
        } else {
          await refreshOnLoad(signal)
        }
        if (!signal.aborted) setReady(true)
      } catch (err) {
        if (!signal.aborted) { setReady(false); setLoadError(message(err)) }
      }
    }
    const refresh = () => { if (!request.current) setReload(n => n + 1) }
    void load()
    window.addEventListener('focus', refresh)
    return () => { controller.abort(); window.removeEventListener('focus', refresh) }
  }, [account, hidden, reload, session, reset])

  useEffect(() => {
    if (!search && panel.current && follow.current) panel.current.scrollTop = panel.current.scrollHeight
  }, [stream, turns, asking, search])

  async function run(kind: Action, work: (signal: AbortSignal) => Promise<void>) {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setError('')
    setAction(kind)
    try { await work(controller.signal) }
    catch (err) {
      setError(controller.signal.aborted ? '已停止接收回答。已发出的请求可能计费，请先查看历史对话。' : message(err))
    } finally {
      request.current = null
      setAction(undefined)
      if (kind === 'save' || kind === 'ask' || kind === 'remove') setReload(n => n + 1)
    }
  }

  function ask() {
    if (!canAsk || !status) return
    void run('ask', async signal => {
      setSearch(undefined)
      follow.current = true
      setStream('')
      const done = await knowledgeApi.ask(account, scope, draft, session, status.model_version, signal,
        text => setStream(previous => previous + text))
      setSession(done.session.id)
      setTurns(prev => [...prev, done.turn].slice(-50))
      setSessions(prev => [done.session, ...prev.filter(s => s.id !== done.session.id)])
      setStream('')
      setDraft('')
    })
  }

  function lookup() {
    if (disabled) return
    void run('search', async signal => {
      const result = await knowledgeApi.search(account, scope, draft, signal)
      setSearch({ ...result, query: draft.trim() })
      panel.current?.scrollTo(0, 0)
    })
  }

  function read(id: string, passage?: Passage) {
    void run('read', async signal => {
      const note = await notesApi.get(account, id, signal)
      if (!signal.aborted) {
        // Hide previous evidence until the return from the reader has been
        // checked for edits, subtitle corrections and permanent deletions.
        setReady(false)
        onOpen(note, passage)
      }
    })
  }

  function save(turn: Answer) {
    void run('save', async () => {
      const note = await notesApi.create(account, answerNote(turn))
      setSaved(prev => ({ ...prev, [turn.id]: note.id }))
    })
  }

  function pick(item: Conversation) {
    void run('history', async signal => {
      const previous = await knowledgeApi.history(account, item.id, signal)
      reset(sessionScope(item))
      setSession(item.id)
      setTurns(previous)
    })
  }
  function remove(item: Conversation) {
    if (!window.confirm('永久删除对话《' + item.title + '》？已另存的笔记会保留。')) return
    void run('remove', async signal => {
      await knowledgeApi.remove(account, item.id, signal)
      if (session === item.id) reset({})
      setSessions(prev => prev.filter(s => s.id !== item.id))
    })
  }
  function prepare(question: string) {
    setDraft(question)
    input.current?.focus()
  }

  return <section className="kb" aria-label="知识库问答" hidden={hidden}>
    <div className="heading-row">
      <div><p className="eyebrow">KNOWLEDGE BASE <span>✳</span></p><h1>知识库问答</h1></div>
      <div className="kb-actions">
        <button className="note-secondary" disabled={busy || !ready} onClick={() => { setError(''); setModal('history') }}>
          <KIcon name="history" />历史对话
        </button>
        <button className="note-primary" disabled={busy} onClick={() => { reset(stale ? {} : scope); input.current?.focus() }}>
          <KIcon name="add" />新对话
        </button>
      </div>
    </div>
    <div className="kb-panel">
      <div className="kb-range">
        <div className="kb-scope">
          <span>检索与问答范围</span>
          <button disabled={busy || !ready} aria-haspopup="dialog" aria-label="选择问答范围" onClick={() => setModal('scope')}>
            <KIcon name={scope.folderId ? 'folder' : 'notebook'} />
            <strong>{ready ? scopeName(scope, folders) : '加载中'}</strong>
            <KIcon name="more" size={14} />
          </button>
          {ready && <small>{stale ? '范围已变化，请重选' : scope.folderId ? '含子文件夹'
            : scope.noteIds ? '指定笔记' : '共 ' + catalog.length + ' 篇'}</small>}
        </div>
        {ready && !empty && !hidden && <KnowledgeIndex account={account} reload={reload}
          onReady={signal => { if (search?.mode === 'keyword') void refreshMatches(signal) }} />}
      </div>
      <div className="kb-scroll" ref={panel} aria-busy={!ready} onScroll={event => {
        const el = event.currentTarget
        follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 55
      }}>
        {search ? <section className="kb-matches">
          <header>
            <h2>「{search.query}」的检索结果</h2>
            <button className="text-button" disabled={busy} onClick={() => { setSearch(undefined); follow.current = true }}>
              {session ? '返回对话' : '关闭结果'}<KIcon name="close" />
            </button>
          </header>
          <p role="status">
            {search.mode && <strong>{search.mode === 'hybrid' ? '关键词 + 语义检索' : '关键词检索'} · </strong>}
            在 {search.total_notes} 篇笔记中检索，{search.results.length
              ? '显示 ' + search.results.length + ' 个相关片段。点击标题定位原文。'
              : '未找到匹配片段，请换个说法或调整范围。'}
            {search.message && <span className="kb-fallback">{search.message}</span>}
          </p>
          <Evidence passages={search.results} onRead={read} busy={busy} />
        </section> : <>
          {!turns.length && !asking && <Welcome empty={empty} busy={busy || !ready} onPrepare={prepare} onLibrary={onLibrary} />}
          {turns.map(turn => <KnowledgeAnswer key={turn.id} turn={turn} savedId={saved[turn.id]} busy={busy} onRead={read} onSave={save} />)}
          {asking && <article className="kb-turn">
            <h2>{draft}</h2>
            <div className="kb-byline" role="status"><span>✳</span>{stream ? '正在回答…' : '正在检索相关笔记…'}</div>
            <div className="kb-stream">{stream}</div>
          </article>}
        </>}
      </div>
      <div className="kb-compose">
        {loadError && <div className="kb-error" role="alert">{loadError} <button onClick={() => setReload(n => n + 1)}>重试</button></div>}
        {error && modal !== 'history' && <p role="alert" className="kb-error">{error}</p>}
        <form onSubmit={event => { event.preventDefault(); ask() }}>
          <textarea aria-label="向知识库提问" ref={input} rows={2} maxLength={2000} readOnly={busy}
            placeholder="输入关键词或问题，例如「怎样撤回已经推送的提交？」" value={asking ? '' : draft}
            onChange={event => setDraft(event.target.value)}
            onKeyDown={event => {
              if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
                event.preventDefault()
                ask()
              }
            }} />
          <div className="kb-tools">
            <a href="/?page=models" target="_blank" rel="noopener noreferrer" title={status?.provider_host || '模型设置'}>
              {exhausted ? '额度已用完' : status?.configured ? (status.personal ? '个人 · ' : '系统 · ') + status.model : '配置模型'} ↗
            </a>
            <button type="button" className="note-secondary" disabled={disabled} onClick={lookup}>
              <KIcon name="search" />{action === 'search' ? '检索中…' : '检索原文'}
            </button>
            {asking ? <button type="button" className="note-secondary" onClick={() => request.current?.abort()}>停止回答</button>
            : <button className="note-primary" type="submit" disabled={!canAsk} title="Ctrl / Command + Enter 发送">
              <KIcon name="send" />AI 提问
            </button>}
          </div>
        </form>
        <p>索引与检索在本机离线完成，不收费。每次 AI 提问计 1 次额度，会将问题、相关片段和最近 6 轮对话节选发给当前模型。</p>
      </div>
    </div>
    {modal === 'scope' && <ScopePicker scope={scope} catalog={catalog} folders={folders} active={!!session}
      onChoose={next => reset(next, draft)} onClose={() => setModal(undefined)} />}
    {modal === 'history' && <History sessions={sessions} folders={folders} current={session} busy={busy} error={error}
      onPick={pick} onRemove={remove} onClose={() => setModal(undefined)} />}
  </section>
}
