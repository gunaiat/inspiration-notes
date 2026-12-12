import { useEffect, useRef, useState } from 'react'
import type { NoteInput } from './notesApi'
import { applyTemplate, builtInTemplates, templateOptions, type NoteTemplate } from './noteTemplates'
import { templatesApi } from './templatesApi'
import { formatTranscript, readTranscriptFile, videoSource } from './transcript'
import type { Transcript } from './transcript'
import './transcriptTemplates.css'

interface ImportProps {
  accountEmail: string
  sourceUrl?: string
  onCancel: () => void
  onImport: (draft: NoteInput) => void
}

const previewLimit = 3000
const contentLimit = 1_000_000

export default function TranscriptImport({ accountEmail, sourceUrl, onCancel, onImport }: ImportProps) {
  const dialog = useRef<HTMLDialogElement>(null)
  const picker = useRef<HTMLInputElement>(null)
  const [selected, setSelected] = useState<{ name: string; transcript: Transcript } | null>(null)
  const [timestamps, setTimestamps] = useState(true)
  const [templateId, setTemplateId] = useState('')
  const [catalog, setCatalog] = useState<{ templates: NoteTemplate[]; message?: string }>({
    templates: [], message: '正在加载我的模板…',
  })
  const [reading, setReading] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    templatesApi.list(accountEmail, controller.signal).then((templates) => {
      if (!controller.signal.aborted) setCatalog({ templates })
    }).catch((err: unknown) => {
      if (!controller.signal.aborted) {
        const reason = err instanceof Error ? err.message : '请稍后重试。'
        setCatalog({ templates: [], message: '个人模板加载失败。' + reason })
      }
    })
    return () => controller.abort()
  }, [accountEmail])

  const chooseFile = async (files: FileList | null) => {
    if (reading || !files?.length) return
    setSelected(null)
    setError('')
    if (files.length !== 1) {
      setError('每次只能导入一个文件，请重新选择。')
      return
    }
    const file = files[0]
    setReading(true)
    try {
      const transcript = await readTranscriptFile(file)
      setSelected({ name: file.name, transcript })
      setTimestamps(true)
    } catch (err) {
      setError(err instanceof Error ? err.message : '无法读取文件，请重新选择。')
    } finally {
      setReading(false)
    }
  }

  const source = sourceUrl && videoSource(sourceUrl)
  const template = [...builtInTemplates, ...catalog.templates].find((item) => item.id === templateId)
  const original = selected ? formatTranscript(selected.transcript, timestamps) : ''
  const body = template ? applyTemplate(template, original) : original
  const content = source ? '视频来源：<' + source + '>\n\n' + body : body
  const tooLong = content.length > contentLimit

  const openDraft = () => {
    if (!selected || tooLong) return
    const name = selected.name.replace(/\.[^.]+$/, '').trim() || '未命名笔记'
    const title = name.slice(0, 200).replace(/[\uD800-\uDBFF]$/, '')
    onImport({ title, content })
  }

  return (
    <dialog ref={dialog} className="transcript-dialog" aria-labelledby="import-title" onCancel={onCancel}>
      <div className="import-heading">
        <h2 id="import-title">导入字幕或文稿</h2>
        <button type="button" className="import-close" onClick={onCancel} aria-label="关闭导入窗口">×</button>
      </div>
      <p className="import-help">文件只在浏览器中读取。打开草稿后，你可以编辑并保存笔记。</p>
      {source && !selected && <p className="import-source">将附上视频来源　{source}</p>}
      <input
        ref={picker} type="file" accept=".srt,.vtt,.txt" hidden
        onChange={(event) => {
          void chooseFile(event.currentTarget.files)
          event.currentTarget.value = ''
        }}
      />
      <button
        type="button"
        className={['import-picker', selected && 'has-file', dragging && 'dragging'].filter(Boolean).join(' ')}
        onClick={() => picker.current?.click()}
        onDragOver={(event) => { event.preventDefault(); setDragging(true) }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault()
          setDragging(false)
          void chooseFile(event.dataTransfer.files)
        }}
        disabled={reading}
      >
        <svg width="25" height="25" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M6 3h8l4 4v14H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1ZM14 3v5h4M8.5 12H15M8.5 16H13" />
        </svg>
        <strong>{reading ? '正在读取文件…' : selected ? selected.name : '选择文件或拖放到这里'}</strong>
        <span>{selected ? '更换文件' : 'SRT、VTT、TXT · UTF-8 编码 · 最大 4 MB'}</span>
      </button>
      {error && <p className="note-message note-error" role="alert">{error}</p>}
      {catalog.message && <p className="import-help" role="status">{catalog.message}</p>}
      {selected && <>
        <label className="import-template">
          笔记模板
          <select value={templateId} onChange={(event) => setTemplateId(event.target.value)}>
            <option value="">不使用模板</option>
            <optgroup label="内置模板">
              {builtInTemplates.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </optgroup>
            {catalog.templates.length > 0 && <optgroup label="我的模板">
              {templateOptions(catalog.templates).map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
            </optgroup>}
          </select>
        </label>
        <div className="import-options">
          <h3>正文预览 <span>{content.length.toLocaleString('zh-CN')} 字符</span></h3>
          {selected.transcript.format !== 'txt' && (
            <label><input type="checkbox" checked={timestamps} onChange={(event) => setTimestamps(event.target.checked)} />保留时间戳</label>
          )}
        </div>
        <pre className="import-preview" tabIndex={0}>{content.slice(0, previewLimit)}</pre>
        {tooLong
          ? <p className="note-message note-error" role="alert">正文超过 1,000,000 个字符，请分段导入或精简内容。</p>
          : content.length > previewLimit && <p className="import-help">仅预览前 3,000 个字符，草稿会包含完整正文。</p>}
      </>}
      <div className="import-actions">
        <button type="button" className="note-secondary" onClick={onCancel}>取消</button>
        <button type="button" className="note-primary" onClick={openDraft} disabled={!selected || tooLong}>打开笔记草稿</button>
      </div>
    </dialog>
  )
}
