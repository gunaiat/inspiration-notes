import { useEffect, useMemo, useRef, useState } from 'react'
import { notesApi, versionsApi, type Note, type Snapshot, type Version, type Versions } from './notesApi'
import { detailNames } from './noteReview'
import { inspectNote } from './noteDiagnostics'
import { videoTypes } from './videoTypes'
import { DiffView, MergeView, ProseView, type ApplyChapter } from './VersionComparison'
import './versions.css'

interface Props {
  account: string
  note: Note
  onClose: () => void
  onMerge: ApplyChapter
  onRestore: (note: Note) => void
}
const modes = { diff: '差异对比', preview: '正文预览', merge: '合并章节' } as const
const message = (err: unknown) => err instanceof Error ? err.message : '读取版本失败，请重试。'
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { dateStyle: 'short', timeStyle: 'medium', hour12: false })

function VersionInfo({ value, meta, busy, onPrimary }: {
  value: Snapshot; meta?: Version; busy: boolean; onPrimary: (item: Version) => void
}) {
  const stats = useMemo(() => inspectNote(value.content), [value.content])
  const type = meta?.note_type ?? videoTypes.find(t => t.id === meta?.template_id)?.name
  const info = meta ? [
    meta.model, type, meta.detail && detailNames[meta.detail as keyof typeof detailNames],
    meta.prompt_version && 'V' + meta.prompt_version, meta.cached ? '复用缓存' :
      meta.total_tokens != null ? (meta.usage_incomplete ? '已统计 ' : '') + meta.total_tokens.toLocaleString() + ' Token' : null,
  ].filter(Boolean).join(' · ') : ''
  return <div className="version-info">
    <div className="version-title">
      <strong title={value.title}>{value.title}</strong>
      {meta?.url && <button disabled={busy} aria-pressed={meta.primary}
        title={meta.primary ? '取消后将恢复默认排序' : '在同视频分组中优先展示这篇笔记'}
        onClick={() => onPrimary(meta)}>{meta.primary ? '取消主版本' : '设为主版本'}</button>}
    </div>
    <p className="version-metrics">{stats.characters.toLocaleString()} 字 · {stats.headings} 个标题 · {stats.tables} 张表格</p>
    <p title={info}>{info || (meta ? '未记录生成信息' : '历史快照 · ' + date(value.updated_at))}</p>
  </div>
}

export default function VersionDialog({ account, note, onClose, onMerge, onRestore }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [data, setData] = useState<Versions>()
  const [choice, setChoice] = useState('')
  const [compared, setCompared] = useState<Snapshot>()
  const [mode, setMode] = useState<keyof typeof modes>('diff')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const history = choice.startsWith('h:')
  const targetId = choice.slice(2)
  const peer = history ? undefined : data?.versions.find(v => v.id === targetId)
  const peers = data?.versions.slice(1) ?? []

  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    versionsApi.list(account, note.id, signal).then(result => {
      if (signal.aborted) return
      const current = result.versions[0]
      if (current?.id !== note.id || current.updated_at !== note.updated_at) {
        throw new Error('当前笔记已在其他页面更新，请关闭并重新打开笔记。')
      }
      setData(result)
      const next = result.versions[1]
      setChoice(next ? 'v:' + next.id : result.history[0] ? 'h:' + result.history[0].id : '')
    }).catch(err => { if (!signal.aborted) setError(message(err)) })
    return () => controller.abort()
  }, [account, note.id, note.updated_at, attempt])

  useEffect(() => {
    if (!targetId) return
    const controller = new AbortController()
    const { signal } = controller
    const get = history ? versionsApi.snapshot(account, note.id, targetId, signal)
      : notesApi.get(account, targetId, signal)
    get.then(item => {
      if (signal.aborted) return
      if (item.id !== targetId || (!history && item.updated_at !== peer?.updated_at)) {
        throw new Error('对照版本已更新，请重新加载。')
      }
      setCompared(item)
    }).catch(err => { if (!signal.aborted) setError(message(err)) })
    return () => controller.abort()
  }, [account, note.id, targetId, history, peer?.updated_at])

  function choose(value: string) {
    setCompared(undefined)
    setNotice('')
    setError('')
    setChoice(value)
  }

  async function mark(item: Version) {
    if (!data || busy) return
    setBusy(true)
    setNotice('')
    setError('')
    try {
      const primary = data.versions.find(v => v.primary)
      await versionsApi.setPrimary(account, item, primary?.id ?? null)
      setData({ ...data, versions: data.versions.map(v => ({ ...v, primary: !item.primary && item.id === v.id })) })
      setNotice(item.primary ? '已恢复默认排序。' : '已设为主版本，返回列表后会优先显示。')
    } catch (err) { setError(message(err)) }
    finally { setBusy(false) }
  }

  async function restore() {
    if (!history || !compared || busy) return
    if (!window.confirm('恢复到 ' + date(compared.updated_at) + ' 的标题和正文？当前内容会自动保留在历史中。')) return
    setBusy(true)
    setError('')
    setNotice('')
    try { onRestore(await versionsApi.restore(account, note, compared.id)) }
    catch (err) { setError(message(err)); setBusy(false) }
  }

  const same = compared && compared.title === note.title && compared.content === note.content
  return <dialog ref={dialog} aria-label="版本管理" className="version-dialog"
    onCancel={event => { event.preventDefault(); if (!busy) onClose() }}
    onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}>
    <header>
      <div>
        <h2>版本管理</h2>
        {data && <small>同视频其他笔记 {peers.length} 篇 · 历史快照 {data.history.length} / 50</small>}
      </div>
      <button className="text-button" aria-label="关闭版本管理" disabled={busy} onClick={onClose}>×</button>
    </header>
    {error && <div className="version-error" role="alert">{error}
      <button type="button" className="text-button" disabled={busy} onClick={() => {
        choose(''); setData(undefined); setAttempt(a => a + 1)
      }}>重新加载</button></div>}
    {notice && <p className="version-notice" role="status">{notice}</p>}
    {!data && !error && <p className="notes-empty" role="status">正在读取版本…</p>}
    {data && <>
      <div className="version-columns version-heads">
        <div>
          <div className="version-label">当前笔记<time>{date(note.updated_at)}</time></div>
          <VersionInfo value={note} meta={data.versions[0]} onPrimary={mark} busy={busy} />
        </div>
        <div>
          <label className="version-label">对照版本
            <select aria-label="选择对照版本" value={choice} disabled={busy || !choice} onChange={e => choose(e.target.value)}>
              {!choice && <option value="">暂无其他版本</option>}
              {!!peers.length && <optgroup label="同一视频 · 其他笔记">{peers.map((item, index) =>
                <option value={'v:' + item.id} key={item.id}>{item.primary ? '主版本' : '版本 ' + (index + 1)} · {date(item.updated_at)} · {item.title}</option>)}</optgroup>}
              {!!data.history.length && <optgroup label="当前笔记 · 编辑历史">{data.history.map((item, index) =>
                <option value={'h:' + item.id} key={item.id}>历史 {data.history.length - index} · {date(item.updated_at)} · {item.title}</option>)}</optgroup>}
            </select>
          </label>
          {compared && <VersionInfo value={compared} meta={peer} onPrimary={mark} busy={busy} />}
          {!compared && choice && !error && <p role="status">正在读取对照版本…</p>}
        </div>
      </div>
      {!choice && <div className="version-empty">
        <h3>这是当前唯一的版本</h3>
        <p>下次修改标题或正文并保存时，当前内容会自动成为历史快照。</p>
        {data.versions[0].url && <p>用同一视频的同一分 P 生成其他笔记，也可以在这里对比和合并章节。</p>}
      </div>}
      {compared && <>
        <div className="version-modes">
          <div role="group" aria-label="对比方式">
            {(Object.keys(modes) as (keyof typeof modes)[]).map(key =>
              <button key={key} disabled={busy} aria-pressed={mode === key} onClick={() => setMode(key)}>{modes[key]}</button>)}
          </div>
          {history && <button className="note-secondary" disabled={busy || !!same} onClick={restore}>恢复此版本</button>}
        </div>
        {mode === 'diff' && <DiffView key={choice} current={note.content} reference={compared.content} />}
        {mode === 'preview' && <ProseView key={choice} current={note.content} reference={compared.content} />}
        {mode === 'merge' && <MergeView key={choice} current={note.content} reference={compared.content} onMerge={onMerge} />}
      </>}
    </>}
  </dialog>
}
