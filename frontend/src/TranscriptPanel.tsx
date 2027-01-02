import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { notesApi, type VideoSource } from './notesApi'
import { isLocalMedia, platformName, videoUrl } from './videoLink'
import { formatTime, matchingCues, type Cue } from './videoTimeline'
import type { Passage } from './knowledgeApi'
import { cueAtPassage } from './knowledgePassages'

interface Props {
  account: string
  id: string
  title: string
  source: VideoSource
  cues: Cue[]
  passage?: Passage
  onSource: (updated: VideoSource) => void
}

function highlight(text: string, query: string) {
  if (!query) return text
  const pattern = new RegExp('(' + query.replace(/[.*+?^$(){}|[\]\\]/g, '\\$&') + ')', 'ig')
  return text.split(pattern).map((piece, i) => i % 2 ? <mark key={i}>{piece}</mark> : piece)
}

const CueList = memo(function CueList({ rows, query, edit, source, match }: {
  rows: ReturnType<typeof matchingCues>; query: string; edit: (index: number) => void; source: string
  match: ReturnType<typeof cueAtPassage>
}) {
  const platform = platformName(source)
  return <ol>{rows.map(({ seconds, text, index }) => {
    const href = videoUrl(source, seconds)
    return <li key={index} className={match?.index === index ? 'passage-hit' : undefined}>
      {href ? <a className="cue-jump" href={href} target="_blank" rel="noreferrer noopener"
        title={'在 ' + platform + ' 跳转至此处'}><time>{formatTime(seconds)}</time></a>
        : <time className="cue-jump">{formatTime(seconds)}</time>}
      <span>{match?.index === index
        ? <>{text.slice(0, match.start)}<mark>{text.slice(match.start, match.end)}</mark>{text.slice(match.end)}</>
        : highlight(text, query)}</span>
      <button className="text-button cue-edit" aria-label={'校对第 ' + (index + 1) + ' 条字幕'} onClick={() => edit(index)}>校对</button>
    </li>
  })}</ol>
})

function Correction({ index, account, id, source, cue, onSource, close }: Pick<Props, 'account' | 'id' | 'source' | 'onSource'> & {
  index: number; cue: Cue; close: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [draft, setDraft] = useState(cue.text)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useLayoutEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])
  async function save() {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const updated = await notesApi.correct(account, id, source.version, index, draft.trim().replace(/[\r\n]+/g, ' '))
      onSource(updated)
      close()
    } catch (err) {
      setError(err instanceof Error ? err.message : '字幕保存失败，请重试。')
      setBusy(false)
    }
  }
  return <dialog ref={dialog} className="study-dialog" aria-labelledby="correct-title"
    onKeyDown={(e) => e.stopPropagation()} onCancel={(e) => { e.preventDefault(); if (!busy) close() }}>
    <h3 id="correct-title">校对字幕 · {formatTime(cue.seconds)}</h3>
    <textarea aria-label="字幕内容" value={draft} disabled={busy} rows={6} maxLength={240000}
      onChange={(e) => setDraft(e.target.value)} />
    <p>保留原时间点，修改仅应用于这篇笔记的字幕。下次复用原文时会使用校对后的内容。</p>
    {error && <p className="note-error" role="alert">{error}</p>}
    <footer>
      <button className="note-secondary" disabled={busy} onClick={close}>取消</button>
      <button className="note-primary" disabled={busy || !draft.trim() || draft === cue.text} onClick={save}>
        {busy ? '保存中…' : '保存字幕'}
      </button>
    </footer>
  </dialog>
}

export default function TranscriptPanel({ source, cues, account, id, title, onSource, passage }: Props) {
  const panel = useRef<HTMLDivElement>(null)
  const [filter, setFilter] = useState('')
  const [editing, setEditing] = useState<number | null>(null)
  const [notice, setNotice] = useState('')
  const query = filter.trim()
  const rows = useMemo(() => matchingCues(cues, query), [cues, query])
  const match = useMemo(() => passage && !query ? cueAtPassage(cues, passage) : undefined, [cues, passage, query])
  const { material, repairs } = source.provenance ?? {}
  const kind = (source.kind === 'captions' ? material === 'subtitle' ? '补充字幕'
    : material === 'media' || isLocalMedia(source.url) ? '内置字幕' : '公开字幕'
    : source.precise ? '句级转写' : '分段转写') + (repairs?.length ? ' · 补录区间 ' + repairs.length + ' 段' : '')
  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(''), 3000)
    return () => window.clearTimeout(timer)
  }, [notice])
  useLayoutEffect(() => {
    const scroll = panel.current
    if (!scroll) return
    const hit = scroll.querySelector('.passage-hit mark')
    if (!hit) scroll.scrollTop = 0
    else scroll.scrollTop += hit.getBoundingClientRect().top - scroll.getBoundingClientRect().top - scroll.clientHeight / 4
  }, [query, match])
  return <section className="source-text" aria-label="视频原文">
    <header>
      {passage && <h2 title={title}>{title}</h2>}
      <input type="search" aria-label="搜索字幕" placeholder="搜索字幕或时间点" maxLength={100} value={filter}
        onChange={(e) => setFilter(e.target.value)} onKeyDown={(e) => {
          if (e.key === 'Escape') { e.preventDefault(); setFilter('') }
          if (e.key === 'Enter' && !e.nativeEvent.isComposing) panel.current?.querySelector<HTMLAnchorElement>('a[href]')?.click()
        }} />
      <span role="status">{notice || (query ? '匹配 ' + rows.length + ' 条'
        : passage && !match ? '未能定位这个片段，字幕可能已修改。' : kind + ' · ' + cues.length + ' 条')}</span>
    </header>
    <div ref={panel}>
      {rows.length ? <CueList rows={rows} query={query} match={match} source={source.url} edit={setEditing} />
        : <p className="notes-empty">没有匹配字幕，试试其他关键词。</p>}
    </div>
    {editing !== null && <Correction index={editing} account={account} id={id} source={source} cue={cues[editing]}
      onSource={(updated) => { onSource(updated); setNotice('字幕已保存') }} close={() => setEditing(null)} />}
  </section>
}
