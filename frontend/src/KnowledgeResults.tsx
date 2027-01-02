import { useMemo } from 'react'
import { NoteBody } from './NoteReader'
import { formatTime } from './videoTimeline'
import type { Answer, Passage } from './knowledgeApi'
import { KIcon } from './KnowledgeDialogs'
import { passagePreview } from './knowledgePassages'

type Read = (id: string, passage?: Passage) => void
const labels = { keyword: '关键词匹配', semantic: '语义匹配', hybrid: '关键词 + 语义', sample: '范围取样' }

export function Evidence({ passages, busy, onRead }: {
  passages: Passage[]; busy: boolean; onRead: Read
}) {
  const previews = useMemo(() => passages.map(passagePreview), [passages])
  return <div className="kb-evidence">{passages.map((p, index) => <div key={p.id}>
    <button type="button" disabled={busy} onClick={() => onRead(p.note_id, p)} title={'打开笔记 · ' + p.title}>
      <span>[{p.id}]</span><strong>{p.title}</strong><KIcon name="arrow" size={13} />
      <small>
        {p.match && <span data-match={p.match}>{labels[p.match]}</span>}
        {p.kind === 'note' ? '笔记正文' : '原文字幕'}{p.seconds != null && ' · ' + formatTime(p.seconds)}
      </small>
    </button>
    <p>{previews[index]}</p>
  </div>)}</div>
}

export function KnowledgeAnswer({ turn, busy, savedId, onRead, onSave }: {
  turn: Answer; busy: boolean; savedId?: string; onRead: Read; onSave: (turn: Answer) => void
}) {
  const count = new Set(turn.citations.map(citation => citation.note_id)).size
  return <article className="kb-turn">
    <h2>{turn.question}</h2>
    <div className="kb-byline">
      <span>✳</span> {turn.model}
      {turn.mode && <small>· {turn.mode === 'hybrid' ? '关键词 + 语义检索' : '关键词检索'}</small>}
    </div>
    {turn.message && <p className="kb-fallback">{turn.message}</p>}
    <div className="note-reader kb-markdown"><NoteBody content={turn.answer} /></div>
    <div className="kb-reference">
      {count ? <details>
        <summary>核对引用 · {count} 篇笔记，{turn.citations.length} 个片段</summary>
        <Evidence passages={turn.citations} busy={busy} onRead={onRead} />
      </details> : <span>本条回答没有可核对的引用</span>}
      <button className="text-button" disabled={busy} onClick={() => savedId ? onRead(savedId) : onSave(turn)}>
        <KIcon name={savedId ? 'arrow' : 'save'} />{savedId ? '打开已存笔记' : '保存为新笔记'}
      </button>
    </div>
  </article>
}

const starters = [
  ['idea', '梳理要点', '梳理这些笔记中的核心观点，用要点列出依据与例子。'],
  ['compare', '对比观点', '不同笔记有哪些相同和不同的观点？请用表格梳理并标明出处。'],
  ['quiz', '出题自测', '根据笔记中的重要概念出 5 道自测题，最后给出答案和依据。'],
] as const

export function Welcome({ empty, busy, onPrepare, onLibrary }: {
  empty: boolean; busy: boolean; onPrepare: (q: string) => void; onLibrary: () => void
}) {
  return <div className="kb-welcome">
    <svg className="kb-books" viewBox="0 0 132 86" fill="none" aria-hidden="true">
      <ellipse cx="67" cy="75" rx="54" ry="6" fill="#eaf2e9"/>
      <g stroke="#51816c" strokeWidth="1.6" strokeLinejoin="round" strokeLinecap="round">
        <path fill="#dfeddf" d="M23 29q21-4 43 6 21-10 43-6v43q-22-4-43 3-21-7-43-3Z"/>
        <path fill="#fff" d="M29 21q20 0 37 12 17-12 37-12v45q-19 0-37 9-18-9-37-9Z"/>
        <path d="M66 33v42M36 36q10 1 20 7m-20 1q10 1 20 7m-20 1q10 1 15 4m25-6q10-5 19-6m-19 14q9-5 15-5" stroke="#8faf9b"/>
        <path fill="#53866a" d="m79 28 10-4v18l-5-2-5 6Z"/>
        <path fill="#f6d592" stroke="#bd8d45" d="m64 4 3 8 8 3-8 3-3 8-3-8-8-3 8-3ZM115 29l2 5 5 2-5 2-2 5-2-5-5-2 5-2Z"/>
        <path d="M13 43v8m-4-4h8M99 7v8m-4-4h8"/>
      </g>
    </svg>
    <h2>{empty ? '知识库里还没有笔记' : '从你的笔记中找答案'}</h2>
    <p>{empty ? '保存第一篇笔记后，就能在这里搜索和提问。' : '用自己的话查找正文和字幕，或让 AI 整理多篇笔记。点击引用即可回到原文。'}</p>
    {empty ? <button className="note-secondary" onClick={onLibrary}>前往我的笔记</button> :
      <div className="kb-starters">{starters.map(([icon, label, prompt]) =>
        <button key={icon} disabled={busy} title={prompt} onClick={() => onPrepare(prompt)}><KIcon name={icon} />{label}</button>)}
      </div>}
  </div>
}
