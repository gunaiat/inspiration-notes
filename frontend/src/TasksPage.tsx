import { useEffect, useState } from 'react'
import { isRunning, tasksApi, taskStatusNames, type Task } from './tasksApi'
import './tasks.css'

const message = (error: unknown) => error instanceof Error ? error.message : '操作失败，请稍后重试。'
const formatDate = (value: string) => {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
}

interface TasksPageProps {
  accountEmail: string
  onBlockChange: (dirty: boolean, busy: boolean) => void
  onGenerate: (url: string, templateId?: string) => void
  onOpen: (id: string) => void
}

export default function TasksPage({ accountEmail, onBlockChange, onGenerate, onOpen }: TasksPageProps) {
  const [tasks, setTasks] = useState<Task[]>([])
  const [loading, setLoading] = useState(true)
  const [busyId, setBusyId] = useState('')
  const [loadError, setLoadError] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [loadVersion, setLoadVersion] = useState(0)
  const busy = !!busyId
  const activeCount = tasks.filter(isRunning).length

  useEffect(() => {
    // Pause polling during mutations so a late list response can't restore a removed or cancelled task.
    if (busy) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number | undefined
    async function load() {
      try {
        const items = await tasksApi.list(accountEmail, signal)
        if (signal.aborted) return
        setTasks(items)
        setLoadError('')
        if (items.some(isRunning)) timer = window.setTimeout(load, 2500)
      } catch (err) {
        if (!signal.aborted) setLoadError(message(err))
      } finally {
        if (!signal.aborted) setLoading(false)
      }
    }
    void load()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [accountEmail, loadVersion, busy])

  useEffect(() => {
    onBlockChange(false, busy)
    return () => onBlockChange(false, false)
  }, [busy, onBlockChange])

  function refresh() {
    setLoading(true)
    setLoadError('')
    setError('')
    setNotice('')
    setLoadVersion((version) => version + 1)
  }

  async function cancelOrRemove(task: Task) {
    if (busy || loading) return
    const cancel = isRunning(task)
    const question = cancel
      ? '确定取消这次生成吗？已处理的部分仍可能产生费用。'
      : '确定删除这条任务记录吗？已生成的笔记会保留。'
    if (!window.confirm(question)) return
    setBusyId(task.id)
    setError('')
    setNotice('')
    try {
      if (cancel) {
        const updated = await tasksApi.cancel(accountEmail, task.id)
        setTasks((items) => items.map((item) => item.id === updated.id ? updated : item))
        setNotice('任务' + taskStatusNames[updated.status] + '。')
      } else {
        await tasksApi.remove(accountEmail, task.id)
        setTasks((items) => items.filter((item) => item.id !== task.id))
        setNotice('任务记录已删除。')
      }
    } catch (err) {
      setError(message(err))
    } finally {
      setBusyId('')
    }
  }

  return <>
    <div className="heading-row tasks-heading">
      <div>
        <p className="eyebrow">YOUR ACTIVITY <span>✳</span></p>
        <h1>任务记录</h1>
        <p className="subtitle">查看视频笔记的生成进度，或用同一链接换个类型重新生成。</p>
      </div>
      <button className="note-primary" disabled={busy} onClick={() => onGenerate('')}>新建视频笔记</button>
    </div>
    {(loadError || error) && <p className="note-message note-error" role="alert">{loadError || error}</p>}
    {notice && <p className="note-message note-success" role="status">{notice}</p>}
    <section className="task-list-panel" aria-labelledby="task-list-title">
      <div className="notes-list-heading">
        <h2 id="task-list-title">全部任务</h2>
        <span role="status">{loading ? '正在加载…' : loadError ? '刷新失败' :
          activeCount ? `${activeCount} 条进行中 · 自动刷新` : `共 ${tasks.length} 条`}</span>
        <button className="text-button" disabled={loading || busy} onClick={refresh}>刷新列表</button>
      </div>
      {!loading && !loadError && !tasks.length &&
        <p className="notes-empty">还没有生成任务。新建视频笔记，粘贴链接并选择笔记类型即可开始。</p>}
      <ul className="task-list">
        {tasks.map((task) => {
          const running = isRunning(task)
          const noteId = task.status === 'completed' && task.note_id
          const disabled = busy || loading
          return <li className="task-item" key={task.id} data-status={task.status}>
            <div className="task-item-content">
              <div className="task-meta">
                <span className="task-status">{taskStatusNames[task.status]}</span>
                {task.note_type && <strong>{task.note_type}</strong>}
                <time dateTime={task.created_at}>{formatDate(task.created_at)}</time>
              </div>
              <h3>{task.title || task.url}</h3>
              {task.title && <p className="task-source" title={task.url}>{task.url}</p>}
              {task.message && <p className="task-message">{task.message}</p>}
            </div>
            <div className="task-actions">
              {noteId && <button className="note-primary" disabled={disabled} onClick={() => onOpen(noteId)}>打开笔记</button>}
              {!running && <button className={noteId ? 'note-secondary' : 'note-primary'} disabled={disabled}
                onClick={() => onGenerate(task.url, task.template_id)}>
                {task.status === 'awaiting_integration' ? '选择笔记类型' : '重新生成'}
              </button>}
              <button className="note-delete" disabled={disabled} onClick={() => cancelOrRemove(task)}>
                {busyId === task.id ? '处理中…' : running ? '取消任务' : '删除记录'}
              </button>
            </div>
          </li>
        })}
      </ul>
    </section>
  </>
}
