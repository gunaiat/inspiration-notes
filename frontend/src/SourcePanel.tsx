import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { tasksApi, type Dictionary, type Inspection, type Quality } from './tasksApi'
import { checkClips, glossaryError, parseTime, type RangeDraft, type Segment, type SourceChoice } from './videoSelection'
import { blockedVerdict, sourceVerdict } from './sourceInspection'
import { QualityReport, SourceSummary } from './SourceAssessment'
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
  subtitle?: {sample: string; quality: Quality | null; audio: boolean}
  modelName?: string
  cacheKind?: 'none' | 'full' | 'source'
  onRepair?: (ranges: Segment[], track: string) => void
  repair?: Segment[]
  onBlocked?: (blocked: boolean) => void
  speechReady?: boolean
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

function useInspection(account: string, url: string, ranges: string, retry: number) {
  const [last, setLast] = useState<{ key: string; data: Inspection }>()
  const lastRetry = useRef(retry)
  const key = ranges && JSON.stringify([account, url, ranges, retry])
  useEffect(() => {
    const refresh = lastRetry.current !== retry
    lastRetry.current = retry
    if (!key) return
    const controller = new AbortController()
    const { signal } = controller
    const delay = window.setTimeout(async () => {
      try {
        const data = await tasksApi.inspect(account, url, JSON.parse(ranges), signal, { refresh })
        if (!signal.aborted) setLast({ key, data })
      } catch (err) {
        if (!signal.aborted) setLast({ key, data: {
          tracks: [], saved: [], status: 'unknown', audio: 'unknown', quality: {},
          error: err instanceof Error ? err.message : '暂时无法检测来源。',
        } })
      }
    }, refresh ? 0 : 450)
    return () => { controller.abort(); window.clearTimeout(delay) }
  }, [account, url, key, ranges, retry])
  return last?.key === key ? last.data : undefined
}

export default function SourcePanel({ account, url, duration, choice, cached, update, createCourse, importMedia, media,
  subtitle, modelName, cacheKind, onRepair, repair = [], onBlocked, speechReady = true }: Props) {
  const { mode, glossary, clips } = choice
  const usingPublic = mode.startsWith('public:')
  const captions = subtitle ? '上传字幕' : media && !usingPublic ? '内置字幕' : '公开字幕'
  const [showTerms, setShowTerms] = useState(!!glossary)
  const [peek, setPeek] = useState(false)
  const [retry, setRetry] = useState(0)
  const [showLink, setShowLink] = useState(false)
  const { ranges, error } = checkClips(clips, duration)
  const scope = error || subtitle ? '' : JSON.stringify(ranges)
  // A linked file works on its own. Only query the platform if the user wants its captions.
  const offerLink = media?.has_audio && media.url !== url && !subtitle
  const checkLink = !media || offerLink && (usingPublic || showLink)
  const file = useInspection(account, media?.url ?? '', media ? scope : '', retry)
  const online = useInspection(account, url, checkLink ? scope : '', retry)
  const loaded = media ? file : online
  // A linked file supplies content only. Its saved transcripts belong to a different source.
  let result = usingPublic && !online ? undefined : loaded
  if (subtitle?.sample) {
    result = {
      tracks: [], saved: [], quality: {}, status: 'captions', error: '',
      audio: !subtitle.audio ? 'unavailable' : media?.has_audio ? 'available' : 'unknown',
    }
  } else if (result && media && url !== media.url) {
    result = { ...result, saved: [] }
    if (online?.tracks.length && media.has_audio) {
      const tracks = online.tracks.map(track => ({ ...track, id: 'public:' + track.id }))
      const quality = Object.fromEntries(Object.entries(online.quality).map(([id, report]) => ['public:' + id, report]))
      result = { ...result, tracks: [...result.tracks, ...tracks], quality: { ...result.quality, ...quality } }
    }
  }
  const hasAudio = subtitle ? subtitle.audio : !media || media.has_audio
  const selected = mode === 'auto' ? loaded?.tracks[0] : result?.tracks.find(t => t.id === mode)
  const saved = result?.saved.find(t => 'note:' + t.note_id === mode)
  const missing = !saved && !selected && !['auto', 'asr'].includes(mode)
  const sample = subtitle && mode === 'auto' ? subtitle.sample : saved?.sample || selected?.sample
  const quality = mode === 'asr' || error ? null : subtitle ? subtitle.quality : selected && result?.quality[selected.id]
  const cache = cached && !repair.length ? cacheKind ?? 'full' : 'none'
  const verdict = result && sourceVerdict(result, mode, cache, !!repair.length)
  const missingSpeech = !speechReady && (verdict === 'audio' || verdict === 'repair' || (mode === 'asr' && !cached))
  const blocked = missingSpeech || (verdict ? blockedVerdict(verdict) : !cached)
  const report = useEffectEvent((value: boolean) => onBlocked?.(value))
  useEffect(() => { report(blocked) }, [blocked])
  useEffect(() => () => report(false), [])

  function selectMode(next: string, fresh = false) {
    const entry = result?.saved.find(s => 'note:' + s.note_id === next)
    onRepair?.([], 'auto')
    update({ ...choice, mode: next, version: entry?.version, fresh })
  }

  return <section className="source-panel" aria-label="原文与范围">
    <div className="source-line">
      <label htmlFor="source-mode"><strong>原文来源</strong></label>
      <select id="source-mode" value={mode} onChange={event => selectMode(event.target.value)}>
        <option value="auto">{subtitle ? '使用上传字幕' : (media && !media.has_subtitles) || result?.status === 'audio'
          ? '智能选择 · 语音转写' : '智能选择 · 优先' + captions}</option>
        {result?.tracks.map(track => <option key={track.id} value={track.id}>
          {track.id.startsWith('public:') && '链接字幕 · '}{track.language}{!media && (track.automatic ? ' · AI 字幕' : ' · 人工字幕')}
        </option>)}
        {hasAudio && <option value="asr">使用语音转写 · 跳过字幕</option>}
        {result?.saved.map(s => <option key={s.note_id} value={'note:' + s.note_id}>复用我的原文 · {s.title}</option>)}
        {missing && <option value={mode}>已选原文 · {!result ? '检测中' : '暂无样例'}</option>}
      </select>
      <button type="button" className="text-button" disabled={!sample || !!error} aria-expanded={peek}
        onClick={() => setPeek(!peek)}>{peek ? '收起预览' : '预览原文'}</button>
      <button type="button" className="text-button" aria-expanded={showTerms}
        onClick={() => setShowTerms(!showTerms)}>术语词典{glossary.trim() ? ' · 已启用' : ''}</button>
      {createCourse && <button type="button" className="text-button source-course" onClick={createCourse}>建为课程 ↗</button>}
    </div>
    {offerLink && !error && <p className="source-summary" role="status">
      {!checkLink ? <>想用本地音轨补录原视频的公开字幕？
        <button className="text-button" type="button" onClick={() => setShowLink(true)}>检测链接字幕</button></>
        : !online ? '正在检测链接字幕…'
        : !online.tracks.length ? online.error || '未找到可用的链接字幕。'
        : usingPublic ? '保留链接的公开字幕，补录仅使用已导入文件的音轨。' : '如需保留公开字幕并用文件补录，请在「原文来源」中选择链接字幕。'}
    </p>}
    {error || !result || !verdict ? <div className="source-summary" role="status">
      {error ? '请先检查时间范围。' : subtitle ? '请在上方选择字幕并完成检查。' : '正在检测字幕和音轨…'}
    </div> : <SourceSummary result={media && file && !usingPublic && !subtitle ? file : result}
      verdict={verdict} modelName={modelName} captionName={captions}
      selectedLanguage={subtitle ? '已导入' : selected?.language} importMedia={importMedia} clipped={!!clips.length}
      retry={subtitle ? undefined : () => { onRepair?.([], 'auto'); setRetry(n => n + 1) }} />}
    {missingSpeech && <p className="auth-error">当前没有配置语音识别，请改用可用字幕，或在
      <a href="/?page=models" target="_blank" rel="noopener">模型设置</a>中配置转写服务。</p>}
    {quality && result && <QualityReport quality={quality} audio={result.audio} repair={repair} cached={cached}
      onChange={onRepair && (ranges => onRepair(ranges, selected?.id ?? 'auto'))}
      clipped={!!clips.length} transcribe={() => selectMode('asr', true)} />}
    {!media && !subtitle && mode === 'asr' && <label className="force-audio">
      <input type="checkbox" checked={!!choice.fresh} onChange={event => update({ ...choice, fresh: event.target.checked })} />
      强制重新转写，不使用缓存
    </label>}
    {peek && !error && sample && <div className="source-sample">
      <strong>{saved ? '已保存原文节选' : captions + '节选'}{cached && !saved && ' · 缓存原文可能与当前字幕有差异'}</strong>
      <p>{sample}</p>
    </div>}
    {showTerms && <TermEditor account={account} value={glossary} change={glossary => update({ ...choice, glossary })} />}
    <Windows clips={clips} duration={duration} change={clips => {
      onRepair?.([], 'auto')
      if (!usingPublic) setShowLink(false)
      update({ ...choice, clips })
    }} local={!!media} />
  </section>
}
