import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { notesApi, type VideoSource } from './notesApi'
import { formatTime, matchingCues, type Cue } from './videoTimeline'

interface Props {
  account: string
  id: string
  source: VideoSource
  cues: Cue[]
  current: number
  seek: (seconds: number) => void
  onSource: (updated: VideoSource) => void
}

function highlight(text: string, query: string) {
  if (!query) return text
  const pattern = new RegExp('(' + query.replace(/[.*+?^$(){}|[\]\\]/g, '\\$&') + ')', 'ig')
  return text.split(pattern).map((piece, i) => i % 2 ? <mark key={i}>{piece}</mark> : piece)
}

const CueList = memo(function CueList({ rows, query, edit, seek }: {
  rows: ReturnType<typeof matchingCues>; query: string; edit: (index: number) => void; seek: Props['seek']
}) {
  return <ol>{rows.map(({ seconds, text, index }) => <li key={index}>
    <button className="cue-jump" data-cue={index} onClick={() => seek(seconds)}>
      <time>{formatTime(seconds)}</time><span>{highlight(text, query)}</span>
    </button>
    <button className="text-button cue-edit" aria-label={'校对第 ' + (index + 1) + ' 条字幕'} onClick={() => edit(index)}>校对</button>
  </li>)}</ol>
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

export default function TranscriptPanel({ source, cues, current, seek, account, id, onSource }: Props) {
  const panel = useRef<HTMLDivElement>(null)
  const [follow, setFollow] = useState(true)
  const [filter, setFilter] = useState('')
  const [editing, setEditing] = useState<number | null>(null)
  const [notice, setNotice] = useState('')
  const query = filter.trim()
  const rows = useMemo(() => matchingCues(cues, query), [cues, query])
  const kind = source.kind === 'captions' ? '公开字幕' : source.precise ? '句级转写' : '分段转写'
  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(''), 3000)
    return () => window.clearTimeout(timer)
  }, [notice])
  useLayoutEffect(() => {
    if (query && panel.current) panel.current.scrollTop = 0
  }, [query])
  useLayoutEffect(() => {
    const container = panel.current!
    const item = container.querySelector<HTMLElement>('[data-cue="' + current + '"]')
    if (!item) return
    item.setAttribute('aria-current', 'time')
    if (follow && !query && editing === null) {
      const top = item.getBoundingClientRect().top - container.getBoundingClientRect().top
      if (top < 0 || top + item.offsetHeight > container.clientHeight) {
        container.scrollTop += top - container.clientHeight / 3
      }
    }
    return () => item.removeAttribute('aria-current')
  }, [current, follow, rows, query, editing])
  return <section className="source-text" aria-label="视频原文">
    <header>
      <input type="search" aria-label="搜索字幕" placeholder="搜索字幕或时间点" maxLength={100} value={filter}
        onChange={(e) => setFilter(e.target.value)} onKeyDown={(e) => {
          if (e.key === 'Escape') { e.preventDefault(); setFilter('') }
          if (e.key === 'Enter' && !e.nativeEvent.isComposing && rows.length) seek(rows[0].seconds)
        }} />
      <span role="status">{notice || (query ? '匹配 ' + rows.length + ' 条' : kind + ' · ' + cues.length + ' 条')}</span>
      <label><input type="checkbox" checked={follow && !query} onChange={(e) => {
        setFollow(e.target.checked)
        if (e.target.checked) setFilter('')
      }} />跟随播放</label>
    </header>
    <div ref={panel} onWheel={() => setFollow(false)} onTouchMove={() => setFollow(false)}>
      {rows.length ? <CueList rows={rows} query={query} seek={seek} edit={setEditing} />
        : <p className="notes-empty">没有匹配字幕，试试其他关键词。</p>}
    </div>
    {editing !== null && <Correction index={editing} account={account} id={id} source={source} cue={cues[editing]}
      onSource={(updated) => { onSource(updated); setNotice('字幕已保存') }} close={() => setEditing(null)} />}
  </section>
}
