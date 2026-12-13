import { useEffect, useRef, useState, type FormEvent } from 'react'
import { aiApi, type AiStatus } from './aiApi'
import { confirmResume, isRunning, taskMetrics, tasksApi, taskStatusNames, type Task } from './tasksApi'
import { templatesApi, type SavedTemplate } from './templatesApi'
import { templateOptions } from './noteTemplates'
import { videoIcons, videoTypes } from './videoTypes'
import { extractVideoLink, supportedLink } from './videoLink'
import './video.css'

interface Props {
  account: string
  isAdmin: boolean
  initialUrl?: string
  initialType?: string
  initialSource?: string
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

export default function VideoWorkspace({ account, isAdmin, initialUrl, initialType, initialSource, onOpen, onImport, onHistory, onTemplates }: Props) {
  const [url, setUrl] = useState(initialUrl ?? '')
  const [reuse, setReuse] = useState(initialSource)
  const source = url === initialUrl ? reuse : undefined
  const [selection, setSelection] = useState(initialType ?? 'course')
  const [templates, setTemplates] = useState<SavedTemplate[]>([])
  const [templateError, setTemplateError] = useState('')
  const [instructions, setInstructions] = useState('')
  const [allowAsr, setAllowAsr] = useState(true)
  const [precise, setPrecise] = useState(false)
  const [illustrate, setIllustrate] = useState(false)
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
  const busy = !!active || submitting
  const preset = videoTypes.find((type) => type.id === selection)
  const custom = templates.find((item) => item.id === selection)
  const exhausted = status?.call_limit != null && status.calls >= status.call_limit
  const useAsr = !source && allowAsr && !!status?.asr_configured
  const canGenerate = status?.configured && !statusError && !exhausted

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
      aiApi.status(account, controller.signal).then((next) => {
        if (controller.signal.aborted) return
        setStatusError('')
        setStatus(next)
      }).catch((err: unknown) => { if (!controller.signal.aborted) setStatusError(message(err)) })
    }
    check()
    window.addEventListener('focus', check)
    return () => { controller.abort(); window.removeEventListener('focus', check) }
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

  async function generate(event: FormEvent) {
    event.preventDefault()
    if (busy || !canGenerate) return
    const link = extractVideoLink(url)
    if (!supportedLink(link)) {
      setError('请粘贴 B 站视频链接、b23.tv 短链接或 BV 号。')
      input.current?.focus()
      return
    }
    if (!preset && !custom) return setError('请选择一个可用的笔记类型。')
    setSubmitting(true)
    setError('')
    setUrl(link)
    try {
      const created = await tasksApi.generate(account, {
        url: link, note_type: preset?.name ?? custom!.name, template_id: selection,
        template: preset?.prompt ?? custom!.content, instructions, allow_asr: useAsr,
        source_note_id: source, precise_asr: useAsr && precise, auto_frames: illustrate,
      }, status.model_version)
      submitted.current = created.id
      setTasks((items) => [created, ...items.filter((t) => t.id !== created.id)])
    } catch (err) {
      setError(message(err))
      setChecking((n) => n + 1)
    } finally {
      setSubmitting(false)
      setRefresh((n) => n + 1)
    }
  }

  async function resume(task: Task) {
    if (busy || !confirmResume()) return
    setSubmitting(true)
    setError('')
    try {
      const updated = await tasksApi.resume(account, task.id)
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

  return <div className="video-workspace">
    <div className="heading-row">
      <div><p className="eyebrow">VIDEO NOTES <span>✳</span></p><h1>视频转笔记</h1></div>
      <button className="text-button video-alt" onClick={onImport}><Icon name="upload" size={16} />导入字幕或文稿</button>
    </div>
    <form className="video-form" onSubmit={generate}>
      <fieldset disabled={busy}>
        <label htmlFor="video-link" className="video-label">视频链接</label>
        <div className="video-link-box">
          <Icon name="link" size={21} />
          <input id="video-link" ref={input} value={url} type="text" inputMode="url" required readOnly={!!source}
            placeholder="粘贴 B 站视频链接、分享文本或 BV 号"
            onChange={(event) => { setUrl(event.target.value); setError('') }}
            onPaste={(event) => {
              if (source) return
              const text = event.clipboardData.getData('text')
              if (!text) return
              event.preventDefault()
              setUrl(extractVideoLink(text))
              setError('')
            }} />
          {url && <button type="button" aria-label="清除链接" onClick={() => { setReuse(undefined); setUrl(''); setError(''); input.current?.focus() }}>×</button>}
        </div>
        {source && <div className="reuse-transcript">
          <span><strong>复用已保存的原文</strong>　跳过解析和转写，生成另一篇笔记。原笔记会保留。</span>
          <button type="button" className="text-button" onClick={() => { setReuse(undefined); setError('') }}>改为重新解析</button>
        </div>}
        <div className="video-type-header"><span id="video-type-label" className="video-label">笔记类型</span>
          <button className="text-button" type="button" onClick={() => onTemplates(url, source)}>管理模板 <Icon name="arrow" size={14} /></button>
        </div>
        <div className="video-types" role="radiogroup" aria-labelledby="video-type-label">
          {videoTypes.map((type) => <label key={type.id} className="video-type" data-type={type.id}>
            <input type="radio" name="type" value={type.id} checked={selection === type.id}
              onChange={() => { setSelection(type.id); setError('') }} />
            <div><span><Icon name={type.id} size={20} /></span>{selection === type.id && <i><Icon name="check" size={13} /></i>}</div>
            <strong>{type.name}</strong><small>{type.description}</small>
          </label>)}
        </div>
        {templates.length > 0 && <label className="video-custom">我的模板
          <select value={custom?.id ?? ''} onChange={(event) => { setSelection(event.target.value || 'course'); setError('') }}>
            <option value="">使用上方预设</option>
            {templateOptions(templates).map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
          </select>
        </label>}
        {templateError && <p className="auth-error">自定义模板加载失败，仍可使用预设。{templateError}</p>}
        {!preset && !custom && <p className="auth-notice">请确认所选自定义模板仍然可用，或选择上方预设。</p>}
        <div className="video-options">
          <details>
            <summary>补充要求{instructions && ' · 已填写'}</summary>
            <textarea rows={3} maxLength={2000} value={instructions} aria-label="补充要求"
              placeholder="例如，重点解释公式推导，保留视频中的案例。" onChange={(event) => setInstructions(event.target.value)} />
          </details>
          {!source && <label><input type="checkbox" checked={useAsr} disabled={!status?.asr_configured} onChange={(event) => setAllowAsr(event.target.checked)} />
            {status && !status.asr_configured ? '仅支持公开字幕，自动转写需管理员配置百炼' : '无公开字幕时自动转写音频'}</label>}
          {useAsr && <label><input type="checkbox" checked={precise} onChange={(e) => setPrecise(e.target.checked)} />
            句级时间戳</label>}
          <label><input type="checkbox" checked={illustrate} onChange={(e) => setIllustrate(e.target.checked)} />
            生成图文笔记</label>
        </div>
        {useAsr && <p className="asr-method">{precise
          ? '使用百炼 qwen-audio-3.1-asr-flash 返回的句子起点，需开通模型权限，费用可能不同。'
          : '普通转写约 3 分钟一个时间点。需要逐句跳转时，可勾选「句级时间戳」。'}</p>}
        {illustrate && <p className="asr-method">临时下载视频（限 512 MiB），在本机筛选最多 12 张截图。无法提取时仍保留正文。</p>}
      </fieldset>

      {active ? <div className="video-progress" role="status">
        <span className="video-spinner" aria-hidden="true" /><div>
          <strong>{active.title ?? active.note_type}</strong>
          <p>{active.message ?? taskStatusNames[active.status]}，可在「我的笔记」中查看进度。</p>
          <p>{taskMetrics(active)}</p>
        </div>
        <button type="button" disabled={submitting} className="note-secondary" onClick={stop}>停止</button>
      </div> : <>
        {(statusError || status && (!status.configured || exhausted)) && <div className="video-config">
          <span>{statusError || (!status?.configured ? '尚未配置生成模型。' : '已达到账号的 AI 调用上限。')}
            {!exhausted ? <a href="/?page=models" target="_blank" rel="noopener">打开模型设置</a>
              : isAdmin ? <a href="/admin" target="_blank" rel="noopener">打开管理后台</a> : '请联系管理员。'}</span>
          <button type="button" className="text-button" onClick={() => setChecking((n) => n + 1)}>重新检查</button>
        </div>}
        <div className="video-submit">
          <div>
            <p>{!source && '支持 B 站公开视频和分 P，最长 2 小时。'}原文随笔记保存。长视频分段整理，计 1 次额度，模型服务可能多次计费。</p>
            {status?.configured && <p>将文字和生成要求发送至{status.personal ? status.provider_host : '百炼'}（{status.model}）。{useAsr && '无字幕时由百炼转写音频。'}
              <a href="/?page=models" target="_blank" rel="noopener">切换模型</a></p>}
          </div>
          <button className="note-primary" type="submit" disabled={submitting || !canGenerate || !url.trim() || (!preset && !custom)}>
            <Icon name="spark" size={19} />{submitting ? '正在提交…' : '生成笔记'}
          </button>
        </div>
      </>}
      {error && <p className="note-message note-error" role="alert">{error}</p>}
    </form>
    <section aria-labelledby="recent-videos">
      <div className="section-heading"><h2 id="recent-videos">最近任务</h2>
        <button className="text-button" onClick={onHistory}>全部任务 <Icon name="arrow" size={15} /></button>
      </div>
      {historyError ? <p className="note-message note-error">{historyError}
        <button onClick={() => setRefresh((n) => n + 1)}>刷新任务</button></p> :
        tasks.length === 0 ? <p className="video-empty">还没有生成记录。粘贴视频链接，开始第一篇笔记。</p> :
          <div className="video-recent">{tasks.slice(0, 4).map((item) =>
            <button key={item.id} type="button" onClick={() => {
              if (item.note_id) onOpen(item.note_id)
              else if (isRunning(item) || busy) onHistory()
              else if (item.resumable) void resume(item)
              else {
                setReuse(undefined)
                setUrl(item.url)
                setSelection(item.template_id ?? 'course')
                setError('')
                input.current?.focus()
              }
            }}>
              <Icon name={item.template_id && videoIcons[item.template_id] ? item.template_id : 'link'} />
              <span>{item.title || item.url}</span><small>{item.note_type}</small>
              <small data-state={item.status}>{item.resumable && !busy ? '继续生成' : item.status === 'completed' && !item.note_id ? '笔记已删除' : taskStatusNames[item.status]}</small><Icon name="arrow" size={16} />
            </button>)}</div>}
    </section>
  </div>
}
