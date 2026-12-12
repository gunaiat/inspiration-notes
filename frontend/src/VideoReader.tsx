import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { NoteInput, VideoSource } from './notesApi'
import NoteReader from './NoteReader'
import { activeCue, formatTime, playerUrl, readProgress, savePosition, timedCues, type Cue } from './videoTimeline'
import './videoReader.css'

interface Props extends NoteInput {
  id: string
  source: VideoSource
  onGenerate: () => void
}

// Keep the original text in plain text nodes, including when a subtitle contains markup.
const CueList = memo(function CueList({ cues, seek }: { cues: Cue[]; seek: (time: number) => void }) {
  return <ol>{cues.map((cue, index) => <li key={index}>
    <button onClick={() => seek(cue.seconds)}><time>{formatTime(cue.seconds)}</time><span>{cue.text}</span></button>
  </li>)}</ol>
})

function Transcript({ source, cues, current, seek }: {
  source: VideoSource; cues: Cue[]; current: number; seek: (time: number) => void
}) {
  const panel = useRef<HTMLDivElement>(null)
  const [follow, setFollow] = useState(true)
  useLayoutEffect(() => {
    const container = panel.current!
    const item = container.querySelector('ol')?.children[current]?.querySelector('button')
    if (!item) return
    item.setAttribute('aria-current', 'time')
    if (follow) {
      const top = item.getBoundingClientRect().top - container.getBoundingClientRect().top
      if (top < 0 || top + item.offsetHeight > container.clientHeight) {
        container.scrollTop += top - container.clientHeight / 3
      }
    }
    return () => item.removeAttribute('aria-current')
  }, [current, follow])
  return <section className="source-text" aria-label="视频原文">
    <header>
      <span>{source.kind === 'asr' ? '音频转写 · 时间为分段起点' : '公开字幕'} · {cues.length} 段</span>
      <label><input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />跟随播放</label>
    </header>
    <div ref={panel} onWheel={() => setFollow(false)} onTouchMove={() => setFollow(false)}>
      <CueList cues={cues} seek={seek} />
    </div>
  </section>
}

export default function VideoReader({ id, title, content, source, onGenerate }: Props) {
  const shell = useRef<HTMLDivElement>(null)
  const media = useRef<HTMLVideoElement>(null)
  const [rail, setRail] = useState<HTMLDivElement | null>(null)
  const [wide, setWide] = useState(false)
  const [show, setShow] = useState(true)
  const [transcript, setTranscript] = useState(false)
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
        <button aria-pressed={!transcript} onClick={() => setTranscript(false)}>AI 笔记</button>
        <button aria-pressed={transcript} onClick={() => setTranscript(true)}>原文字幕</button>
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
        {fallback && !wide && <span>官方播放器 · 进度不同步</span>}
        {fallback ? <button className="text-button" onClick={() => setEmbed(false)}>重试同步播放</button>
          : <span>{formatTime(position)}{source.duration > 0 && ' / ' + formatTime(source.duration)}</span>}
      </div>
      {fallback ? <p className="study-caption">已切换到官方播放器。可点击时间戳跳转，播放进度无法实时同步。</p>
        : current >= 0 && <p className="study-caption">{cues[current].text}</p>}
      {wide && <div ref={setRail} className="study-outline" hidden={transcript} />}
    </aside>}
    <div className="study-body">
      <div className="note-scroll" hidden={transcript}>
        <NoteReader noteId={id} title={title} content={content} source={source.url} rail={rail}
          time={show ? position : undefined} seek={seek} />
      </div>
      {transcript && (cues.length
        ? <Transcript source={source} cues={cues} current={current} seek={seek} />
        : <div className="source-missing"><h3>这篇旧笔记没有保存原文</h3>
          <p>可重新解析原视频并生成一篇带字幕的笔记。原笔记会保留，转写和生成可能产生费用。</p>
          <button className="note-primary" onClick={onGenerate}>前往工作台</button>
        </div>)}
    </div>
  </div>
}
