import { useEffect, useState } from 'react'
import { tasksApi, type GenerateTaskInput, type VideoPreview } from './tasksApi'
import { formatTime } from './videoTimeline'
import { formatDate } from './library'
import { videoTypes } from './videoTypes'
import { isLocalMedia, platformName, supportedLink } from './videoLink'

interface Check {
  key: string
  video: string
  data?: VideoPreview
  error?: string
}

export function usePreview(account: string, version: number | undefined, input: GenerateTaskInput, refresh: number) {
  const [result, setResult] = useState<Check>()
  const [retry, setRetry] = useState(0)
  // The server only needs to know whether private instructions exist, never their contents.
  const { url, model_mode, detail, prompt_version, writing, source_note_id, source_mode } = input
  const ranges = JSON.stringify(input.ranges ?? [])
  const type = videoTypes.find((t) => t.id === input.template_id)
  const custom = !!input.instructions.trim() || !!input.glossary?.trim() || !!input.fresh_audio
  const video = JSON.stringify([account, url])
  const key = !source_note_id && (supportedLink(url) || isLocalMedia(url)) && version !== undefined
    ? JSON.stringify([account, version, url, type?.id, custom, model_mode, detail, prompt_version, writing, source_mode, ranges, refresh, retry])
    : ''

  useEffect(() => {
    if (!key || version === undefined) { setResult(undefined); return }
    const controller = new AbortController()
    const { signal } = controller
    const timer = window.setTimeout(async () => {
      try {
        const data = await tasksApi.preview(account, {
          url, note_type: type?.name ?? '', template_id: type?.id ?? 'private', template: type?.prompt ?? '',
          instructions: custom ? 'custom' : '', model_mode, detail, prompt_version, writing,
          source_mode, ranges: JSON.parse(ranges),
        }, version, signal)
        if (!signal.aborted) setResult({ key, video, data })
      } catch (err) {
        if (!signal.aborted) setResult(previous => ({
          key, video, data: previous?.video === video ? previous.data : undefined,
          error: err instanceof Error ? err.message : '视频预览失败。',
        }))
      }
    }, 400)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [account, key, video, version, url, type, custom, model_mode, detail, prompt_version, writing, source_mode, ranges])
  const current = key && result?.key === key ? result : undefined
  // Keep the same video's card in place on preset changes. Billing always uses the current check.
  const card = key && result?.video === video ? result.data : undefined
  return { card, data: current?.error ? undefined : current?.data, error: current?.error,
    pending: !!key && !current, retry: () => setRetry(n => n + 1) }
}

export default function PreviewCard({ data, onOpen, onSelect, onRetry }: {
  data: VideoPreview
  onOpen: (id: string) => void
  onSelect: (url: string) => void
  onRetry: () => void
}) {
  const [broken, setBroken] = useState('')
  const local = isLocalMedia(data.url)
  const cover = data.cover !== broken && (/^https:\/\/i\d\.hdslb\.com\/bfs\//.test(data.cover)
    || /^https:\/\/i\.ytimg\.com\/vi\/[\w-]{11}\/hqdefault\.jpg$/.test(data.cover))
  if (local && !data.notes.length) return null
  return <section className="video-preview" aria-label="视频预览">
    {!local && <div className="preview-top">
      <div className="preview-cover">
        {cover ? <img src={data.cover} referrerPolicy="no-referrer" alt="" onError={() => setBroken(data.cover)} />
          : <svg width="36" height="36" viewBox="0 0 36 36" fill="none" aria-hidden="true">
            <rect x="3" y="8" width="30" height="22" rx="6" stroke="currentColor" strokeWidth="2"/>
            <path d="M15 14v10l8-5z" fill="currentColor"/>
          </svg>}
        {data.duration > 0 && <span>{formatTime(data.duration)}</span>}
      </div>
      <div className="preview-summary">
        <strong>{data.title}</strong>
        <div><span>{platformName(data.url)}</span>{data.author && <span>作者 · {data.author}</span>}
          {data.parts.length > 1 && <span>共 {data.parts.length} P</span>}
          {data.offline && <span>来自本地记录 <button type="button" className="text-button" onClick={onRetry}>重新解析</button></span>}
        </div>
        {data.parts.length > 1 && <select aria-label="选择分 P" value={data.part}
          onChange={event => {
            const part = data.parts.find(item => item.part === Number(event.target.value))
            if (part) onSelect(part.url)
          }}>
          {data.parts.map(part => <option key={part.part} value={part.part}>
            P{part.part} · {part.title}（{formatTime(part.duration)}）{part.duration > 7200 ? ' · 超过 2 小时' : ''}
          </option>)}
        </select>}
      </div>
    </div>}
    {!!data.notes.length && <details className="preview-notes">
      <summary>你已保存该{local ? '文件' : '视频'}的 {data.notes.length} 篇笔记<span>查看已有笔记</span></summary>
      {data.notes.map(note => <button key={note.id} type="button" onClick={() => onOpen(note.id)}>
        <strong>{note.title}</strong>
        <span>{videoTypes.find(type => type.id === note.template_id)?.name ?? '笔记'} · {note.model && note.model + ' · '}{formatDate(note.updated_at)} ↗</span>
      </button>)}
    </details>}
  </section>
}
