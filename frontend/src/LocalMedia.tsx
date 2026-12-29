import { useEffect, useRef, useState } from 'react'
import { discardMedia, importDirect, mediaAccept, uploadMedia, type UploadedMedia } from './localMediaApi'
import { formatTime } from './videoTimeline'
import './localMedia.css'

interface Props {
  account: string
  disabled: boolean
  media?: UploadedMedia
  initialDirect?: string
  onChange: (media?: UploadedMedia) => void
}

function sizeLabel(size: number) {
  const unit = size < 1024 ** 2 ? 'KiB' : 'MiB'
  return (size / (unit === 'KiB' ? 1024 : 1024 ** 2)).toFixed(1) + ' ' + unit
}

export default function LocalMedia({ account, disabled, media, initialDirect, onChange }: Props) {
  const picker = useRef<HTMLInputElement>(null)
  const request = useRef<AbortController | null>(null)
  const [drag, setDrag] = useState(false)
  const [direct, setDirect] = useState(!!initialDirect)
  const [url, setUrl] = useState(initialDirect ?? '')
  const [progress, setProgress] = useState(0)
  const [loading, setLoading] = useState('')
  const [error, setError] = useState('')
  useEffect(() => () => request.current?.abort(), [])

  async function load(file?: File) {
    if (disabled || request.current || media) return
    const controller = new AbortController()
    const { signal } = controller
    request.current = controller
    setProgress(0)
    setLoading(file ? file.name : '正在从直链导入…')
    setError('')
    try {
      const uploaded = file ? await uploadMedia(account, file, signal, setProgress) : await importDirect(account, url.trim(), signal)
      if (signal.aborted) void discardMedia(account, uploaded.url)
      else {
        setUrl('')
        onChange(uploaded)
      }
    } catch (err) {
      if (!signal.aborted) setError(err instanceof Error && !(err instanceof TypeError) ? err.message : '导入中断，请检查网络后重试。')
    } finally {
      request.current = null
      setLoading('')
    }
  }

  return <section className="local-media" aria-label="音视频文件">
    <div className="media-label">
      <strong className="video-label">{media ? '已导入文件' : direct ? '音视频直链' : '本地音视频'}</strong>
      {!loading && !media && <button className="text-button" type="button" onClick={() => {
        setDirect(!direct); setError(''); setUrl('')
      }}>{direct ? '改为上传本地文件' : '从 HTTPS 直链导入'} →</button>}
    </div>
    {media ? <div className="media-row" role="status">
      <div><strong>{media.title}</strong>
        <small>{formatTime(media.duration)} · {sizeLabel(media.size)}
          {media.has_audio && ' · 有音轨'}{media.has_subtitles && ' · 含内置字幕'}</small>
      </div>
      <button type="button" className="text-button" onClick={() => onChange()}>移除文件</button>
    </div> : loading ? <div className="media-row" role="status">
      <div><strong>{loading}</strong>
        <progress value={direct || progress === 100 ? undefined : progress} max={100} aria-label="导入进度" />
        <small>{direct ? '下载后将自动分析文件' : progress === 100 ? '正在分析文件…' : '正在上传 · ' + progress + '%'}</small>
      </div>
      <button type="button" className="text-button" onClick={() => request.current?.abort()}>取消导入</button>
    </div> : direct ? <>
      <div className="media-direct">
        <input type="url" autoComplete="off" aria-label="音视频直链" maxLength={2048} value={url}
          placeholder="https://example.com/lesson.mp4" onChange={event => { setUrl(event.target.value); setError('') }}
          onKeyDown={event => { if (event.key === 'Enter' && !event.nativeEvent.isComposing) { event.preventDefault(); if (url.trim()) void load() } }} />
        <button type="button" className="note-secondary" disabled={!url.trim()} onClick={() => void load()}>导入文件</button>
      </div>
      <p>仅支持公开、无参数、无签名且不跳转的 HTTPS 音视频直链，最大 256 MiB。确认导入后才下载，不保存原链接。</p>
    </> : <>
      <input hidden type="file" ref={picker} accept={mediaAccept} aria-label="选择音视频文件" onChange={event => {
        const file = event.target.files?.[0]
        event.target.value = ''
        if (file) void load(file)
      }} />
      <button type="button" className="media-drop" data-drag={drag} onClick={() => picker.current?.click()}
        onDragOver={event => { event.preventDefault(); if (!disabled) setDrag(true) }}
        onDragLeave={() => setDrag(false)} onDrop={event => {
          event.preventDefault()
          setDrag(false)
          if (disabled) return
          if (event.dataTransfer.files.length !== 1) setError('每次请拖入一个音视频文件。')
          else void load(event.dataTransfer.files[0])
        }}>
        <svg width="25" height="25" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 16V3m-5 5 5-5 5 5M4 15v4q0 2 2 2h12q2 0 2-2v-4" />
        </svg>
        <strong>{drag ? '松开即可上传' : '点击选择文件或拖到这里'}</strong>
        <small>单个文件最大 1 GiB</small>
      </button>
    </>}
    {error && <p role="alert" className="auth-error">{error}</p>}
    {!loading && !media && <p>支持 {mediaAccept.replaceAll('.', '').toUpperCase().split(',').join('、')}</p>}
    <p>导入后请在 30 分钟内提交。任务结束或暂停后清理临时文件，转写未完成时需重新选择同一文件才能继续。</p>
    <p>转写时会将音频发送给语音模型，原文与笔记保存在当前账号。</p>
  </section>
}
