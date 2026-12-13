import { useEffect, useRef, useState, type ReactNode } from 'react'
import { currentFrame, framesApi, imagePath, type Frame } from './framesApi'
import { formatTime } from './videoTimeline'
import './frames.css'

type Seek = (seconds: number) => void
const message = (err: unknown) => err instanceof Error ? err.message : '画面处理失败，请稍后重试。'

export function useFrames(account: string, id: string) {
  const [items, setItems] = useState<Frame[]>([])
  const [loaded, setLoaded] = useState(false)
  const [pending, setPending] = useState('加载画面')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [model, setModel] = useState('')
  const [modelError, setModelError] = useState(false)

  useEffect(() => {
    const ctrl = new AbortController()
    const { signal } = ctrl
    setPending('加载画面')
    setError('')
    setNotice('')
    framesApi.list(account, id, signal).then((list) => {
      if (!signal.aborted) setItems(list)
    }).catch((err) => { if (!signal.aborted) setError(message(err)) })
      .finally(() => { if (!signal.aborted) { setPending(''); setLoaded(true) } })
    framesApi.model(account, signal).then((result) => {
      if (!signal.aborted) { setModel(result.model); setModelError(false) }
    }).catch(() => { if (!signal.aborted) { setModelError(true); setModel('') } })
    return () => ctrl.abort()
  }, [account, id, refresh])

  async function perform(label: string, action: () => Promise<string>) {
    if (pending) return
    setPending(label)
    setError('')
    setNotice('')
    try { setNotice(await action()) }
    catch (err) { setError(message(err)) }
    finally { setPending('') }
  }

  function capture(player: HTMLVideoElement | null) {
    return perform('保存截图', async () => {
      const { seconds, jpeg } = await currentFrame(player)
      const added = await framesApi.capture(account, id, seconds, jpeg)
      setItems((list) => [...list, added].sort((a, b) => a.seconds - b.seconds))
      return formatTime(seconds) + ' 截图已插入笔记'
    })
  }

  function scan() {
    return perform('本机提取画面，可能需要几分钟', async () => {
      const list = await framesApi.scan(account, id)
      const count = list.filter((f) => !items.some((old) => old.id === f.id)).length
      setItems(list)
      return count ? '已将 ' + count + ' 张新画面插入笔记' : '没有发现新画面'
    })
  }

  function remove(frame: Frame) {
    if (!window.confirm('从笔记中删除 ' + formatTime(frame.seconds) + ' 的截图和识别文字？此操作无法撤销。')) return
    return perform('删除画面', async () => {
      await framesApi.remove(account, id, frame)
      setItems((list) => list.filter((f) => f.id !== frame.id))
      return '截图已删除'
    })
  }

  function recognize(frame: Frame) {
    if (!model || !window.confirm('将这一张截图发送到百炼（' + model + '）识别文字？消耗 1 次 AI 额度，服务商可能收费。'
      + (frame.text ? '成功后将替换原有识别文字。' : ''))) return
    return perform('识别 ' + formatTime(frame.seconds) + ' 的画面', async () => {
      const updated = await framesApi.recognize(account, id, frame, model)
      setItems((list) => list.map((f) => f.id === frame.id ? updated : f))
      return '识别文字已保存到图下，请对照画面核实'
    })
  }
  return { items, loaded, pending, notice, error, model, modelError, capture, remove, scan, recognize,
    reload: () => setRefresh((n) => n + 1) }
}

interface FigureProps {
  id: string
  frame: Frame
  seek: Seek
  children?: ReactNode
}

export function FrameFigure({ id, frame, seek, children }: FigureProps) {
  const modal = useRef<HTMLDialogElement>(null)
  const src = imagePath(id, frame)
  const time = formatTime(frame.seconds)
  return <figure className="video-figure">
    <button className="frame-preview" aria-label={'放大截图 ' + time} onClick={() => modal.current?.showModal()}>
      <img src={src} loading="lazy" alt={time + ' 的视频截图'} />
    </button>
    <figcaption>
      <button className="note-time" onClick={() => seek(frame.seconds)}>{time}</button>
      <span>{frame.kind === 'auto' ? '智能提取' : '手动截图'}</span>
      {children}
    </figcaption>
    {frame.text && <details className="frame-ocr" open><summary>识别文字</summary><div>{frame.text}</div></details>}
    <dialog className="study-dialog frame-large" aria-label="查看截图" ref={modal} onKeyDown={(e) => e.stopPropagation()}>
      <header><strong>{time}</strong><button className="text-button" onClick={() => modal.current?.close()}>关闭</button></header>
      <img alt={time + ' 的视频截图'} src={src} loading="lazy" />
    </dialog>
  </figure>
}

export function FramePanel({ id, frames, seek }: { id: string; frames: ReturnType<typeof useFrames>; seek: Seek }) {
  const busy = !!frames.pending
  return <section className="frame-panel" aria-label="关键画面">
    <header>
      <strong>{frames.items.length} / 36 张</strong>
      <button className="text-button" onClick={frames.reload} disabled={busy}>刷新</button>
      <button className="note-primary" disabled={busy || frames.items.length >= 36} onClick={frames.scan}>智能提取</button>
    </header>
    <p>在本机临时下载公开视频（限 512 MiB），根据画面变化和相似度筛选最多 12 张截图，按时间插入笔记。提取不调用 AI。</p>
    {frames.pending && <p role="status">{frames.pending}…</p>}
    {frames.error && <p role="alert" className="note-error">{frames.error}</p>}
    {frames.notice && <p role="status" className="frames-saved">{frames.notice}</p>}
    {!frames.model && frames.items.length > 0 && <p>{frames.modelError ? '视觉模型加载失败，请刷新重试。'
      : '管理员在系统设置中填写百炼密钥和视觉模型后，可识别文字、公式和代码。'}</p>}
    {!frames.items.length && !busy && !frames.error &&
      <div className="frame-empty">可用「智能提取」筛选课件画面，也可在视频下方点「截图」保留当前画面。</div>}
    {frames.items.map((frame) => <FrameFigure key={frame.id} id={id} frame={frame} seek={seek}>
      <button className="text-button" disabled={busy || !frames.model} onClick={() => frames.recognize(frame)}>
        {frame.text ? '重新识别' : '识别文字'}
      </button>
      <button className="text-button frame-delete" disabled={busy} onClick={() => frames.remove(frame)}>删除</button>
    </FrameFigure>)}
  </section>
}
