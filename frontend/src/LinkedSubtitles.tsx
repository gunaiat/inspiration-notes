import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { tasksApi, type Quality } from './tasksApi'
import { readTranscriptFile } from './transcript'
import type { Segment } from './videoSelection'
import { formatTime } from './videoTimeline'
import './linkedSubtitles.css'

export interface LinkedSubtitle {
  title: string
  text: string
  duration: number
  sample: string
  quality: Quality
}

interface Props {
  account: string
  disabled: boolean
  duration: number
  ranges: Segment[]
  onChange: (file?: LinkedSubtitle) => void
}

async function readFile(file: File) {
  if (!/\.(srt|vtt)$/i.test(file.name)) throw new Error('请选择带时间的 SRT 或 VTT 字幕文件。')
  const { cues } = await readTranscriptFile(file)
  const text = cues.map(({ start, text }) => '[' + start + '] ' + text.replace(/\s+/g, ' ').trim()).join('\n')
  // The backend counts Unicode code points. Avoid expanding an oversized file into an array.
  if (text.length > 480000 || (text.length > 240000 && Array.from(text).length > 240000)) {
    throw new Error('解析后的字幕超过 24 万字，请分段导入。')
  }
  return { title: file.name.replace(/\.(srt|vtt)$/i, ''), text }
}

export default function LinkedSubtitles({ account, disabled, duration, ranges, onChange }: Props) {
  const input = useRef<HTMLInputElement>(null)
  const [drag, setDrag] = useState(false)
  const [file, setFile] = useState<File>()
  const [parsed, setParsed] = useState<Pick<LinkedSubtitle, 'title' | 'text'>>()
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [seconds, setSeconds] = useState(0)
  const report = useEffectEvent(onChange)
  const selection = JSON.stringify(ranges)

  function select(next?: File, message = '') {
    if (disabled) return
    onChange()
    setParsed(undefined)
    setSeconds(0)
    setError(message)
    setFile(next)
  }

  useEffect(() => {
    if (!file) return
    let cancelled = false
    readFile(file).then(result => {
      if (!cancelled) setParsed(result)
    }).catch(err => {
      if (!cancelled) setError(err instanceof Error ? err.message : '无法读取文件，请重新选择。')
    })
    return () => { cancelled = true }
  }, [file])

  useEffect(() => {
    if (!parsed) return
    // A new range or a late platform response invalidates the old quality report.
    report()
    setSeconds(0)
    setError('')
    const controller = new AbortController()
    const { signal } = controller
    const timer = window.setTimeout(async () => {
      try {
        const result = await tasksApi.inspectSubtitle(account, parsed.text, duration, JSON.parse(selection), signal)
        if (!signal.aborted) {
          setSeconds(result.duration)
          report({ ...parsed, ...result })
        }
      } catch (err) {
        if (!signal.aborted) setError(err instanceof Error ? err.message : '检测失败，请重试。')
      }
    }, 250)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [account, parsed, duration, selection, retry])

  return <section className="linked-subtitles" aria-label="补充字幕">
    <input type="file" hidden ref={input} disabled={disabled} accept=".srt,.vtt" aria-label="选择字幕文件"
      onChange={e => {
        const picked = e.target.files?.[0]
        e.target.value = ''
        if (picked) select(picked)
      }} />
    {!file ? <button type="button" className="linked-subtitle-drop" data-drag={drag} disabled={disabled}
      onClick={() => input.current?.click()}
      onDragOver={e => { e.preventDefault(); if (!disabled) setDrag(true) }}
      onDragLeave={() => setDrag(false)}
      onDrop={e => {
        e.preventDefault()
        setDrag(false)
        if (e.dataTransfer.files.length === 1) select(e.dataTransfer.files[0])
        else select(undefined, '每次只能导入一个字幕文件。')
      }}>
      <svg width="25" height="25" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.6" fill="none" aria-hidden="true">
        <rect x="2" y="5" width="20" height="14" rx="3"/>
        <path d="M5 12h3m2 0h9M5 15h8m2 0h4"/>
      </svg>
      <span><strong>选择字幕或拖放到这里</strong>
        <small>SRT、VTT · UTF-8 编码 · 最大 4 MB</small></span>
    </button> : <div className="linked-subtitle-file">
      <div role="status">
        <strong>{file.name}</strong>
        {!seconds && !error && <>
          <small>{parsed ? '正在检查字幕与所选范围…' : '正在读取字幕…'}</small>
          <progress aria-label="检查字幕" />
        </>}
        {!!seconds && <small>{duration ? '已按视频时长检查' :
          '未取得视频时长，按最后一条字幕起点估算为 ' + formatTime(seconds) + '，无法判断片尾是否缺失。'}</small>}
      </div>
      {error && parsed && <button type="button" className="text-button" disabled={disabled}
        onClick={() => setRetry(n => n + 1)}>重试</button>}
      <button type="button" className="text-button" disabled={disabled} onClick={() => select()}>移除字幕</button>
    </div>}
    {error && <p className="auth-error" role="alert">{error}</p>}
  </section>
}
