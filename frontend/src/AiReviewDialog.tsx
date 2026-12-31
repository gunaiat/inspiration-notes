import { useEffect, useRef, useState } from 'react'
import { aiApi, type AiStatus } from './aiApi'
import { applyCorrections, readReport, reviewKinds, type Correction, type ReviewReport } from './aiReview'
import { requestAnalysis } from './noteAnalysisApi'
import type { Note, VideoSource } from './notesApi'
import { changedText } from './versionDiff'
import './aiReview.css'

export interface SavedReview extends ReviewReport {
  model: string
  updatedAt: string
  sourceVersion: number
}

interface Props {
  account: string
  note: Note
  source: VideoSource
  report?: SavedReview
  onReport: (report: SavedReview) => void
  onApply: (content: string, range: { start: number; end: number }) => void
  onClose: () => void
}

function Revision({ value, other }: { value: string; other: string }) {
  if (!value) return <p>删除这段重复内容</p>
  const [before, change, after] = changedText(value, other)
  return <p>{before}{change && <mark>{change}</mark>}{after}</p>
}

function Finding({ item, checked, onToggle }: { item: Correction; checked: boolean; onToggle: () => void }) {
  return <article className="review-item" data-checked={checked}>
    <label>
      <input type="checkbox" checked={checked} onChange={onToggle} />
      <span className={'review-kind ' + item.kind}>{reviewKinds[item.kind]}</span>
      <strong>{item.reason}</strong>
    </label>
    <div className="review-diff">
      <div><b>修改前</b><Revision value={item.original} other={item.replacement} /></div>
      <div><b>建议修改</b><Revision value={item.replacement} other={item.original} /></div>
    </div>
    <blockquote><b>原文依据</b>{item.evidence}</blockquote>
  </article>
}

export default function AiReviewDialog({ account, note, source, report, onReport, onClose, onApply }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const job = useRef<AbortController | null>(null)
  const [status, setStatus] = useState<AiStatus>()
  const [refresh, setRefresh] = useState(0)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [setup, setSetup] = useState(!report)
  const [selected, setSelected] = useState(() => report?.suggestions ?? [])
  const exhausted = status?.call_limit != null && status.calls >= status.call_limit
  const items = report?.suggestions ?? []
  const all = selected.length === items.length

  useEffect(() => {
    const modal = dialog.current!
    modal.showModal()
    return () => { modal.close(); job.current?.abort() }
  }, [])

  useEffect(() => {
    if (!setup) return
    const controller = new AbortController()
    setStatus(undefined)
    aiApi.status(account, controller.signal)
      .then(value => { if (!controller.signal.aborted) setStatus(value) })
      .catch(err => { if (!controller.signal.aborted) setError(err.message) })
    return () => controller.abort()
  }, [account, refresh, setup])

  async function run() {
    if (job.current || !status?.configured || exhausted) return
    const controller = new AbortController()
    job.current = controller
    setPending(true)
    setError('')
    try {
      const data = await requestAnalysis('review', account, note, { expected_source_version: source.version },
        status.model_version, controller.signal)
      if (controller.signal.aborted) return
      const result = readReport(data, note.content, source.transcript)
      onReport({ ...result, model: status.model, updatedAt: note.updated_at, sourceVersion: source.version })
      setSelected(result.suggestions)
      setSetup(false)
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '核对失败，请稍后重试。')
    } finally {
      if (job.current === controller) {
        job.current = null
        if (!controller.signal.aborted) { setPending(false); setRefresh(n => n + 1) }
      }
    }
  }

  function stop() {
    job.current?.abort()
    job.current = null
    setPending(false)
    setError('已停止核对，发出的请求仍可能计费。')
    setRefresh(n => n + 1)
  }

  function apply() {
    try {
      const { content, selection } = applyCorrections(note.content, selected)
      onApply(content, selection)
    } catch (err) { setError(err instanceof Error ? err.message : '未应用修改，请重试。') }
  }

  return <dialog className={'ai-review' + (setup ? ' is-setup' : '')} ref={dialog} aria-label="AI 查漏补缺"
    onCancel={event => { event.preventDefault(); if (!pending) onClose() }}
    onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}>
    <header>
      <div className="review-symbol" aria-hidden="true">
        <svg width="24" height="24" fill="none" stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.7" viewBox="0 0 24 24">
          <path d="M15 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h8M8 8h4M8 12h2m8-11 1.4 4.6L24 7l-4.6 1.4L18 13l-1.4-4.6L12 7l4.6-1.4zM13 17l2.5 2.5L22 13"/>
        </svg>
      </div>
      <div><h2>AI 查漏补缺</h2><p title={note.title}>{note.title}</p></div>
      <button type="button" className="text-button" aria-label="关闭查漏补缺" disabled={pending} onClick={onClose}>×</button>
    </header>
    {setup ? <div className="review-content">
      <p>对照已保存的原文字幕核对正文。每条建议都附带原文片段，采纳前可以查看修改差异。</p>
      <ul>{Object.entries(reviewKinds).map(([kind, label]) => <li key={kind}>{label}</li>)}</ul>
      <section className="review-model">
        {pending ? <p role="status">正在对照原文整理建议，完成前不会修改正文…</p>
          : !status ? !error && <p role="status">正在读取模型信息…</p>
          : !status.configured ? <a href="/?page=models" target="_blank" rel="noopener">请先配置文字模型 ↗</a>
          : <><strong>{status.model}</strong> · {status.personal ? '个人模型' : '系统模型'}
            <p>将正文和原文发送给该模型，合计最多 32,000 字，超出时分散节选。无需重新转写。服务商可能另行收费。</p>
            {exhausted && <p role="alert">当前账号的 AI 额度已用完。</p>}</>}
        {!pending && <button type="button" className="text-button" onClick={() => { setError(''); setRefresh(n => n + 1) }}>刷新模型信息</button>}
      </section>
    </div> : report && <>
      <div className="review-summary">
        <strong role="status">{items.length ? items.length + ' 条建议' : '核对完成'}</strong>
        <span>{report.model} · {report.partial ? '已节选，未覆盖全文' : '全文核对'}</span>
        <button type="button" className="text-button" onClick={() => { setSetup(true); setError('') }}>重新核对</button>
      </div>
      <div className="review-content">
        {report.discarded > 0 && <p className="review-filtered">另有 {report.discarded} 条建议因格式、位置或引用无法核实而被过滤。</p>}
        {!items.length && <p>本次核对未发现有充分原文依据的修改建议。重要结论仍建议自行核实。</p>}
        {items.map(item => <Finding key={item.start} item={item} checked={selected.includes(item)}
          onToggle={() => {
            setError('')
            setSelected(prev => prev.includes(item) ? prev.filter(entry => entry !== item) : [...prev, item])
          }} />)}
      </div>
    </>}
    {error && <p className="review-alert" role="alert">{error}</p>}
    <footer>
      {pending ? <button className="note-secondary" onClick={stop}>停止核对</button> : setup ? <>
        <button className="note-secondary" onClick={() => {
          if (!report) return onClose()
          setError('')
          setSetup(false)
        }}>{report ? '返回建议' : '取消'}</button>
        <button className="note-primary" disabled={!status?.configured || exhausted} onClick={run}>开始核对 · 1 次额度</button>
      </> : items.length ? <>
        <label><input type="checkbox" checked={all} onChange={() => { setError(''); setSelected(all ? [] : items) }} />全选</label>
        <span>仅写入草稿，可撤销。保存后可通过版本管理恢复。</span>
        <button className="note-primary" disabled={!selected.length} onClick={apply}>{all ? '一键修复全部' : '采纳所选'} · {selected.length}</button>
      </> : <button className="note-primary" onClick={onClose}>完成</button>}
    </footer>
  </dialog>
}
