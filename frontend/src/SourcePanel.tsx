import { useEffect, useState } from 'react'
import { tasksApi, type Dictionary, type TranscriptChoices } from './tasksApi'
import { checkClips, glossaryError, parseTime, type RangeDraft, type SourceChoice } from './videoSelection'
import { formatTime } from './videoTimeline'
import type { UploadedMedia } from './localMediaApi'
import './sourcePanel.css'

interface Props {
  account: string
  url: string
  duration: number
  cached: boolean
  choice: SourceChoice
  update: (next: SourceChoice) => void
  media?: UploadedMedia
  createCourse?: () => void
  importMedia?: () => void
}

function TermEditor({ account, value, change }: { account: string; value: string; change: (next: string) => void }) {
  const [saved, setSaved] = useState<Dictionary>()
  const [message, setMessage] = useState('')
  const [saving, setSaving] = useState(false)
  const [retry, setRetry] = useState(0)
  const error = glossaryError(value)
  useEffect(() => {
    const controller = new AbortController()
    setSaved(undefined)
    tasksApi.glossary(account, controller.signal).then(setSaved).catch(err => {
      if (!controller.signal.aborted) setMessage(err.message)
    })
    return () => controller.abort()
  }, [account, retry])

  async function save() {
    if (!saved) return
    setSaving(true)
    try {
      const result = await tasksApi.saveGlossary(account, { revision: saved.revision, glossary: value.trim() })
      setSaved(result)
      setMessage(result.glossary ? '已保存到当前账号，下次可直接载入。' : '已清空账号词典。')
    } catch (err) { setMessage(err instanceof Error ? err.message : '保存失败。') }
    finally { setSaving(false) }
  }

  return <div className="term-editor">
    <label>每行一个替换规则，最多 50 条
      <textarea rows={3} maxLength={3000} value={value} disabled={saving} placeholder={'瑞艾克特=React\n给特哈布=GitHub'}
        onChange={event => { change(event.target.value); setMessage('') }} />
    </label>
    <div className="source-line">
      <button type="button" className="text-button" disabled={!saved?.glossary || saving}
        onClick={() => { change(saved!.glossary); setMessage('已载入词典。') }}>载入账号词典</button>
      <button type="button" className="text-button" disabled={!saved || saving || !!error || value.trim() === saved.glossary}
        onClick={save}>{saving ? '正在保存…' : value.trim() ? '保存到账号' : '清空账号词典'}</button>
      {value && <button type="button" className="text-button" disabled={saving} onClick={() => { change(''); setMessage('') }}>本次不用</button>}
      {message && <button type="button" className="text-button" onClick={() => { setRetry(n => n + 1); setMessage('') }}>重新读取</button>}
    </div>
    {(error || message) && <div role="status" className={error ? 'source-error' : ''}>{error || message}</div>}
    <small>仅替换本次原文中的匹配文字，再发送给写作模型。不会修改旧笔记，启用词典时不共享缓存。</small>
  </div>
}

function Windows({ clips, duration, change, local }: { clips: RangeDraft[]; duration: number; change: (next: RangeDraft[]) => void; local: boolean }) {
  const { ranges, total, error } = checkClips(clips, duration)
  const max = Math.min(duration || 359999, 359999)
  function update(index: number, which: number, text: string) {
    const copy: RangeDraft = [...clips[index]]
    copy[which] = text
    change(clips.map((row, i) => i === index ? copy : row))
  }
  function add() {
    const start = ranges.at(-1)?.[1] ?? 0
    change([...clips, [formatTime(start), formatTime(Math.min(start + Math.min(600, 7200 - total), max))]])
  }

  return <div className="source-windows">
    <div className="source-line">
      <strong>生成范围</strong>
      <div className="source-toggle" role="group" aria-label="生成范围">
        <button type="button" aria-pressed={!clips.length} onClick={() => change([])}>{local ? '完整文件' : '完整视频'}</button>
        <button type="button" aria-pressed={!!clips.length} onClick={() => { if (!clips.length) change([['00:00:00', formatTime(Math.min(max, 7200))]]) }}>指定区间</button>
      </div>
      {!!clips.length && !error && <span>已选 {formatTime(total)} · 合并为一篇</span>}
    </div>
    {!!clips.length && <>
      {duration > 0 && <div className="source-timeline" aria-hidden="true">{ranges.map(([start, end]) =>
        <i key={start} style={{ left: (100 * start / duration) + '%', width: (100 * (end - start) / duration) + '%' }} />)}</div>}
      {clips.map(([from, to], i) => <div className="clip-inputs" key={i}>
        <span>{i + 1}</span>
        {[from, to].map((text, j) => <label key={j}>{j ? '结束' : '开始'}
          <input aria-label={'区间 ' + (i + 1) + (j ? ' 结束时间' : ' 开始时间')} value={text}
            maxLength={8} placeholder="00:00:00" onChange={e => update(i, j, e.target.value)}
            onFocus={e => e.target.select()} onBlur={() => { if (Number.isFinite(parseTime(text))) update(i, j, formatTime(parseTime(text))) }} />
        </label>)}
        <button type="button" className="text-button" aria-label={'删除区间 ' + (i + 1)} onClick={() => change(clips.filter((_, n) => i !== n))}>移除</button>
      </div>)}
      <div className="source-line">
        <button type="button" className="text-button" disabled={!!error || clips.length >= 10 || total >= 7200 || (ranges.at(-1)?.[1] ?? 0) >= max} onClick={add}>＋ 添加区间</button>
        <small>按顺序选择，最多 10 段，合计不超过 2 小时。原文保留原始时间。</small>
      </div>
      {error && <div role="alert" className="source-error">{error}</div>}
    </>}
  </div>
}

export default function SourcePanel({ account, url, duration, choice, cached, update, createCourse, importMedia, media }: Props) {
  const { mode, glossary, clips } = choice
  const captions = media ? '内置字幕' : '公开字幕'
  const hasAudio = !media || media.has_audio
  const [showTerms, setShowTerms] = useState(!!glossary)
  const [peek, setPeek] = useState(false)
  const [retry, setRetry] = useState(0)
  const [result, setResult] = useState<TranscriptChoices>()
  const [loading, setLoading] = useState(true)
  const { ranges, error } = checkClips(clips, duration)
  const key = error ? '' : JSON.stringify(ranges)

  useEffect(() => {
    if (!key) return
    const controller = new AbortController()
    const { signal } = controller
    setLoading(true)
    const delay = window.setTimeout(async () => {
      try {
        const next = await tasksApi.tracks(account, url, JSON.parse(key), signal)
        if (!signal.aborted) setResult(next)
      } catch (err) {
        if (!signal.aborted) setResult({ tracks: [], saved: [], error: err instanceof Error ? err.message : '字幕检测失败。' })
      } finally { if (!signal.aborted) setLoading(false) }
    }, 450)
    return () => { controller.abort(); window.clearTimeout(delay) }
  }, [account, url, key, retry])

  const selected = result?.tracks.find(t => t.id === mode)
  const saved = result?.saved.find(t => 'note:' + t.note_id === mode)
  const missing = !saved && !selected && !['auto', 'asr'].includes(mode)
  const sample = saved?.sample || selected?.sample || (mode === 'auto' && result?.tracks[0]?.sample)
  return <section className="source-panel" aria-label="原文与范围">
    <div className="source-line">
      <label htmlFor="source-mode"><strong>原文来源</strong></label>
      <select id="source-mode" value={mode} onChange={event => {
        const next = event.target.value
        const entry = result?.saved.find(item => 'note:' + item.note_id === next)
        update({ ...choice, mode: next, version: entry?.version, fresh: false })
      }}>
        <option value="auto">{media && !media.has_subtitles ? '智能选择 · 语音转写' : '智能选择 · 优先' + captions}</option>
        {result?.tracks.map(track => <option key={track.id} value={track.id}>{track.language}{!media && (track.automatic ? ' · AI 字幕' : ' · 人工字幕')}</option>)}
        {hasAudio && <option value="asr">使用语音转写 · 跳过字幕</option>}
        {result?.saved.map(s => <option key={s.note_id} value={'note:' + s.note_id}>复用我的原文 · {s.title}</option>)}
        {missing && <option value={mode}>已选原文 · {loading ? '检测中' : '暂无样例'}</option>}
      </select>
      <button type="button" className="text-button" disabled={!sample || loading || !!error} aria-expanded={peek}
        onClick={() => setPeek(!peek)}>{peek ? '收起预览' : '预览原文'}</button>
      <button type="button" className="text-button" aria-expanded={showTerms}
        onClick={() => setShowTerms(!showTerms)}>术语词典{glossary.trim() ? ' · 已启用' : ''}</button>
      {createCourse && <button type="button" className="text-button source-course" onClick={createCourse}>建为课程 ↗</button>}
    </div>
    <div className="source-summary" role="status">
      {error ? '请先检查时间范围。' : loading ? '正在检测' + captions + '…' :
        result?.error || (result?.tracks.length ? '检测到 ' + result.tracks.length + ' 条可用' + captions + '。' : '未检测到可用的' + captions + '。')}
      {(result?.error || missing || mode.startsWith('note:')) && <button type="button" className="text-button"
        onClick={() => { update({ ...choice, mode: 'auto', version: undefined, fresh: false }); setRetry(n => n + 1) }}>重新检测</button>}
      {saved ? '使用这篇笔记保存的原文，不重新转写。' : cached ? '优先复用系统缓存。' :
        result?.error && importMedia ? <button className="text-button" type="button" onClick={importMedia}>改用本地音视频 →</button> :
        !hasAudio ? '此文件没有音轨，仅能使用内置字幕或已保存的原文。' : mode === 'asr' ? '将音频发送给语音模型，可能产生转写费用。' :
        mode === 'auto' ? '没有字幕时将自动转写，可能产生费用。' : '所选字幕不可用时会停止，不自动转写。'}
    </div>
    {!media && mode === 'asr' && <label className="force-audio">
      <input type="checkbox" checked={!!choice.fresh} onChange={event => update({ ...choice, fresh: event.target.checked })} />
      强制重新转写，不使用缓存
    </label>}
    {!loading && missing && <p className="source-error">当前选择没有可预览的内容，请检查时间范围或切换原文。</p>}
    {peek && !loading && !error && sample && <div className="source-sample">
      <strong>{saved ? '已保存原文节选' : captions + '节选'}{cached && !saved && ' · 缓存原文可能与当前字幕有差异'}</strong>
      <p>{sample}</p>
    </div>}
    {showTerms && <TermEditor account={account} value={glossary} change={glossary => update({ ...choice, glossary })} />}
    <Windows clips={clips} duration={duration} change={clips => update({ ...choice, clips })} local={!!media} />
  </section>
}
