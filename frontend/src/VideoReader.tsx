import { useMemo, useState } from 'react'
import type { Note, VideoSource } from './notesApi'
import NoteReader from './NoteReader'
import type { ReaderMarks } from './AnnotationTools'
import NoteQuality from './NoteQuality'
import Transcript from './TranscriptPanel'
import { isLocalMedia, platformName, videoUrl } from './videoLink'
import { timedCues } from './videoTimeline'
import { selectionLabel } from './videoSelection'
import './videoReader.css'

interface Props extends Pick<Note, 'id' | 'title' | 'content' | 'model'> {
  marks?: ReaderMarks
  source: VideoSource
  account: string
  blocked: boolean
  onSource: (updated: VideoSource) => void
  onLocate: (range: { start: number; end: number }) => void
  onGenerate: () => void
}

export default function VideoReader({ id, title, content, model, source, onGenerate, account, onSource, blocked, onLocate, marks }: Props) {
  const [transcript, setTranscript] = useState(false)
  const cues = useMemo(() => timedCues(source.transcript), [source.transcript])
  const selection = selectionLabel(source.selection)
  const local = isLocalMedia(source.url)
  const part = selection && cues.length > 0 && videoUrl(source.url, cues[0].seconds)
  const url = part || videoUrl(source.url)

  return <div className="study">
    <div className="study-controls">
      <div className="study-tabs" role="group" aria-label="切换阅读内容">
        <button aria-pressed={!transcript} onClick={() => setTranscript(false)}>AI 笔记</button>
        <button aria-pressed={transcript} onClick={() => setTranscript(true)}>原文字幕</button>
      </div>
      {local && <span className="study-file" title={source.title}>本地文件{selection && ' · ' + selection}</span>}
      {source.provenance?.material && <span className="study-file" title={source.title + '（标题和作者来自导入信息，仅供参考）'}>
        {source.provenance.author && source.provenance.author + ' · '}
        {source.provenance.material === 'subtitle' ? '补充字幕' : '补充音视频'}
      </span>}
      {url && <a href={url} target="_blank" rel="noreferrer noopener" title={selection || source.title}>
        {part ? '视频片段 · ' + selection.split('、')[0] + (selection.includes('、') ? ' 等' : '') : platformName(source.url) + '原视频'} ↗</a>}
      <NoteQuality source={source} content={content} onLocate={onLocate} blocked={blocked} />
      <button className="text-button" disabled={blocked} onClick={onGenerate}>{source.transcript ? '换模板生成' : local ? '重新导入' : '重新解析'}</button>
    </div>
    <div className="note-scroll" hidden={transcript}>
      <NoteReader noteId={id} title={title} content={content} model={model} source={source.url} marks={marks} />
    </div>
    {transcript && (cues.length
      ? <Transcript account={account} id={id} onSource={onSource} source={source} cues={cues} />
      : <div className="source-missing"><h3>这篇旧笔记没有保存原文</h3>
        <p>{local ? '请重新导入原文件。' : '可重新解析原视频并生成一篇带字幕的笔记。'}原笔记会保留，转写和生成可能产生费用。</p>
        <button className="note-primary" disabled={blocked} onClick={onGenerate}>前往工作台</button>
      </div>)}
  </div>
}
