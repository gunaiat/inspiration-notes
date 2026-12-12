import { useEffect, useRef, useState } from 'react'
import AiNoteDialog from './AiNoteDialog'
import { fileTitle, withSource } from './aiDraft'
import { formatFileSize } from './fileLibrary'
import { filesApi, type LibraryFile } from './filesApi'
import type { NoteInput } from './notesApi'
import { applyTemplate, builtInTemplates, templateOptions, type NoteTemplate } from './noteTemplates'
import { templatesApi } from './templatesApi'
import { formatTranscript, readTranscriptFile, videoSource } from './transcript'
import type { Transcript } from './transcript'
import './importLibrary.css'
import './transcriptTemplates.css'

interface ImportProps {
  accountEmail: string
  isAdmin: boolean
  sourceUrl?: string
  initialFile?: File
  onCancel: () => void
  onImport: (draft: NoteInput) => void
}

const previewLimit = 3000
const contentLimit = 1_000_000

export default function TranscriptImport({ accountEmail, isAdmin, sourceUrl, initialFile, onCancel, onImport }: ImportProps) {
  const dialog = useRef<HTMLDialogElement>(null)
  const picker = useRef<HTMLInputElement>(null)
  const [selected, setSelected] = useState<{ name: string; transcript: Transcript } | null>(null)
  const [timestamps, setTimestamps] = useState(true)
  const [templateId, setTemplateId] = useState('')
  const [catalog, setCatalog] = useState<{ templates: NoteTemplate[]; message?: string }>({
    templates: [], message: '正在加载我的模板…',
  })
  const [pendingFile, setPendingFile] = useState<File | LibraryFile | undefined>(initialFile)
  const [showLibrary, setShowLibrary] = useState(false)
  const [showAi, setShowAi] = useState(false)
  const [instructions, setInstructions] = useState('')
  const [files, setFiles] = useState<LibraryFile[] | null>(null)
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (showAi) return
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [showAi])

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

  useEffect(() => {
    if (!showLibrary) return
    const controller = new AbortController()
    filesApi.list(accountEmail, controller.signal).then(({ items }) => {
      if (!controller.signal.aborted) setFiles(items)
    }).catch((err: unknown) => {
      if (controller.signal.aborted) return
      setShowLibrary(false)
      setError(err instanceof Error ? err.message : '无法加载文件库，请重试。')
    })
    return () => controller.abort()
  }, [accountEmail, showLibrary])

  useEffect(() => {
    if (!pendingFile) return
    const controller = new AbortController()
    const { signal } = controller
    const read = async () => {
      const file = 'id' in pendingFile ? await filesApi.read(accountEmail, pendingFile, signal) : pendingFile
      if (signal.aborted) return
      const transcript = await readTranscriptFile(file)
      if (signal.aborted) return
      setSelected({ name: file.name, transcript })
      setTimestamps(true)
    }
    read().catch((err: unknown) => {
      if (!signal.aborted) setError(err instanceof Error ? err.message : '无法读取文件，请重新选择。')
    }).finally(() => {
      if (!signal.aborted) setPendingFile(undefined)
    })
    return () => controller.abort()
  }, [accountEmail, pendingFile])

  const chooseFile = (file: File | LibraryFile | undefined) => {
    setShowLibrary(false)
    setInstructions('')
    setSelected(null)
    setError(file ? '' : '每次只能导入一个文件，请重新选择。')
    setPendingFile(file)
  }

  const chooseLocal = (items: FileList | null) => {
    if (items?.length) chooseFile(items.length === 1 ? items[0] : undefined)
  }

  const toggleLibrary = () => {
    setPendingFile(undefined)
    setError('')
    setFiles(null)
    setShowLibrary(!showLibrary)
  }

  const source = sourceUrl && videoSource(sourceUrl)
  const template = [...builtInTemplates, ...catalog.templates].find((item) => item.id === templateId)
  const original = selected ? formatTranscript(selected.transcript, timestamps) : ''
  const body = template ? applyTemplate(template, original) : original
  const content = withSource(body, source)
  const tooLong = content.length > contentLimit

  const openDraft = () => {
    if (showLibrary || !selected || tooLong) return
    onImport({ title: fileTitle(selected.name), content })
  }

  if (showAi && selected) return <AiNoteDialog
    accountEmail={accountEmail}
    isAdmin={isAdmin}
    filename={selected.name}
    text={original}
    template={template}
    source={source}
    instructions={instructions}
    onInstructionsChange={setInstructions}
    onBack={() => setShowAi(false)}
    onImport={onImport}
  />

  return (
    <dialog ref={dialog} className="transcript-dialog" aria-labelledby="import-title" onCancel={onCancel}>
      <div className="import-heading">
        <h2 id="import-title">导入字幕或文稿</h2>
        <button type="button" className="import-close" onClick={onCancel} aria-label="关闭导入窗口">×</button>
      </div>
      <p className="import-help">本地文件在浏览器中解析。你可以直接打开草稿，或查看 AI 整理选项后再决定是否发送原文。</p>
      {source && !selected && <p className="import-source">将附上视频来源　{source}</p>}
      <input
        ref={picker} type="file" accept=".srt,.vtt,.txt" hidden
        onChange={(event) => {
          chooseLocal(event.currentTarget.files)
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
          chooseLocal(event.dataTransfer.files)
        }}
      >
        <svg width="25" height="25" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M6 3h8l4 4v14H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1ZM14 3v5h4M8.5 12H15M8.5 16H13" />
        </svg>
        <strong>{pendingFile ? '正在读取文件…' : selected ? selected.name : '选择文件或拖放到这里'}</strong>
        <span>{selected || pendingFile ? '更换本地文件' : 'SRT、VTT、TXT · UTF-8 编码 · 最大 4 MB'}</span>
      </button>
      <button type="button" className="note-secondary import-library-toggle" aria-expanded={showLibrary} onClick={toggleLibrary}>
        <svg width="17" height="17" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" aria-hidden="true">
          <path d="M3 6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 10h18" />
        </svg>
        {showLibrary ? '收起文件库' : '从文件库选择'}
      </button>
      {showLibrary && (files === null
        ? <p className="import-help" role="status">正在加载文件库…</p>
        : files.length === 0
          ? <p className="import-help" role="status">文件库还没有文件。可在此选择本地文件，或前往文件库上传。</p>
          : <ul className="import-library-list" aria-label="文件库">
              {files.map((file) => <li key={file.id}>
                <button type="button" onClick={() => chooseFile(file)}>
                  <strong>{file.name}</strong>
                  <span>{formatFileSize(file.size)} · {new Date(file.created_at).toLocaleString('zh-CN')}</span>
                </button>
              </li>)}
            </ul>)}
      {error && <p className="note-message note-error" role="alert">{error}</p>}
      {catalog.message && <p className="import-help" role="status">{catalog.message}</p>}
      {!showLibrary && selected && <>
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
        {!showLibrary && selected && <button type="button" disabled={tooLong} className="note-secondary ai-entry" onClick={() => setShowAi(true)}>
          <span aria-hidden="true">✳</span> AI 整理
        </button>}
        <button type="button" className="note-primary" onClick={openDraft} disabled={showLibrary || !selected || tooLong}>打开笔记草稿</button>
      </div>
    </dialog>
  )
}
