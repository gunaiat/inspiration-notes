import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { aiApi, type AiStatus } from './aiApi'
import { answerSnippet, chatApi, type ChatInput, type Turn } from './chatApi'
import type { Note, VideoSource } from './notesApi'
import { NoteBody } from './NoteReader'
import { videoUrl } from './videoLink'
import { formatTime } from './videoTimeline'

interface Props {
  account: string
  note: Note
  source?: VideoSource | null
  open: boolean
  suggestion?: ChatInput
  saving: boolean
  onHide: () => void
  onPending: (value: boolean) => void
  onAdd: (turn: Turn) => Promise<void>
}

const starterQuestions = [
  '用三句话概括这篇笔记的核心观点。',
  '有哪些概念容易混淆？请举例对比。',
  '根据这篇笔记出三道自测题，附参考答案。',
]
const empty: ChatInput = { question: '', selection: '' }
const message = (err: unknown) => err instanceof Error ? err.message : '操作失败，请重试。'

function Question({ question, selection }: ChatInput) {
  return <div className="chat-question">
    {selection && <details><summary>引用的文字</summary>{selection}</details>}
    {question}
  </div>
}

function Sources({ turn, url }: { turn: Turn; url?: string }) {
  if (!turn.citations.length) return null
  return <details className="chat-sources">
    <summary>核对引用 · {turn.citations.length}</summary>
    {turn.citations.map(ref => {
      const target = ref.kind === 'transcript' && ref.seconds !== null && videoUrl(url, ref.seconds)
      return <blockquote key={ref.id}>
        <strong>[{ref.id}] {ref.kind === 'transcript' ? '原文字幕' : '笔记'}</strong>
        {target && ref.seconds !== null && <a href={target} target="_blank" rel="noreferrer noopener">
          {formatTime(ref.seconds)} ↗
        </a>}
        <p>{ref.text}</p>
      </blockquote>
    })}
  </details>
}

export default function NoteChat({ account, note, source, open, suggestion, onPending, onHide, onAdd, saving }: Props) {
  const [draft, setDraft] = useState(suggestion ?? empty)
  const [turns, setTurns] = useState<Turn[]>([])
  const [status, setStatus] = useState<AiStatus>()
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [retry, setRetry] = useState(0)
  const [action, setAction] = useState<'ask' | 'clear'>()
  const [answer, setAnswer] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const input = useRef<HTMLTextAreaElement>(null)
  const list = useRef<HTMLDivElement>(null)
  const follow = useRef(true)
  const request = useRef<AbortController | null>(null)
  const busy = !!action || saving
  const exhausted = status && status.call_limit !== null && status.calls >= status.call_limit
  const canAsk = status?.configured && !exhausted && !loadError && !loading && !busy && draft.question.trim()
  const added = useMemo(() => new Set(turns.filter(turn => note.content.includes(answerSnippet(turn)))
    .map(turn => turn.id)), [turns, note.content])

  useEffect(() => () => request.current?.abort(), [])

  useEffect(() => {
    if (!open || action) return
    let controller: AbortController
    async function load() {
      if (request.current) return
      controller?.abort()
      controller = new AbortController()
      const { signal } = controller
      setLoading(true)
      setLoadError('')
      const [history, model] = await Promise.allSettled([
        chatApi.history(account, note.id, signal), aiApi.status(account, signal),
      ])
      if (signal.aborted) return
      if (history.status === 'fulfilled') setTurns(history.value)
      else setTurns([])
      if (model.status === 'fulfilled') setStatus(model.value)
      else setStatus(undefined)
      if (history.status === 'rejected') setLoadError(message(history.reason))
      else if (model.status === 'rejected') setLoadError(message(model.reason))
      setLoading(false)
    }
    void load()
    window.addEventListener('focus', load)
    return () => {
      controller?.abort()
      window.removeEventListener('focus', load)
    }
  }, [account, note.id, open, action, retry])

  useEffect(() => {
    if (!suggestion) return
    setDraft(suggestion)
    setNotice('')
    setError('')
    input.current?.focus()
  }, [suggestion])

  useLayoutEffect(() => {
    if (open && list.current && follow.current) list.current.scrollTop = list.current.scrollHeight
  }, [open, turns, action, answer])

  function prepare(question: string) {
    setDraft({ ...draft, question })
    input.current?.focus()
  }

  async function run(kind: 'ask' | 'clear') {
    if (busy || request.current || (kind === 'ask' && !canAsk)) return
    if (kind === 'clear' && !window.confirm('确定清空这篇笔记的问答记录吗？已添加到笔记的内容会保留。此操作无法撤销。')) return
    const controller = new AbortController()
    const { signal } = controller
    request.current = controller
    follow.current = true
    onPending(true)
    setAction(kind)
    setAnswer('')
    setError('')
    setNotice('')
    try {
      if (kind === 'clear') {
        await chatApi.clear(account, note.id, signal)
        setTurns([])
        setNotice('已清空问答记录。')
      } else if (status) {
        const turn = await chatApi.ask(account, note, draft, status.model_version, signal,
          text => setAnswer(previous => previous + text), source?.version)
        setTurns(items => [...items, turn].slice(-50))
        setDraft(empty)
      }
    } catch (err) {
      if (signal.aborted) setNotice('已停止接收回答。本次提问可能已消耗额度。')
      else setError(message(err))
    } finally {
      request.current = null
      setAction(undefined)
      setAnswer('')
      onPending(false)
    }
  }

  async function add(turn: Turn) {
    setError('')
    setNotice('')
    try {
      await onAdd(turn)
      setNotice('已添加到笔记末尾并保存。')
    } catch (err) { setError(message(err)) }
  }

  return <aside className="note-chat" aria-label="AI 问答" hidden={!open}>
    <header className="chat-header">
      <h2>AI 问答</h2>
      {!!turns.length && <button className="text-button" disabled={busy || loading} onClick={() => run('clear')}>清空对话</button>}
      <button className="chat-close" aria-label="收起问答" onClick={onHide}>
        <svg width="17" height="17" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
          <path d="M5 5l14 14M5 19 19 5"/>
        </svg>
      </button>
    </header>
    <div ref={list} className="chat-history" role="region" aria-label="问答记录" onScroll={event => {
      const el = event.currentTarget
      follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48
    }}>
      {!turns.length && !action && !loading && <div className="chat-welcome">
        <strong>想了解这篇笔记的哪部分？</strong>
        <p>选中{source?.transcript ? '正文或字幕' : '正文'}中的文字，可以解释、总结、翻译或扩写。</p>
        {starterQuestions.map(question => <button key={question} onClick={() => prepare(question)}>
          {question}<span aria-hidden="true">↗</span>
        </button>)}
      </div>}
      {turns.map(turn => <article className="chat-turn" key={turn.id}>
        <Question question={turn.question} selection={turn.selection} />
        <div className="chat-speaker">{turn.model}</div>
        <div className="note-reader chat-answer"><NoteBody content={turn.answer} /></div>
        <Sources turn={turn} url={source?.url} />
        <button className="text-button chat-add" disabled={busy || added.has(turn.id)} onClick={() => add(turn)}>
          {added.has(turn.id) ? '已添加到笔记' : '＋ 添加到笔记'}
        </button>
      </article>)}
      {action === 'ask' && <div className="chat-turn">
        <Question {...draft} />
        <div className="chat-speaker" role="status">{answer ? '正在回答…' : '正在查阅笔记…'}</div>
        <div className="chat-live">{answer}</div>
      </div>}
    </div>
    <form className="chat-compose" onSubmit={event => { event.preventDefault(); void run('ask') }}>
      {loadError && <div className="chat-error" role="alert">{loadError}
        <button type="button" onClick={() => setRetry(n => n + 1)}>重试</button></div>}
      {error && <div className="chat-error" role="alert">{error}</div>}
      {notice && <div className="chat-notice" role="status">{notice}</div>}
      <div className="chat-model">
        <span title={status?.provider_host}>{loading ? '正在读取问答设置…' : !status?.configured ? '当前模型不可用'
          : (status.personal ? '个人模型' : '系统模型') + ' · ' + status.model}</span>
        <a href="/?page=models" target="_blank" rel="noreferrer noopener">模型设置 ↗</a>
      </div>
      <div className="chat-input">
        {draft.selection && action !== 'ask' && <div className="chat-quote">
          <span title={draft.selection}>{draft.selection}</span>
          <button type="button" disabled={busy} onClick={() => setDraft({ ...draft, selection: '' })} aria-label="移除引用">×</button>
        </div>}
        <textarea aria-label="向 AI 提问" ref={input} placeholder={action === 'ask' ? '正在生成回答…' : '输入问题，Ctrl + Enter 发送'} rows={3}
          maxLength={2000} value={action === 'ask' ? '' : draft.question} readOnly={!!action}
          onChange={event => setDraft({ ...draft, question: event.target.value })}
          onKeyDown={event => {
            if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
              event.preventDefault()
              void run('ask')
            }
          }} />
        <div className="chat-actions">
          <span>{exhausted ? '额度已用完' : draft.question.length > 1800 ? draft.question.length + ' / 2,000 字' : '每次提问计 1 次额度'}</span>
          {action === 'ask' ? <button type="button" className="note-secondary" onClick={() => request.current?.abort()}>停止回答</button>
            : <button type="submit" className="note-primary" disabled={!canAsk}>发送</button>}
        </div>
      </div>
      <p>发送时，问题、选段、相关笔记与字幕及最近 6 轮对话会交给{status?.personal ? status.provider_host : '当前模型'}处理。本机保留最近 50 轮。</p>
    </form>
  </aside>
}
