import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { confirmResume, isRunning, stageNames, stageProgress, taskMetrics, tasksApi, taskStatusNames, type Task } from './tasksApi'
import { discardMedia, type UploadedMedia } from './localMediaApi'
import LocalMedia from './LocalMedia'
import { isLocalMedia, platformName } from './videoLink'
import './taskProgress.css'

const guidance: Record<string, [string, string]> = {
  interrupted: ['服务中断', '确认后台服务已启动，继续时会跳过已保存的部分。'],
  quota: ['额度或频率限制', '检查账号额度和服务商余额。若触发限流，请稍后继续。'],
  settings: ['模型配置', '检查模型设置中的服务地址、密钥和模型权限。变更模型后请重新生成。'],
  network: ['网络或超时', '检查网络和服务可用性。长视频可改选较短的片段。'],
  media: ['媒体或字幕', '请核对时长、选段和音轨，也可导入可用的音视频文件或文字稿。'],
  source: ['来源不可用', '请确认视频允许访客访问。若平台限制解析，可导入你有权使用的本地文件。'],
  speech: ['语音识别', '检查转写模型设置，或切换到可用的字幕。'],
  model: ['笔记生成', '请检查生成模型的可用性。继续时会保留已完成的转写和章节。'],
  save: ['保存失败', '检查本机磁盘空间后继续，已保存的成稿可以直接写入。'],
}

interface ResumeRequest {
  task: Task
  finish: (task?: Task) => void
}

function ResumeMediaDialog({ account, task, finish }: ResumeRequest & { account: string }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [media, setMedia] = useState<UploadedMedia>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const staged = useRef('')
  const directFile = isLocalMedia(task.url)
  const ready = !!media && (!directFile || media.url === task.url)
  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => {
      element.close()
      if (staged.current) void discardMedia(account, staged.current)
    }
  }, [account])

  function select(file?: UploadedMedia) {
    if (staged.current) void discardMedia(account, staged.current)
    staged.current = file?.url ?? ''
    setMedia(file)
    setError(file && directFile && file.url !== task.url ? '文件内容与原任务不一致，请移除后重新导入。' : '')
  }

  async function resume() {
    if (busy || !ready) return
    setBusy(true)
    try {
      const updated = await tasksApi.resume(account, task.id, directFile ? undefined : media.url)
      staged.current = ''
      finish(updated)
    } catch (err) {
      setError(err instanceof Error ? err.message : '恢复任务失败。')
      setBusy(false)
    }
  }

  return <dialog ref={dialog} className="task-details" aria-label="恢复音视频任务"
    onCancel={e => { e.preventDefault(); if (!busy) finish() }}>
    <header><strong>恢复音视频任务</strong>
      <button type="button" className="text-button" disabled={busy} onClick={() => finish()}>取消</button></header>
    <p>请重新导入{task.title ? '《' + task.title + '》' : '原文件'}，系统会核对文件内容并保留已完成的进度。</p>
    <fieldset disabled={busy} className="task-reimport">
      <LocalMedia account={account} media={media} disabled={busy} onChange={select} />
    </fieldset>
    <p className="task-hint">沿用原模板和模型，已扣的应用额度不会重复扣除。未完成的请求可能由服务商再次计费。</p>
    {error && <p role="alert" className="task-warning">{error}</p>}
    <button type="button" className="note-primary" disabled={busy || !ready} onClick={resume}>
      {busy ? '正在恢复…' : '继续生成'}</button>
  </dialog>
}

export function useResumeTask(account: string) {
  const [pending, setPending] = useState<ResumeRequest>()
  async function resumeTask(task: Task) {
    if (!task.needs_file) return confirmResume() ? tasksApi.resume(account, task.id) : undefined
    return new Promise<Task | undefined>(resolve => {
      setPending({ task, finish: item => { setPending(undefined); resolve(item) } })
    })
  }
  const resumeDialog = pending && <ResumeMediaDialog account={account} {...pending} />
  return { resumeTask, resumeDialog }
}

interface Props {
  task: Task
  account: string
  onRefresh: () => void
  disabled?: boolean
}

function duration(seconds: number) {
  if (seconds < 1) return '不足 1 秒'
  return (seconds >= 60 ? Math.floor(seconds / 60) + ' 分 ' : '') + seconds % 60 + ' 秒'
}

function Stages({ task, compact = false }: { task: Task; compact?: boolean }) {
  const stages = task.stages ?? []
  if (!stages.length) return null
  return <ol className="task-stages">
    {(compact ? stages.slice(-1) : stages).map(stage => {
      const live = isRunning(task) && stage === stages.at(-1)
      const { count, remaining, percent } = stageProgress(stage, live)
      return <li key={stage.stage} className={live ? 'is-current' : ''}>
        <div className="task-stage-title">
          <strong>{stageNames[stage.stage]}</strong>
          {count && <span>{count}{live && percent != null && ' · ' + percent + '%'}</span>}
          <time>{duration(stage.seconds)}</time>
        </div>
        {live && <progress aria-label={stageNames[stage.stage]} max={100} value={percent} />}
        {remaining != null && <small>当前阶段预计还需约 {duration(remaining)}</small>}
      </li>
    })}
  </ol>
}

function Pause({ task, account, onRefresh, disabled }: Props) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  if (!isRunning(task) || task.batch) return null
  async function pause() {
    if (!window.confirm('暂停这次生成？已完成的部分会保留。未完成的请求可能已产生费用。'
      + (isLocalMedia(task.url) ? '临时文件会清理，若原文尚未保存，继续时需要重新选择相同文件。' : ''))) return
    setBusy(true)
    setError('')
    try {
      await tasksApi.pause(account, task.id)
      onRefresh()
    } catch (err) { setError(err instanceof Error ? err.message : '暂停失败，请刷新后重试。') }
    finally { setBusy(false) }
  }
  return <>
    <button type="button" className="note-secondary" disabled={disabled || busy} onClick={pause}>{busy ? '正在暂停…' : '暂停'}</button>
    {error && <span role="alert" className="task-warning">{error}</span>}
  </>
}

export function TaskDetails(props: Props) {
  const [open, setOpen] = useState(false)
  return <>
    <button type="button" className="text-button task-details-link" onClick={() => setOpen(true)}>任务详情</button>
    {open && createPortal(<DetailDialog {...props} onClose={() => setOpen(false)} />, document.body)}
  </>
}

function DetailDialog({ onClose, ...props }: Props & { onClose: () => void }) {
  const { task } = props
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])
  const hint = task.error_code && guidance[task.error_code]
  return <dialog className="task-details" ref={dialog} aria-label="任务详情" onCancel={onClose}>
      <header>
        <strong>任务详情</strong>
        <button type="button" className="text-button" onClick={onClose}>关闭</button>
      </header>
      <h3>{task.title || (isLocalMedia(task.url) ? '音视频文件' : task.url)}</h3>
      <div className="task-kinds">{[platformName(task.url), task.note_type, taskStatusNames[task.status]].filter(Boolean).join(' · ')}</div>
      <p className={task.status === 'failed' ? 'task-warning' : 'task-info'}>{task.message ?? taskStatusNames[task.status]}</p>
      {hint && <p className="task-hint"><strong>{hint[0]}</strong>　{hint[1]}</p>}
      {task.needs_file && <p className="task-hint">临时文件已清理，继续时请重新上传原文件或导入内容相同的直链。</p>}
      <Stages task={task} />
      <dl>
        {task.model && <><dt>生成模型</dt><dd>{task.model}</dd></>}
        {task.asr_model && <><dt>转写模型</dt><dd>{task.asr_model}</dd></>}
        <dt>提交时间</dt><dd>{new Date(task.created_at).toLocaleString('zh-CN')}</dd>
        {taskMetrics(task) && <><dt>处理统计</dt><dd>{taskMetrics(task)}</dd></>}
      </dl>
      {task.batch && isRunning(task) && <p>请在批量队列中暂停后续任务。</p>}
      <Pause {...props} />
    </dialog>
}

export default function TaskProgress(props: Props & { onStop: () => void; onHistory: () => void }) {
  const { task, disabled, onStop, onHistory } = props
  return <section className="task-live" aria-label="生成进度">
    <div className="task-live-heading"><strong role="status">{task.message || taskStatusNames[task.status]}</strong>
      <TaskDetails {...props} />
    </div>
    <Stages task={task} compact />
    <div className="task-live-controls">
      <span>{taskMetrics(task)}</span>
      <button type="button" className="text-button" onClick={onHistory}>全部任务</button>
      <Pause {...props} />
      <button type="button" className="note-delete" disabled={disabled} onClick={onStop}>停止生成</button>
    </div>
  </section>
}
