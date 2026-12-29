import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { batchApi, batchLinks, allowed, estimate, mergeParts, pending, running,
  type Batch, type BatchPart, type QueueAction } from './batchApi'
import type { AiStatus } from './aiApi'
import { taskStatusNames, type GenerateTaskInput } from './tasksApi'
import { organizationApi, folderOptions, type Folder } from './organizationApi'
import { formatTime } from './videoTimeline'
import { platformName, publicPlatforms } from './videoLink'
import './batch.css'

const message = (err: unknown) => err instanceof Error ? err.message : '暂时无法处理，请稍后重试。'

interface PlannerProps {
  account: string
  initial: string
  options: GenerateTaskInput
  status: AiStatus | null
  model?: string
  configured?: boolean
  onStarted: (batch: Batch) => void
  onBusy: (busy: boolean) => void
  children: ReactNode
}

export function BatchPlanner({ account, initial, options, status, model, configured, onStarted, onBusy, children }: PlannerProps) {
  const [text, setText] = useState(initial)
  const [parts, setParts] = useState<BatchPart[]>([])
  const [checked, setChecked] = useState(new Set<string>())
  const [skip, setSkip] = useState(true)
  const [folders, setFolders] = useState<Folder[]>([])
  const [folder, setFolder] = useState('')
  const [folderError, setFolderError] = useState('')
  const [errors, setErrors] = useState<string[]>([])
  const [problem, setProblem] = useState('')
  const [creating, setCreating] = useState(false)
  const [plan, setPlan] = useState('')
  const [retry, setRetry] = useState(0)
  const [waiting, setWaiting] = useState(false)
  const [done, setDone] = useState(0)
  const links = useMemo(() => batchLinks(text), [text])
  const version = status?.model_version
  const { note_type, template_id, template, instructions, model_mode, detail, prompt_version, writing } = options
  const custom = !!instructions.trim()
  const key = JSON.stringify([text, template_id, template, custom, model_mode, detail, prompt_version, writing, version, retry])
  const previous = useRef('')
  const ready = key === plan && !waiting
  const selected = parts.filter(p => checked.has(p.url) && allowed(p, skip))
  const { free, paid } = estimate(selected)
  const tooMany = selected.length > 100
  const insufficient = status && status.call_limit != null && paid > Math.max(0, status.call_limit - status.calls)
  const canStart = ready && status && template && note_type && selected.length && !creating && !tooMany
    && !insufficient && (!paid || configured) && (!folder || folders.some(f => f.id === folder))

  useEffect(() => {
    const controller = new AbortController()
    organizationApi.folders(account, controller.signal).then(values => {
      if (!controller.signal.aborted) { setFolders(values); setFolderError('') }
    }).catch(err => { if (!controller.signal.aborted) setFolderError(message(err)) })
    return () => controller.abort()
  }, [account, retry])

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setProblem('')
    if (version === undefined || !template || !note_type || !links.urls.length || links.invalid.length || links.urls.length > 30) {
      setWaiting(false)
      setParts([])
      setErrors([])
      setPlan('')
      return
    }
    setWaiting(true)
    setDone(0)
    setErrors([])
    const timer = window.setTimeout(async () => {
      const groups: BatchPart[][] = []
      const errors: string[] = []
      let index = 0
      async function parse() {
        while (index < links.urls.length && !signal.aborted) {
          const i = index++
          const url = links.urls[i]
          try {
            groups[i] = await batchApi.preview(account, {
              url, note_type, template_id, template, instructions: custom ? 'custom' : '', model_mode, detail, prompt_version, writing,
            }, version!, signal)
          } catch (err) {
            if (signal.aborted) return
            errors.push('链接 ' + (i + 1) + ' · ' + message(err))
          }
          if (!signal.aborted) setDone(n => n + 1)
        }
      }
      await Promise.all([parse(), parse()])
      if (signal.aborted) return
      const merged = mergeParts(groups)
      const keep = previous.current === text
      previous.current = text
      setChecked(old => new Set(merged.filter(p => keep ? old.has(p.url) : p.selected && allowed(p, true)).map(p => p.url)))
      setParts(merged)
      setErrors(errors)
      setPlan(key)
      setWaiting(false)
    }, 550)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [account, custom, detail, key, links, model_mode, note_type, prompt_version, template, template_id, text, version, writing])

  function choose(mode: 'all' | 'invert' | 'none') {
    setChecked(new Set(parts.filter(p => allowed(p, skip) && (mode === 'all' || mode === 'invert' && !checked.has(p.url))).map(p => p.url)))
  }

  async function start() {
    if (!canStart || !status) return
    const target = folderOptions(folders).find(f => f.id === folder)?.path ?? '未分类'
    const generation = paid ? '由 ' + model + ' 新生成 ' + paid + ' 篇，最多扣 ' + paid + ' 次额度。长视频可能多次调用服务商。' : '本次不扣额度。'
    const warning = selected.some(p => p.existing) ? '\n已勾选有笔记的视频，将额外保存新副本。' : ''
    if (!window.confirm('确认将 ' + selected.length + ' 篇「' + note_type + '」保存到「' + target + '」？\n免费缓存 ' + free + ' 篇。' + generation + warning)) return
    onBusy(true)
    setCreating(true)
    setProblem('')
    try {
      const batch = await batchApi.create(account, options, selected, status.model_version, folder)
      if (batch) onStarted(batch)
      else setProblem('请刷新确认队列状态。')
    } catch (err) {
      setProblem(message(err))
    } finally {
      setCreating(false)
      onBusy(false)
    }
  }

  return <div className="video-form batch-planner">
    <fieldset disabled={creating}>
      <div className="batch-line">
        <label className="video-label" htmlFor="batch-links">批量视频链接</label>
        <button type="button" className="text-button" onClick={() => { setText(''); setChecked(new Set()); previous.current = '' }}>清空</button>
      </div>
      <textarea id="batch-links" value={text} rows={3} maxLength={64000} placeholder={'每行粘贴一个视频链接、分享文本或 BV 号\n可混合添加' + publicPlatforms.join('、') + '的公开视频'}
        onChange={event => setText(event.target.value)} />
      <div className="batch-line batch-help">
        <span>{waiting ? '正在解析 ' + done + ' / ' + links.urls.length : '最多 30 个链接，每批可生成 100 篇。解析不扣额度。'}</span>
        {!!text && <button type="button" className="text-button" disabled={waiting} onClick={() => setRetry(n => n + 1)}>重新解析</button>}
      </div>
      {!!links.invalid.length && <p className="auth-error">请检查第 {links.invalid.slice(0, 10).join('、')} 行，支持{publicPlatforms.join('、')}的公开视频链接。</p>}
      {links.urls.length > 30 && <p className="auth-error">超过 30 个链接，请分批添加。</p>}
      {errors.map(e => <p key={e} className="auth-error">{e}</p>)}
      {!!parts.length && <div className="batch-parts" aria-busy={!ready}>
        <div className="batch-line">
          <strong>已选 {selected.length} / {parts.length} 项</strong>
          <label><input type="checkbox" checked={skip} onChange={e => setSkip(e.target.checked)} />跳过已有笔记</label>
          <div>{(['all', 'invert', 'none'] as const).map(mode =>
            <button className="text-button" type="button" key={mode} disabled={!ready} onClick={() => choose(mode)}>{{all:'全选',invert:'反选',none:'全不选'}[mode]}</button>)}</div>
        </div>
        <div className="batch-rows" role="group" aria-label="批量选择视频和分 P">
          {parts.map(p => <label key={p.url} className="batch-row">
            <input type="checkbox" checked={checked.has(p.url) && allowed(p, skip)} disabled={!ready || !allowed(p, skip)} onChange={event => {
              const copy = new Set(checked)
              if (event.target.checked) copy.add(p.url)
              else copy.delete(p.url)
              setChecked(copy)
            }} />
            <span title={p.title}><span className="batch-platform">{platformName(p.url)}</span>{p.title}</span>
            <time>{p.duration ? formatTime(p.duration) : '—'}</time>
            <small data-free={p.free}>{p.duration > 7200 ? '超 2 小时' : p.existing && skip ? '已有笔记' : p.free ? '免费缓存' : '新生成'}</small>
          </label>)}
        </div>
      </div>}
      {children}
      <label className="batch-folder">保存到
        <select value={folder} onChange={event => setFolder(event.target.value)}>
          <option value="">未分类</option>
          {folderOptions(folders).map(f => <option key={f.id} value={f.id}>{f.path}</option>)}
        </select>
      </label>
      {folderError && <p className="auth-error">{folderError}</p>}
    </fieldset>
    <div className="video-submit">
      <div>
        <strong>{ready ? '已选 ' + selected.length + ' 篇 · 免费缓存 ' + free + ' 篇 · 新生成 ' + paid + ' 篇' : '勾选视频后查看预计用量'}</strong>
        <p>{tooMany ? '单批最多 100 篇，请减少勾选数量。' : insufficient ? '额度不足，请减少勾选数量。'
          : paid && !configured ? '生成新笔记需要先配置模型。' : ready ? '预计消耗 ' + paid + ' 次额度，后台逐篇处理。' : '解析后会自动合并重复视频和分 P。'}
          <a href="/?page=models" target="_blank" rel="noopener">模型设置 ↗</a></p>
      </div>
      <button type="button" className="note-primary" disabled={!canStart} onClick={() => void start()}>{creating ? '正在加入…' : '加入生成队列'}</button>
    </div>
    {problem && <p className="note-message note-error" role="alert">{problem}</p>}
  </div>
}

export function BatchQueue({ account, batch, changed, onOpen, visible, onRefresh }: {
  account: string
  batch: Batch | null
  changed: (batch: Batch | null) => void
  onOpen: (id: string) => void
  visible: boolean
  onRefresh: () => void
}) {
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [action, setAction] = useState<QueueAction>()
  const [expanded, setExpanded] = useState(false)
  const active = pending(batch)
  const last = useRef('')
  const current = batch?.items.find(running)
  const queued = batch?.items.filter(i => i.status === 'queued').length ?? 0
  const failed = batch?.items.filter(i => i.status === 'failed').length ?? 0
  const finished = batch?.items.filter(i => i.status === 'completed').length ?? 0
  const length = batch?.items.length ?? 0

  useEffect(() => {
    if (action) return
    const controller = new AbortController()
    let timer = 0
    const { signal } = controller
    async function poll() {
      try {
        const now = await batchApi.latest(account, signal)
        if (signal.aborted) return
        changed(now)
        setError('')
        if (now && (now.items.some(running) || !now.paused && pending(now))) timer = window.setTimeout(poll, 1800)
      } catch (err) { if (!signal.aborted) setError(message(err)) }
    }
    const recheck = () => setAttempt(n => n + 1)
    void poll()
    window.addEventListener('focus', recheck)
    return () => { controller.abort(); window.clearTimeout(timer); window.removeEventListener('focus', recheck) }
  }, [account, batch?.id, action, attempt, changed, visible])

  useEffect(() => {
    const signature = batch?.items.map(i => i.id + i.status).join() ?? ''
    if (signature !== last.current && last.current) onRefresh()
    last.current = signature
  }, [batch, onRefresh])

  async function control(next: QueueAction) {
    if (!batch || action) return
    if (next === 'cancel' && !window.confirm('停止当前视频并取消全部排队任务？已完成的笔记会保留，已调用的服务仍可能计费。')) return
    if (next === 'retry' && !window.confirm('使用原设置重试 ' + failed + ' 个失败任务？已扣除的应用额度不会重复扣除，服务商可能再次计费。')) return
    setAction(next)
    setError('')
    try {
      changed(await batchApi.control(account, batch.id, next))
      onRefresh()
    } catch (err) { setError(message(err)) }
    finally { setAction(undefined) }
  }

  if (!batch || !visible && !active) return error && visible ? <p className="auth-error">{error}
    <button onClick={() => setAttempt(n => n + 1)}>刷新队列</button></p> : null
  const show = expanded || active
  return <section className="batch-queue" aria-label="生成队列">
    <div className="batch-line">
      <strong>{active ? batch.paused ? '队列已暂停' : '批量生成中' : '最近一批'} · 已完成 {finished} / {length}</strong>
      {!!failed && <span>失败 {failed}</span>}
      <div>
        {!!queued && <button disabled={!!action} className="note-secondary" onClick={() => void control(batch.paused ? 'resume' : 'pause')}>{batch.paused ? '继续队列' : '暂停队列'}</button>}
        {active && <button disabled={!!action} className="text-button" onClick={() => void control('cancel')}>取消队列</button>}
        {!active && !!failed && <button disabled={!!action} className="note-secondary" onClick={() => void control('retry')}>重试失败项</button>}
        {!active && <button className="text-button" onClick={() => setExpanded(!expanded)}>{show ? '收起' : '查看明细'}</button>}
      </div>
    </div>
    {active && <progress value={length - queued - (current ? 1 : 0)} max={length} />}
    {current && <p role="status">{batch.paused && '当前视频完成后暂停。'}{current.title} · {current.message}</p>}
    {error && <p className="auth-error">{error} <button onClick={() => setAttempt(n => n + 1)}>刷新队列</button></p>}
    {show && <div className="batch-rows">
      {batch.items.map((i, index) => <div key={i.id} className="batch-row">
        <time>{index + 1}</time>
        <span title={i.title}><span className="batch-platform">{platformName(i.url)}</span>{i.title || i.url}
          {i.model && <span className="note-model">{i.model}</span>}</span>
        <small>{i.status === 'queued' ? i.free ? '排队 · 免费' : '排队中' : i.status === 'failed' ? i.message : taskStatusNames[i.status]}</small>
        {i.note_id && <button className="text-button" onClick={() => onOpen(i.note_id!)}>打开笔记</button>}
      </div>)}
    </div>}
  </section>
}
