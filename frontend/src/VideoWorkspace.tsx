import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import { BatchPlanner, BatchQueue } from './VideoBatches'
import { pending, type Batch } from './batchApi'
import { aiApi, type AiStatus } from './aiApi'
import { generationLink, isRunning, tasksApi, taskStatusNames, type Task, type GenerateTaskInput } from './tasksApi'
import TaskProgress, { useResumeTask, TaskDetails } from './TaskProgress'
import LocalMedia from './LocalMedia'
import LinkedSubtitles, { type LinkedSubtitle } from './LinkedSubtitles'
import { discardMedia, isDirectMedia, type UploadedMedia } from './localMediaApi'
import { modelApi, bailianAsrModel, type ModelConfig } from './modelApi'
import PreviewCard, { usePreview } from './VideoPreview'
import SourcePanel from './SourcePanel'
import { checkClips, initialChoice, glossaryError, type Segment } from './videoSelection'
import { formatTime } from './videoTimeline'
import { detailNames } from './noteReview'
import GenerationPreferencesDialog from './GenerationPreferencesDialog'
import { defaults, layouts, preferencesApi, tableModes } from './generationPreferences'
import { templatesApi, type SavedTemplate } from './templatesApi'
import { templateOptions } from './noteTemplates'
import { videoIcons, videoTypes } from './videoTypes'
import { extractVideoLink, isLocalMedia, platformName, publicPlatforms, supportedLink } from './videoLink'
import './video.css'
import './videoPreview.css'

interface Props {
  account: string
  isAdmin: boolean
  initialUrl?: string
  initialType?: string
  initialSource?: string
  batchUrls?: string[]
  onCourse: (url?: string) => void
  onOpen: (id: string) => void
  onImport: () => void
  onHistory: () => void
  onTemplates: (url: string, source?: string) => void
}

const message = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试。'
const icons: Record<string, string> = {
  ...videoIcons,
  link: 'M9 15l6-6M10 6l2-2a5.66 5.66 0 0 1 8 8l-3 3a5.66 5.66 0 0 1-8 0M14 18l-2 2a5.66 5.66 0 0 1-8-8l3-3a5.66 5.66 0 0 1 8 0',
  check: 'm5 12 4 4L19 6',
  spark: 'M11 2l2.4 7 6.6 2-6.6 2.2L11 20l-2.3-6.8L2 11l6.7-2L11 2ZM19 15v6m-3-3h6',
  upload: 'M12 16V4m-4 4 4-4 4 4M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4',
  arrow: 'M4 12h16m-6-6 6 6-6 6',
}
function Icon({ name, size = 18 }: { name: string; size?: number }) {
  return <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={icons[name]} /></svg>
}

export default function VideoWorkspace({ account, isAdmin, initialUrl, initialType, initialSource, batchUrls, onCourse, onOpen, onImport, onHistory, onTemplates }: Props) {
  const [address, setAddress] = useState(isLocalMedia(initialUrl) ? '' : initialUrl ?? batchUrls?.[0] ?? '')
  const [mode, setMode] = useState(isLocalMedia(initialUrl) ? 'file' : (batchUrls?.length ?? 0) > 1 ? 'batch' : 'link')
  const local = mode === 'file'
  const multiple = mode === 'batch'
  const [media, setMedia] = useState<UploadedMedia>()
  const [attachFile, setAttachFile] = useState(false)
  const [attachSubtitle, setAttachSubtitle] = useState(false)
  const [subtitle, setSubtitle] = useState<LinkedSubtitle>()
  const [repair, setRepair] = useState<{ ranges: Segment[]; track: string }>()
  const [blocked, setBlocked] = useState(false)
  const materials = useRef<HTMLDivElement>(null)
  const [direct, setDirect] = useState('')
  const pendingUpload = useRef('')
  const { resumeTask, resumeDialog } = useResumeTask(account)
  const [options, setOptions] = useState(initialChoice)
  const [batch, setBatch] = useState<Batch | null>(null)
  const queueActive = pending(batch)
  const [reuse, setReuse] = useState(initialSource)
  const url = local ? (reuse ? initialUrl : media?.url) ?? '' : address
  const source = url === initialUrl ? reuse : undefined
  const [selection, setSelection] = useState(initialType ?? 'course')
  const [templates, setTemplates] = useState<SavedTemplate[]>([])
  const [templateError, setTemplateError] = useState('')
  const [instructions, setInstructions] = useState('')
  const [expanded, setExpanded] = useState(() => videoTypes.slice(4).some(type => type.id === initialType))
  const [prefs, setPrefs] = useState(defaults)
  const { detail: depth, writing } = prefs
  const [version, setVersion] = useState<1 | 2 | 3>(3)
  const [editing, setEditing] = useState(false)
  const [preferenceError, setPreferenceError] = useState('')
  const [preferenceRetry, setPreferenceRetry] = useState(0)
  const [ready, setReady] = useState(false)
  const [notice, setNotice] = useState('')
  const [settings, setSettings] = useState<ModelConfig>()
  const [choice, setChoice] = useState<'system' | 'personal'>()
  const [status, setStatus] = useState<AiStatus | null>(null)
  const [checking, setChecking] = useState(0)
  const [statusError, setStatusError] = useState('')
  const [tasks, setTasks] = useState<Task[]>([])
  const [historyError, setHistoryError] = useState('')
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const submitted = useRef('')
  const input = useRef<HTMLInputElement>(null)
  const active = tasks.find(isRunning)
  const busy = !!active || submitting || queueActive
  const preset = videoTypes.find((type) => type.id === selection)
  const custom = templates.find((item) => item.id === selection)
  const exhausted = status?.call_limit != null && status.calls >= status.call_limit
  const personal = choice ? choice === 'personal' : !!status?.personal
  const model = personal ? settings?.model : settings?.system_model
  const configured = personal ? settings?.api_key_set : settings?.system_configured
  const personalAsr = personal && settings?.asr
  const speechModel = personalAsr ? personalAsr.model : bailianAsrModel
  const asrHost = personalAsr ? (personalAsr.base_url ? new URL(personalAsr.base_url).host : '个人百炼') : '系统百炼'
  const link = extractVideoLink(url)
  const capture = !multiple && !source ? options : initialChoice
  const linked = !local && !multiple && !source && (attachFile || attachSubtitle)
  const useSubtitle = linked && attachSubtitle && capture.mode !== 'asr'
  const privatePlan = linked || !!repair
  const chosenNote = capture.mode.startsWith('note:') ? capture.mode.slice(5) : undefined
  const publicTrack = capture.mode.startsWith('public:') ? capture.mode.slice(7) : undefined
  const clips = checkClips(capture.clips)
  const termError = glossaryError(capture.glossary)
  function changeLink(value: string) {
    if (extractVideoLink(value) !== link) {
      clearMaterials()
      setOptions(initialChoice)
    }
    setAddress(value)
    setError('')
  }
  function resetSource() {
    setOptions(previous => ({ ...initialChoice, clips: previous.clips, glossary: previous.glossary }))
    setRepair(undefined)
    setBlocked(false)
    setError('')
  }
  function changeMedia(next?: UploadedMedia) {
    if (pendingUpload.current && pendingUpload.current !== next?.url) void discardMedia(account, pendingUpload.current)
    pendingUpload.current = next?.url ?? ''
    setMedia(next)
    setDirect('')
    resetSource()
    if (local) setOptions(initialChoice)
  }
  function clearMaterials() {
    changeMedia()
    setSubtitle(undefined)
    setAttachFile(false)
    setAttachSubtitle(false)
  }
  function toggleFile() {
    changeMedia()
    setAttachFile(!attachFile)
  }
  function toggleSubtitle() {
    resetSource()
    setSubtitle(undefined)
    setAttachSubtitle(!attachSubtitle)
  }
  function switchMode(next: string) {
    if (mode === next) return
    clearMaterials()
    setOptions(initialChoice)
    setMode(next)
    setReuse(undefined)
    setError('')
  }

  useEffect(() => {
    function release() {
      if (pendingUpload.current) void discardMedia(account, pendingUpload.current)
      pendingUpload.current = ''
    }
    function pageHide(event: PageTransitionEvent) {
      if (!event.persisted) release()
    }
    window.addEventListener('pagehide', pageHide)
    return () => { window.removeEventListener('pagehide', pageHide); release() }
  }, [account])
  const payload: GenerateTaskInput = {
    url: link, template_id: selection, note_type: preset?.name ?? custom?.name ?? '',
    template: preset?.prompt ?? custom?.content ?? '', instructions, source_note_id: source,
    detail: depth, prompt_version: version, model_mode: personal ? 'personal' : 'system',
    writing: version === 3 ? writing : undefined,
    ...(!multiple && !source && {
      ranges: clips.ranges, source_mode: chosenNote ? 'auto' : publicTrack ?? capture.mode, glossary: capture.glossary.trim(),
      fresh_audio: capture.fresh, expected_source_version: capture.version,
    }),
  }
  const validInput = local ? isLocalMedia(link) : supportedLink(link)
  const offerDirect = !local && !source && !validInput && isDirectMedia(link)
  const preview = usePreview(account, multiple || queueActive || !ready || !validInput ? undefined : status?.model_version,
    chosenNote || privatePlan ? { ...payload, instructions: 'private' } : payload, checking)
  const cacheable = !privatePlan && !local && !source && !chosenNote && !payload.glossary && !capture.fresh && !!preset && !instructions.trim() && !personal
  const hit = cacheable && preview.data?.cache === 'full'
  const knownDuration = media?.duration ?? preview.card?.duration ?? 0
  const duration = knownDuration || subtitle?.duration || 0
  const missingMaterial = linked && ((attachFile && !media) || (attachSubtitle && !subtitle))
  const overlong = duration > 7200 && !capture.clips.length
  const invalid = checkClips(capture.clips, duration).error || termError
  const canPay = !!configured && !exhausted
  const freeOnly = hit || (!canPay && cacheable && !!preview.error)
  const canGenerate = ready && !!status && !statusError && !preview.pending && !offerDirect && !overlong && !invalid
    && !missingMaterial && (!blocked || !!source || freeOnly) && (canPay || freeOnly)
  const compact = videoTypes.slice(0, 4)
  if (preset && !compact.includes(preset)) compact[3] = preset
  const hiddenTypes = videoTypes.filter(type => !compact.includes(type))

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setReady(false)
    setPreferenceError('')
    preferencesApi.get(account, signal).then(saved => {
      if (!signal.aborted) { setPrefs(saved); setReady(true) }
    }).catch(err => {
      if (!signal.aborted) { setPreferenceError(message(err)); setReady(true) }
    })
    return () => controller.abort()
  }, [account, preferenceRetry])

  useEffect(() => {
    const controller = new AbortController()
    templatesApi.list(account, controller.signal)
      .then((items) => { if (!controller.signal.aborted) setTemplates(items) })
      .catch((err: unknown) => { if (!controller.signal.aborted) setTemplateError(message(err)) })
    return () => controller.abort()
  }, [account])

  useEffect(() => {
    const controller = new AbortController()
    function check() {
      Promise.all([aiApi.status(account, controller.signal), modelApi.get(account, controller.signal)]).then(([next, saved]) => {
        if (controller.signal.aborted) return
        if (next.model_version !== saved.version) throw new Error('模型设置已更新，请重新检查。')
        setSettings(saved)
        setStatusError('')
        setStatus(next)
      }).catch((err: unknown) => {
        if (controller.signal.aborted) return
        setStatus(null)
        setSettings(undefined)
        setStatusError(message(err))
      })
    }
    function onFocus() {
      check()
      setRefresh((n) => n + 1)
    }
    check()
    window.addEventListener('focus', onFocus)
    return () => { controller.abort(); window.removeEventListener('focus', onFocus) }
  }, [account, checking])

  useEffect(() => {
    const controller = new AbortController()
    let timer: number
    async function update() {
      try {
        const items = await tasksApi.list(account, controller.signal)
        if (controller.signal.aborted) return
        setHistoryError('')
        setTasks(items)
        const latest = items.find((item) => item.id === submitted.current)
        if (latest && !isRunning(latest)) {
          submitted.current = ''
          setChecking((n) => n + 1)
          if (latest.status === 'completed' && latest.note_id) {
            onOpen(latest.note_id)
            return
          }
          if (latest.status === 'failed') setError(latest.message ?? '生成失败，请重试。')
        }
        if (items.some(isRunning)) timer = window.setTimeout(update, 1800)
      } catch (err) {
        if (!controller.signal.aborted) setHistoryError(message(err))
      }
    }
    void update()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [account, refresh, onOpen])

  function submit(event: FormEvent) {
    event.preventDefault()
    void generate(false)
  }

  async function generate(force: boolean) {
    if (busy || !canGenerate || !status || (force && !canPay)) return
    if (!validInput) {
      setError(local ? '请先导入音视频文件。' : '请粘贴支持的视频链接、分享文本或 BV 号。')
      input.current?.focus()
      return
    }
    if (!preset && !custom) return setError('请选择一个可用的笔记类型。')
    if (force && !window.confirm('跳过缓存正文，使用「' + model + '」另写一篇笔记？消耗 1 次生成额度，保留已有笔记。')) return
    if (repair) {
      const times = repair.ranges.map(([a, b]) => formatTime(a) + ' – ' + formatTime(b)).join('、')
      const audio = media ? '已导入文件' : '原视频'
      if (!window.confirm('仅将' + audio + '的以下区间发送至' + asrHost + '（' + speechModel + '）补录？\n' + times
        + '\n\n空档可能是静音。语音服务可能计费，生成笔记共计 1 次应用额度。')) return
    } else if ((capture.fresh || linked && capture.mode === 'asr') &&
      !window.confirm('跳过字幕，向' + asrHost + '发送' + (media ? '已导入文件' : '原视频')
        + (clips.ranges.length ? '所选区间的音频' : '的完整音频') + '重新转写？语音服务可能计费。')) return
    setSubmitting(true)
    setError('')
    // Transfer cleanup responsibility to the task before a possible navigation.
    if (media) pendingUpload.current = ''
    if (!local) setAddress(link)
    try {
      const card = preview.card
      const supplement = linked && (media || useSubtitle) ? {
        media_url: media?.url, subtitle: useSubtitle ? subtitle?.text : undefined, public_captions: !!publicTrack,
        title: (card?.title || media?.title || subtitle?.title || '').slice(0, 300),
        duration: knownDuration, author: card?.author ?? '', cover: card?.cover ?? '',
      } : undefined
      const created = await tasksApi.generate(account, {
        ...payload, url: (chosenNote || privatePlan) && card ? card.url : generationLink(link, preview.data),
        supplement, repair_ranges: repair?.ranges, source_mode: publicTrack ?? repair?.track ?? payload.source_mode,
        fresh_audio: linked && capture.mode === 'asr' || payload.fresh_audio,
        source_note_id: chosenNote ?? source,
        cache_mode: force ? 'refresh' : freeOnly ? 'only' : 'auto',
      }, status.model_version)
      submitted.current = created.id
      if (media || linked || repair) {
        if (chosenNote && media) void discardMedia(account, media.url)
        clearMaterials()
        setOptions(initialChoice)
      }
      setTasks((items) => [created, ...items.filter((t) => t.id !== created.id)])
    } catch (err) {
      if (media) pendingUpload.current = media.url
      setError(message(err))
      setChecking((n) => n + 1)
    } finally {
      setSubmitting(false)
      setRefresh((n) => n + 1)
    }
  }

  async function resume(task: Task) {
    if (busy) return
    setSubmitting(true)
    setError('')
    try {
      const updated = await resumeTask(task)
      if (!updated) return
      submitted.current = updated.id
      setTasks((items) => [updated, ...items.filter((t) => t.id !== updated.id)])
    } catch (err) { setError(message(err)) }
    finally { setSubmitting(false); setRefresh((n) => n + 1) }
  }

  async function stop() {
    if (!active || submitting) return
    setSubmitting(true)
    try {
      await tasksApi.cancel(account, active.id)
      setChecking((n) => n + 1)
    } catch (err) {
      setError(message(err))
    } finally {
      setSubmitting(false)
      setRefresh((n) => n + 1)
    }
  }

  const onQueueRefresh = useCallback(() => {
    setChecking(n => n + 1)
    setRefresh(n => n + 1)
  }, [])

  function openRecent(item: Task) {
    if (item.note_id) return onOpen(item.note_id)
    if (isRunning(item) || busy) return onHistory()
    if (item.resumable) return void resume(item)
    setReuse(undefined)
    setSelection(item.template_id ?? 'course')
    if (isLocalMedia(item.url)) {
      switchMode('file')
      changeMedia()
      setError('请重新导入文件后生成笔记。')
      return
    }
    switchMode('link')
    changeLink(item.url)
    requestAnimationFrame(() => input.current?.focus())
  }
  const fields = <>
    <div className="video-type-header"><span id="video-type-label" className="video-label">笔记类型</span>
      <button className="text-button" type="button" onClick={() => onTemplates(local && !source ? '' : url, source)}>管理模板 <Icon name="arrow" size={14} /></button>
    </div>
    <div className="video-types" role="radiogroup" aria-labelledby="video-type-label">
      {(expanded ? videoTypes : compact).map((type) => <label key={type.id} className="video-type" data-type={type.id}>
        <input type="radio" name="type" value={type.id} checked={selection === type.id}
          onChange={() => { setSelection(type.id); setError('') }} />
        <div><span><Icon name={type.id} size={20} /></span>{selection === type.id && <i><Icon name="check" size={13} /></i>}</div>
        <strong>{type.name}</strong><small>{type.description}</small>
      </label>)}
    </div>
    <div className="preset-more">
      <button type="button" className="text-button" aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}>{expanded ? '收起更多类型' : '＋ ' + hiddenTypes.map(type => type.name).join('、')}</button>
    </div>
    {templates.length > 0 && <label className="video-custom">我的模板
      <select value={custom?.id ?? ''} onChange={(event) => { setSelection(event.target.value || 'course'); setError('') }}>
        <option value="">使用上方预设</option>
        {templateOptions(templates).map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
      </select>
    </label>}
    {templateError && <p className="auth-error">自定义模板加载失败，仍可使用预设。{templateError}</p>}
    {!preset && !custom && <p className="auth-notice">请确认所选自定义模板仍然可用，或选择上方预设。</p>}
    <div className="video-settings">
      <div>
        <span className="video-label" id="detail-label">详细程度</span>
        <div className="note-depth" role="group" aria-labelledby="detail-label">
          {(Object.keys(detailNames) as (keyof typeof detailNames)[]).map(key => <button key={key} type="button"
            aria-pressed={depth === key} disabled={!ready} onClick={() => {
              setPrefs({ ...prefs, detail: key }); setNotice('')
            }}>{detailNames[key]}</button>)}
        </div>
      </div>
      <div>
        <label htmlFor="video-model" className="video-label">本次生成模型</label>
        <select id="video-model" value={personal ? 'personal' : 'system'} disabled={!settings}
          onChange={event => { setChoice(event.target.value as 'system' | 'personal'); setError('') }}>
          <option value="system">系统 · {settings?.system_model || '未配置'}</option>
          <option value="personal" disabled={!settings?.api_key_set}>个人 · {settings?.api_key_set ? settings.model : '请先配置'}</option>
        </select>
      </div>
      <div>
        <label htmlFor="prompt-version" className="video-label">提示词版本</label>
        <select id="prompt-version" value={version} onChange={event => {
          setVersion(Number(event.target.value) as 1 | 2 | 3); setNotice('')
        }}>
          <option value="3">V3 · 个性化排版</option>
          <option value="2">V2 · 结构优化</option><option value="1">V1 · 经典</option>
        </select>
      </div>
    </div>
    <button type="button" className="writer-entry" aria-label="生成偏好" aria-haspopup="dialog"
      disabled={!ready} onClick={() => setEditing(true)}>
      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
        <path d="M3 7h4m6 0h8M3 17h9m6 0h3"/><circle cx="10" cy="7" r="3"/><circle cx="15" cy="17" r="3"/>
      </svg>
      <strong>生成偏好</strong>
      <span role="status">{!ready ? '读取中…' : version !== 3 ? '当前为固定排版，应用偏好将切换至 V3'
        : (notice && notice + ' · ') + layouts[writing.layout] + ' · ' + tableModes[writing.tables]
          + (writing.timestamps ? ' · 匹配章节时间戳' : ' · 隐藏时间戳')}</span>
      <Icon name="arrow" size={15} />
    </button>
    {preferenceError && <p className="writer-load" role="alert">{preferenceError}暂用当前显示的设置。
      <button type="button" className="text-button" onClick={() => setPreferenceRetry(n => n + 1)}>重新读取</button>
    </p>}
    <div className="video-options">
      <details>
        <summary>补充要求{instructions && ' · 已填写'}</summary>
        <textarea rows={3} maxLength={2000} value={instructions} aria-label="补充要求"
          placeholder="例如，重点解释公式推导，保留视频中的案例。" onChange={(event) => setInstructions(event.target.value)} />
      </details>
    </div>
  </>

  return <div className="video-workspace">
    {resumeDialog}
    {editing && <GenerationPreferencesDialog account={account} initial={prefs} canSave={!preferenceError}
      onClose={() => setEditing(false)} onApply={(value, saved) => {
        setPrefs(value); setVersion(3); setEditing(false); setError('')
        setNotice(saved ? '已保存为默认' : '已应用')
      }} />}
    <div className="heading-row">
      <div><p className="eyebrow">VIDEO NOTES <span>✳</span></p><h1>视频转笔记</h1></div>
      <button className="text-button video-alt" onClick={onImport}><Icon name="upload" size={16} />导入字幕或文稿</button>
    </div>
    {batchUrls && <div className="reuse-transcript">
      <span>已从课程带入 {batchUrls.length} 个待补链接。完整笔记自动匹配课时，片段笔记可在课程中手动添加。</span>
      <button type="button" className="text-button" disabled={submitting} onClick={() => onCourse()}>返回课程</button>
    </div>}
    {!source && !queueActive && <div className="batch-tabs" role="group" aria-label="生成方式">
      <button aria-pressed={mode === 'link'} disabled={busy} onClick={() => switchMode('link')}>视频链接</button>
      <button aria-pressed={local} disabled={busy} onClick={() => switchMode('file')}>本地音视频</button>
      <button aria-pressed={multiple} disabled={busy} onClick={() => switchMode('batch')}>批量生成</button>
    </div>}
    <BatchQueue account={account} batch={batch} changed={setBatch} onOpen={onOpen} visible={multiple} onRefresh={onQueueRefresh} />
    {!queueActive && (multiple ? <>
      {statusError && <p className="auth-error">{statusError}<button onClick={onQueueRefresh}>重新检查</button></p>}
      <BatchPlanner account={account} initial={batchUrls?.join('\n') ?? url} options={payload} status={ready ? status : null} configured={configured}
        model={model} onBusy={setSubmitting} onStarted={created => { setBatch(created); onQueueRefresh() }}>
        {fields}
      </BatchPlanner>
    </> : <form className="video-form" onSubmit={submit}>
      <fieldset disabled={busy}>
        {local ? !source && !active && <LocalMedia account={account} disabled={busy} initialDirect={direct} media={media} onChange={changeMedia} /> : <>
          <label htmlFor="video-link" className="video-label">视频链接</label>
          <div className="video-link-box">
            <Icon name="link" size={21} />
            <input id="video-link" ref={input} value={url} type="text" inputMode="url" required readOnly={!!source}
              placeholder="粘贴视频链接、分享文本或 BV 号" autoComplete="off"
              onChange={(event) => changeLink(event.target.value)}
              onPaste={(event) => {
                if (source) return
                const text = event.clipboardData.getData('text')
                if (!text) return
                event.preventDefault()
                changeLink(extractVideoLink(text))
              }} />
            {url && <button type="button" aria-label="清除链接" onClick={() => { setReuse(undefined); changeLink(''); input.current?.focus() }}>×</button>}
          </div>
          {offerDirect ? <div className="reuse-transcript">
            <span>检测到音视频直链。请在导入页确认后下载，单个文件最大 256 MiB。</span>
            <button className="text-button" type="button" onClick={() => {
              changeLink(''); switchMode('file'); setDirect(link)
            }}>前往导入 <Icon name="arrow" size={14} /></button>
          </div> : !source && <div className="video-platforms" aria-label="支持的平台">
            {publicPlatforms.map(name => <span key={name} data-selected={validInput && name === platformName(link)}>{name}</span>)}
            <span>需要可公开读取的字幕或音轨，平台限制访问时可改用本地文件。</span>
          </div>}
        </>}
        {preview.pending && !preview.card && <p role="status" className="preview-status"><span className="video-spinner" />{local ? '正在查找此文件的历史笔记…' : '正在解析视频并查找已有笔记…'}</p>}
        {preview.error && <div className="preview-status" role="status"><span>预览暂不可用。{preview.error}</span>
          <button type="button" className="text-button" onClick={preview.retry}>重试</button></div>}
        {preview.card && <PreviewCard key={preview.card.url} data={preview.card} onOpen={onOpen} onRetry={preview.retry}
          onSelect={changeLink} />}
        {!source && validInput && !local && !active && <div className="link-materials" ref={materials}>
          <div className="material-actions">
            <span>为此链接补充素材</span>
            <button type="button" aria-pressed={attachFile} onClick={toggleFile}>
              <Icon name={attachFile ? 'check' : 'upload'} size={15} />{attachFile ? '取消音视频' : '上传音视频'}</button>
            <button type="button" aria-pressed={attachSubtitle} onClick={toggleSubtitle}>
              <Icon name={attachSubtitle ? 'check' : 'upload'} size={15} />{attachSubtitle ? '取消字幕' : '上传字幕'}</button>
          </div>
          {linked && <div className="material-content">
            <p>保留视频链接和笔记设置。请使用你有权处理、时间与原视频一致的文件。补充素材仅用于当前账号，不共享缓存。</p>
            {attachFile && <LocalMedia key={link} account={account} disabled={busy} media={media} onChange={changeMedia} />}
            {media && !!preview.card?.duration && Math.abs(media.duration - preview.card.duration) > 5 &&
              <p className="material-warning">文件与原视频相差 {formatTime(Math.abs(media.duration - preview.card.duration))}，将按文件时长处理，请核对分 P 和字幕时间。</p>}
            {attachSubtitle && <LinkedSubtitles key={account + link} account={account} disabled={busy}
              ranges={clips.ranges} duration={knownDuration}
              onChange={file => { resetSource(); setSubtitle(file) }} />}
            {attachSubtitle && attachFile && <p>优先采用上传字幕，需要补录时只使用已导入文件的音轨。</p>}
          </div>}
        </div>}
        {!source && validInput && !active && (!attachFile || !!media || attachSubtitle)
          && (linked || media || preview.card || preview.error || options !== initialChoice) && <SourcePanel
          key={'source:' + link + ':' + (media?.url ?? '') + ':' + attachSubtitle} account={account} url={preview.card?.url ?? link} duration={duration} choice={capture}
          cached={cacheable && !!preview.data && preview.data.cache !== 'none'} update={next => { setOptions(next); setError('') }}
          cacheKind={preview.data?.cache} modelName={model} onBlocked={setBlocked}
          speechReady={!!personalAsr || !!settings?.system_configured}
          repair={repair?.ranges} onRepair={(ranges, track) => setRepair(ranges.length ? { ranges, track } : undefined)}
          subtitle={attachSubtitle ? { sample: subtitle?.sample ?? '', quality: subtitle?.quality ?? null,
            audio: attachFile ? !!media?.has_audio : true } : undefined}
          media={media} createCourse={local ? undefined : () => onCourse(preview.card?.url ?? link)}
          importMedia={local || linked ? undefined : () => {
            toggleFile()
            materials.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
          }} />}
        {overlong && <p className="auth-error">时长超过 2 小时，请指定时间区间，每次最多整理 2 小时。</p>}
        {termError && <p className="auth-error">术语词典需要修改。{termError}</p>}
        {source && <div className="reuse-transcript">
          <span><strong>复用已保存的原文</strong>　跳过解析和转写，生成另一篇笔记。原笔记会保留。</span>
          <button type="button" className="text-button" onClick={() => { setReuse(undefined); setError('') }}>{local ? '重新导入文件' : '改为重新解析'}</button>
        </div>}
        {fields}
        {!!repair && <p className="asr-method">仅补录所选 {repair.ranges.length} 段，使用{asrHost}（{speechModel}），可能产生转写费用。</p>}
        {!repair && !useSubtitle && (!media || media.has_audio) && !blocked && !source && !chosenNote && ['asr', 'auto'].includes(capture.mode) && !hit && preview.data?.cache !== 'source' && settings && <p className="asr-method">
          {capture.mode === 'auto' && (media ? media.has_subtitles && '优先使用内置字幕。' : '优先使用公开字幕。')}{!personalAsr && !settings.system_configured
            ? '使用语音转写前请在模型设置中配置服务。'
            : <>{capture.mode === 'auto' && (!media || media.has_subtitles) && '无字幕时'}由{asrHost}（{speechModel}）转写{capture.clips.length ? '所选区间的音频' : '音频'}。</>}
        </p>}
      </fieldset>

      {active ? <TaskProgress task={active} account={account} onRefresh={onQueueRefresh} disabled={submitting}
        onStop={stop} onHistory={onHistory} /> : <>
        {(statusError || status && (!configured || exhausted)) && <div className="video-config">
          <span>{statusError || (!configured ? '尚未配置生成模型。' : cacheable ? '已达到调用上限，仍可尝试读取已有的系统缓存。' : '已达到账号的 AI 调用上限。')}
            {!statusError && (!exhausted ? <a href="/?page=models" target="_blank" rel="noopener">打开模型设置</a>
              : isAdmin ? <a href="/admin" target="_blank" rel="noopener">打开管理后台</a> : '请联系管理员。')}</span>
          <button type="button" className="text-button" onClick={() => setChecking((n) => n + 1)}>重新检查</button>
        </div>}
        <div className="video-submit">
          <div>
            {missingMaterial ? <p role="status">请选择并检查补充素材，或在上方取消补充。</p>
              : blocked && !freeOnly ? <p role="status">请先确认上方的原文来源。</p>
              : preview.pending ? <p role="status">{local ? '正在检查文件…' : '正在检查当前方案的缓存…'}</p>
              : hit ? <p className="cached-copy">已找到系统缓存 · {preview.data?.cache_model}。免费获取独立副本。</p>
              : <p>{!url && '单次最多整理 2 小时。'}{(chosenNote || source || preview.data?.cache === 'source') && '已有原文，无需转写。'}
                {freeOnly ? '仅尝试读取缓存，不扣额度。' : '新生成计 1 次额度，长内容可能多次调用模型。'}</p>}
            <p>{!cacheable ? '本次单独生成，不共享缓存。' : preview.data?.cache === 'none' ? '当前方案暂无缓存。'
              : !preview.data && !preview.pending && '同一视频和预设命中缓存时免费。'}
              <a href="/?page=models" target="_blank" rel="noopener">模型设置 ↗</a></p>
          </div>
          {hit && <button type="button" className="note-secondary force-generate" disabled={submitting || !canPay}
            onClick={() => void generate(true)}>重新生成 · 1 次</button>}
          <button className="note-primary" type="submit" disabled={submitting || !canGenerate || !url.trim() || (!preset && !custom)}>
            <Icon name="spark" size={19} />{submitting ? '正在提交…' : hit ? '免费使用缓存' : freeOnly ? '查找缓存' : repair ? '补录并生成笔记' : '生成笔记'}
          </button>
        </div>
      </>}
      {error && <p className="note-message note-error" role="alert">{error}</p>}
    </form>)}
    <section aria-labelledby="recent-videos">
      <div className="section-heading"><h2 id="recent-videos">最近任务</h2>
        <button className="text-button" onClick={onHistory}>全部任务 <Icon name="arrow" size={15} /></button>
      </div>
      {historyError ? <p className="note-message note-error">{historyError}
        <button onClick={() => setRefresh((n) => n + 1)}>刷新任务</button></p> :
        tasks.length === 0 ? <p className="video-empty">还没有生成记录。粘贴视频链接或导入文件，开始第一篇笔记。</p> :
          <div className="video-recent">{tasks.slice(0, 4).map(item => {
            const title = item.title || (isLocalMedia(item.url) ? '音视频文件' : item.url)
            return <div key={item.id} className="recent-task">
              <button className="recent-task-open" type="button" onClick={() => openRecent(item)}>
                <Icon name={item.template_id && videoIcons[item.template_id] ? item.template_id : 'link'} />
                <span className="recent-heading">
                  <span className="recent-title" title={title}>{title}</span>
                  {item.model && <span className="note-model" title={'生成模型 · ' + item.model}>{item.model}</span>}
                </span>
                <small>{platformName(item.url)} · {item.note_type}</small>
                <small data-state={item.status}>{item.message === '已复用系统缓存，笔记已保存' ? '已用缓存' : taskStatusNames[item.status]}
                  {item.resumable && !busy && ' · 继续生成'}</small>
                <Icon name="arrow" size={16} />
              </button>
              <TaskDetails task={item} account={account} onRefresh={onQueueRefresh} disabled={submitting} />
            </div>
          })}</div>}
    </section>
  </div>
}
