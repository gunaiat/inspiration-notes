import { lazy, Suspense, useMemo, useState } from 'react'
import type { Note, NoteInput, VideoSource } from './notesApi'
import type { Passage } from './knowledgeApi'
import NoteReader from './NoteReader'
import type { ReaderMarks } from './AnnotationTools'
import NoteQuality from './NoteQuality'
import Transcript from './TranscriptPanel'
import { isLocalMedia, platformName, videoUrl } from './videoLink'
import { timedCues } from './videoTimeline'
import { selectionLabel } from './videoSelection'
import './videoReader.css'

const MindMap = lazy(() => import('./MindMap'))
const RelatedNotes = lazy(() => import('./RelatedNotes'))

interface Props {
  note: Note
  draft?: NoteInput
  marks?: ReaderMarks
  source: VideoSource | null
  account: string
  start?: Passage | 'related'
  onFollow: (note: Note, passage?: Passage) => void
  onPending: (busy: boolean) => void
  blocked: boolean
  onSource: (updated: VideoSource) => void
  onReview: () => void
  onMapBusy: (busy: boolean) => void
  onLocate: (range: { start: number; end: number }) => void
  onGenerate: (source: VideoSource) => void
}

export default function ReadingPane({ note, draft, source, onGenerate, account, onSource, blocked, onLocate, marks,
  onReview, onMapBusy, start, onFollow, onPending }: Props) {
  const { id, model } = note
  const { title, content } = draft ?? note
  const [passage, setPassage] = useState(start !== 'related' && start?.note_id === id ? start : undefined)
  const [tab, setTab] = useState<'note' | 'transcript' | 'map' | 'related'>(
    start === 'related' ? 'related' : source && passage?.kind === 'transcript' ? 'transcript' : 'note')
  const [sections, setSections] = useState<Array<{ title: string; level: number }>>([])
  const [mapTarget, setMapTarget] = useState<{ index: number }>()
  const [mapOpened, setMapOpened] = useState(false)
  const cues = useMemo(() => timedCues(source?.transcript ?? ''), [source?.transcript])
  const selection = selectionLabel(source?.selection)
  const local = !!source && isLocalMedia(source.url)
  const part = source && selection && cues.length > 0 && videoUrl(source.url, cues[0].seconds)
  const url = part || videoUrl(source?.url)

  return <div className="study">
    <div className="study-controls">
      <div className="study-tabs" role="group" aria-label="切换阅读内容" inert={tab === 'related' && blocked}>
        <button aria-pressed={tab === 'note'} onClick={() => setTab('note')}>{source ? 'AI 笔记' : '笔记正文'}</button>
        {source && <button aria-pressed={tab === 'transcript'} onClick={() => setTab('transcript')}>原文字幕</button>}
        <button aria-pressed={tab === 'map'} disabled={!!draft} title={draft ? '保存后可查看思维导图' : '根据笔记目录生成导图'}
          onClick={() => { setMapOpened(true); setTab('map') }}>思维导图</button>
        <button aria-pressed={tab === 'related'} disabled={!!draft} title={draft ? '保存后可查看相关笔记' : '查看推荐和双向关联'}
          onClick={() => setTab('related')}>相关笔记</button>
      </div>
      {source && <>
      {local && <span className="study-file" title={source.title}>本地文件{selection && ' · ' + selection}</span>}
      {source.provenance?.material && <span className="study-file" title={source.title + '（标题和作者来自导入信息，仅供参考）'}>
        {source.provenance.author && source.provenance.author + ' · '}
        {source.provenance.material === 'subtitle' ? '补充字幕' : '补充音视频'}
      </span>}
      {url && <a href={url} target="_blank" rel="noreferrer noopener" title={selection || source.title}>
        {part ? '视频片段 · ' + selection.split('、')[0] + (selection.includes('、') ? ' 等' : '') : platformName(source.url) + '原视频'} ↗</a>}
      <NoteQuality source={source} content={content} onLocate={onLocate} blocked={blocked} />
      {source.transcript && <button className="study-review-trigger" disabled={blocked || !!draft || !content.trim()}
        title={draft ? '请先保存修改，再对照原文核对笔记' : '对照原文查看修订建议'} onClick={onReview}>
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true">
          <path d="M10 3 12.3 9.7 19 12l-6.7 2.3L10 21l-2.3-6.7L1 12l6.7-2.3L10 3ZM20 1v6m-3-3h6" />
        </svg>AI 查漏补缺</button>}
      <button className="text-button" disabled={blocked} onClick={() => onGenerate(source)}>{source.transcript ? '换模板生成' : local ? '重新导入' : '重新解析'}</button>
      </>}
    </div>
    <div className="note-scroll" hidden={tab !== 'note'}>
      {!source && passage?.kind === 'transcript' && <p className="note-message" role="status">这篇笔记的字幕已不可用。</p>}
      <NoteReader noteId={id} title={title} content={content} model={model} source={source?.url} marks={marks}
        passage={passage?.kind === 'note' ? passage : undefined} onOutline={setSections} mapTarget={mapTarget} />
    </div>
    {tab === 'related' && <Suspense fallback={<p className="notes-empty" role="status">正在打开相关笔记…</p>}>
      <RelatedNotes note={note} account={account} blocked={blocked} onFollow={onFollow} onPending={onPending}
        onLocate={hit => { setPassage(hit); setTab(source && hit.kind === 'transcript' ? 'transcript' : 'note') }} />
    </Suspense>}
    {mapOpened && <div className="study-map-host" hidden={tab !== 'map'}>
      <Suspense fallback={<p className="notes-empty" role="status">正在绘制导图…</p>}>
        <MindMap key={id + ':' + note.updated_at} account={account} note={note} sections={sections}
          onBusy={onMapBusy} onJump={index => { setTab('note'); setMapTarget({ index }) }} />
      </Suspense>
    </div>}
    {tab === 'transcript' && source && (cues.length
      ? <Transcript account={account} id={id} title={title} onSource={onSource} source={source} cues={cues}
          passage={passage?.kind === 'transcript' ? passage : undefined} />
      : <div className="source-missing"><h3>这篇旧笔记没有保存原文</h3>
        <p>{local ? '请重新导入原文件。' : '可重新解析原视频并生成一篇带字幕的笔记。'}原笔记会保留，转写和生成可能产生费用。</p>
        <button className="note-primary" disabled={blocked} onClick={() => onGenerate(source)}>前往工作台</button>
      </div>)}
  </div>
}
