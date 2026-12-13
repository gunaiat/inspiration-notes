import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { NoteInput, VideoSource } from './notesApi'
import NoteReader from './NoteReader'
import { activeCue, formatTime, playerUrl, readProgress, savePosition, timedCues } from './videoTimeline'
import { FramePanel, useFrames } from './FramePanel'
import Transcript from './TranscriptPanel'
import './videoReader.css'

interface Props extends NoteInput {
  id: string
  source: VideoSource
  account: string
  frameWarning?: string
  onSource: (updated: VideoSource) => void
  onGenerate: () => void
}

export default function VideoReader({ id, title, content, source, onGenerate, account, onSource, frameWarning }: Props) {
  const frames = useFrames(account, id)
  const shell = useRef<HTMLDivElement>(null)
  const media = useRef<HTMLVideoElement>(null)
  const [rail, setRail] = useState<HTMLDivElement | null>(null)
  const [wide, setWide] = useState(false)
  const [show, setShow] = useState(true)
  const [tab, setTab] = useState<'note' | 'transcript' | 'frames'>('note')
  const transcript = tab === 'transcript'
  const [embed, setEmbed] = useState(false)
  const [position, setPosition] = useState(() => readProgress(id).time)
  const time = useRef(position)
  const [jump, setJump] = useState(0)
  const autoPlay = useRef(false)
  const cues = useMemo(() => timedCues(source.transcript), [source.transcript])
  const current = activeCue(cues, position)
  const embedUrl = playerUrl(source.url, position, jump > 0)

  useLayoutEffect(() => {
    const layout = shell.current!
    const update = () => setWide(layout.clientWidth >= 880)
    const resize = new ResizeObserver(update)
    update()
    resize.observe(layout)
    return () => resize.disconnect()
  }, [])

  useEffect(() => {
    const save = () => savePosition(id, 'time', time.current)
    window.addEventListener('pagehide', save)
    return () => { window.removeEventListener('pagehide', save); save() }
  }, [id])

  const seek = useCallback((seconds: number) => {
    const target = source.duration ? Math.min(seconds, source.duration) : seconds
    setShow(true)
    time.current = target
    setPosition(target)
    setJump((n) => n + 1)
    savePosition(id, 'time', target)
    const player = media.current
    if (player && player.readyState >= 1) {
      player.currentTime = Math.min(target, player.duration)
      void player.play().catch(() => { /* Native controls remain available. */ })
    } else {
      autoPlay.current = true
    }
  }, [id, source.duration])

  function track(player: HTMLVideoElement) {
    if (player.readyState < 1 || !Number.isFinite(player.currentTime)) return
    const next = Math.floor(player.currentTime)
    if (next === time.current) return
    time.current = next
    setPosition(next)
    if (next % 5 === 0 || player.paused) savePosition(id, 'time', next)
  }

  const fallback = embed && embedUrl
  return <div ref={shell} className={'study' + (show && wide ? ' with-rail' : '') + (show ? '' : ' focused')}>
    <div className="study-controls">
      <div className="study-tabs" role="group" aria-label="切换阅读内容">
        <button aria-pressed={tab === 'note'} onClick={() => setTab('note')}>AI 笔记</button>
        <button aria-pressed={transcript} onClick={() => setTab('transcript')}>原文字幕</button>
        <button aria-pressed={tab === 'frames'} onClick={() => setTab('frames')}>关键画面{frames.items.length > 0 && ' ' + frames.items.length}</button>
      </div>
      <button className="text-button" onClick={onGenerate}>{source.transcript ? '换模板生成' : '重新解析'}</button>
      <button className="text-button" aria-expanded={show} onClick={() => {
        autoPlay.current = false
        setJump(0)
        setShow(!show)
      }}>{show ? '隐藏视频' : '显示视频'}</button>
    </div>
    {show && <aside className="study-side" aria-label="视频与章节">
      <div className="study-player">
        {fallback ? <iframe key={jump} src={fallback} title="B 站外链播放器" allowFullScreen
          referrerPolicy="no-referrer" allow="fullscreen; autoplay; picture-in-picture" />
          : <video ref={media} controls playsInline preload="metadata" aria-label="原视频"
            src={'/api/notes/' + encodeURIComponent(id) + '/playback'}
            onLoadedMetadata={(e) => {
              const player = e.currentTarget
              if (time.current > 0 && time.current < player.duration) player.currentTime = time.current
              if (autoPlay.current) void player.play().catch(() => {})
              autoPlay.current = false
            }}
            onTimeUpdate={(e) => track(e.currentTarget)}
            onSeeked={(e) => track(e.currentTarget)}
            onPause={() => savePosition(id, 'time', time.current)}
            onEnded={() => { time.current = 0; setPosition(0); savePosition(id, 'time', 0) }}
            onError={() => setEmbed(true)} />}
      </div>
      <div className="player-info">
        <a target="_blank" rel="noreferrer noopener" href={source.url} title={source.title}>B 站原视频 ↗</a>
        {!fallback && <button className="capture-now" disabled={!!frames.pending || frames.items.length >= 36}
          onClick={() => { void frames.capture(media.current) }}>
          <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
            <path d="M3 6h4l2-3h6l2 3h4a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1Z" />
            <circle cx="12" cy="13" r="4" />
          </svg>{frames.pending === '保存截图' ? '保存中' : '截图'}
        </button>}
        {fallback && !wide && <span>官方播放器 · 进度不同步</span>}
        {fallback ? <button className="text-button" onClick={() => setEmbed(false)}>重试同步播放</button>
          : <span>{formatTime(position)}{source.duration > 0 && ' / ' + formatTime(source.duration)}</span>}
      </div>
      {tab !== 'frames' && (frames.notice || frames.error) && <button className="frame-result" onClick={() => setTab('frames')}>
        {frames.notice || frames.error} ›</button>}
      {fallback ? <p className="study-caption">已切换到官方播放器。可点击时间戳跳转，播放进度无法实时同步。</p>
        : current >= 0 && <p className="study-caption">{cues[current].text}</p>}
      {wide && <div ref={setRail} className="study-outline" hidden={tab !== 'note'} />}
    </aside>}
    <div className="study-body">
      <div className="note-scroll" hidden={tab !== 'note'}>
        {frameWarning && frames.loaded && !frames.items.length && <button className="frame-warning"
          onClick={() => setTab('frames')}>{frameWarning} ›</button>}
        {frames.loaded ? <NoteReader noteId={id} title={title} content={content} source={source.url} rail={rail} frames={frames.items}
          time={show ? position : undefined} seek={seek} /> : <p className="notes-empty" role="status">正在打开笔记…</p>}
      </div>
      {tab === 'frames' && <FramePanel id={id} frames={frames} seek={seek} />}
      {transcript && (cues.length
        ? <Transcript account={account} id={id} onSource={onSource} source={source} cues={cues} current={current} seek={seek} />
        : <div className="source-missing"><h3>这篇旧笔记没有保存原文</h3>
          <p>可重新解析原视频并生成一篇带字幕的笔记。原笔记会保留，转写和生成可能产生费用。</p>
          <button className="note-primary" onClick={onGenerate}>前往工作台</button>
        </div>)}
    </div>
  </div>
}
