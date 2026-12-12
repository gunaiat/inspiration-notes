import { useEffect, useState } from 'react'
import { tasksApi } from './tasksApi'
import type { Task } from './tasksApi'

const message = (error: unknown) => error instanceof Error ? error.message : '操作失败，请稍后重试。'
const formatDate = (value: string) => {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
}

interface TasksPageProps {
  accountEmail: string
  onBlockChange: (dirty: boolean, busy: boolean) => void
  onImport: (url: string) => void
}

export default function TasksPage({ accountEmail, onBlockChange, onImport }: TasksPageProps) {
  const [tasks, setTasks] = useState<Task[]>([])
  const [url, setUrl] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [loadVersion, setLoadVersion] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    tasksApi.list(accountEmail, controller.signal)
      .then((items) => { if (!controller.signal.aborted) setTasks(items) })
      .catch((err: unknown) => { if (!controller.signal.aborted) setError(message(err)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [accountEmail, loadVersion])

  useEffect(() => {
    onBlockChange(false, busy)
    return () => onBlockChange(false, false)
  }, [busy, onBlockChange])

  const create = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (busy || loading) return
    if (!url.trim()) { setError('请输入 B 站视频链接。'); return }
    setBusy(true); setError(''); setNotice('')
    try {
      const task = await tasksApi.create(accountEmail, url.trim())
      setTasks((current) => [task, ...current])
      setUrl('')
      setNotice('链接已保存。转写功能尚未接入，任务不会自动处理。')
    } catch (err) { setError(message(err)) } finally { setBusy(false) }
  }

  const remove = async (id: string) => {
    if (busy || loading || !window.confirm('确定删除这条任务记录吗？')) return
    setBusy(true); setError(''); setNotice('')
    try {
      await tasksApi.remove(accountEmail, id)
      setTasks((current) => current.filter((task) => task.id !== id))
      setNotice('任务记录已删除。')
    } catch (err) { setError(message(err)) } finally { setBusy(false) }
  }

  return <>
    <div className="heading-row"><div><p className="eyebrow">YOUR ACTIVITY <span>✳</span></p><h1>任务记录</h1><p className="subtitle">保存 B 站视频链接，稍后整理成笔记。</p></div></div>
    <p className="task-explainer">请粘贴含 BV 或 av 号的完整视频链接，暂不支持 b23.tv 短链接。保存后可手动导入字幕，笔记会附上视频来源。目前不支持自动转写。</p>
    <form className="task-create" onSubmit={create}>
      <label htmlFor="task-url">B 站视频链接</label>
      <div className="task-form-row"><input id="task-url" type="url" maxLength={2048} value={url} disabled={busy} placeholder="https://www.bilibili.com/video/..." onChange={(event) => { setUrl(event.target.value); setNotice('') }} required /><button className="note-primary" disabled={busy || loading} type="submit">{busy ? '处理中…' : '保存链接'}</button></div>
    </form>
    {error && <div className="note-message note-error" role="alert">{error}<button type="button" disabled={loading || busy} onClick={() => setLoadVersion((n) => n + 1)}>刷新列表</button></div>}
    {notice && <p className="note-message note-success" role="status">{notice}</p>}
    <section className="task-list-panel" aria-label="任务列表"><div className="notes-list-heading"><h2>已保存的链接</h2><span>{loading ? '加载中' : `${tasks.length} 条`}</span></div>
      {loading ? <p className="notes-empty">正在加载任务…</p> : tasks.length === 0 ? <p className="notes-empty">还没有任务，保存一个 B 站视频链接开始。</p> : (
        <ul className="task-list">{tasks.map((task) => (
          <li className="task-item" key={task.id}>
            <div className="task-item-content">
              <span className="task-status">{task.status === 'awaiting_integration' ? '等待接入转写' : '状态未知'}</span>
              <p>{task.url}</p>
              <time dateTime={task.created_at}>保存于 {formatDate(task.created_at)}</time>
            </div>
            <div className="task-actions">
              <button className="note-secondary" type="button" disabled={busy} onClick={() => onImport(task.url)} aria-label={`导入字幕 ${task.url}`}>导入字幕</button>
              <button className="note-delete" type="button" disabled={busy} onClick={() => remove(task.id)} aria-label={`删除任务 ${task.url}`}>删除</button>
            </div>
          </li>
        ))}</ul>
      )}
    </section>
  </>
}
