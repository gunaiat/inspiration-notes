import { useEffect, useRef, useState } from 'react'
import { strToU8 } from 'fflate'
import { annotationsApi } from './annotationsApi'
import { notesApi, type Note, type NoteInput } from './notesApi'
import { organizationApi, type Selected } from './organizationApi'
import { bundle, embeddedSource, filename, htmlDocument, htmlPage, markdown, prepareDocument,
  type ExportNote, type ExportOptions } from './exportDocument'
import { wordDocument } from './exportWord'
import './export.css'

const formats = {
  md: { label: 'Markdown', badge: 'MD', hint: '保留原始排版标记，方便迁移和编辑。', mime: 'text/markdown;charset=utf-8' },
  docx: { label: 'Word', badge: 'DOC', hint: '生成可编辑的 .docx 文档，保留标题、表格和代码块。', mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' },
  html: { label: 'HTML', badge: '</>', hint: '导出独立网页，双击即可在浏览器中离线阅读。', mime: 'text/html;charset=utf-8' },
  pdf: { label: 'PDF', badge: 'PDF', hint: '预览后，在系统打印窗口选择「另存为 PDF」。', mime: 'application/pdf' },
}
type Format = keyof typeof formats
type Entry = Note | NoteInput
interface Props {
  account: string
  notes: Entry[]
  selected?: Selected[]
  batch?: boolean
  onClose: () => void
}
const labels = { cover: '封面', toc: '目录', source: '来源链接', transcript: '原文字幕', annotations: '个人批注' }

function download(name: string, blob: Blob) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = name
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(link.href), 30_000)
}

async function enrich(account: string, note: Entry, options: ExportOptions, signal: AbortSignal) {
  const result: ExportNote = { title: note.title, content: note.content }
  if ('id' in note) {
    if (options.transcript || (options.source && !embeddedSource(note.content))) {
      const source = await notesApi.source(account, note.id, signal)
      if (options.source) result.url = source?.url
      if (options.transcript) result.transcript = source?.transcript
    }
    if (options.annotations) result.annotations = await annotationsApi.read(account, note.id, signal)
  }
  return result
}

export default function ExportDialog({ account, notes, batch, selected, onClose }: Props) {
  const modal = useRef<HTMLDialogElement>(null)
  const frame = useRef<HTMLIFrameElement>(null)
  const request = useRef<AbortController | null>(null)
  const [format, setFormat] = useState<Format>('md')
  const [preview, setPreview] = useState('')
  const [ready, setReady] = useState(false)
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const saved = notes.some(note => 'id' in note)
  const linked = notes.some(note => !!embeddedSource(note.content))
  const [options, setOptions] = useState<ExportOptions>({
    cover: false, toc: false, source: linked, annotations: false, transcript: false,
  })
  const zip = batch || notes.length > 1
  const paper = format === 'pdf'
  const archive = '灵感笔记-' + notes.length + '篇.zip'
  const title = zip ? '已选 ' + notes.length + ' 篇笔记' : notes[0]?.title.trim() || '未命名笔记'
  const caption = paper ? '预览 PDF' : zip ? '导出 ZIP' : '导出 ' + formats[format].label

  useEffect(() => {
    const el = modal.current!
    el.showModal()
    return () => {
      request.current?.abort()
      el.close()
    }
  }, [])
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview) }, [preview])

  async function submit() {
    if (!notes.length || request.current) return
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    setProgress('准备导出…')
    setError('')
    try {
      // Keep the original server-side, revision-checked ZIP for unmodified Markdown.
      if (zip && selected && format === 'md' && !options.cover && !options.toc &&
          options.source === linked && !options.annotations && !options.transcript) {
        const blob = await organizationApi.export(account, selected)
        signal.throwIfAborted()
        download(archive, blob)
        onClose()
        return
      }
      const files = []
      const pages: ReturnType<typeof htmlPage>[] = []
      for (const note of notes) {
        if (zip) {
          setProgress('正在整理 ' + (files.length + pages.length + 1) + ' / ' + notes.length)
          await new Promise(resolve => setTimeout(resolve, 0))
          signal.throwIfAborted()
        }
        const input = await enrich(account, note, options, signal)
        signal.throwIfAborted()
        if (format === 'pdf') {
          // Keep rendered pages only, so the previous Markdown tree can be collected.
          pages.push(htmlPage(prepareDocument(input, options), pages.length))
        } else {
          const data = format === 'md' ? markdown(input, options) : format === 'docx'
            ? wordDocument(prepareDocument(input, options))
            : strToU8(htmlDocument([htmlPage(prepareDocument(input, options))]))
          files.push({ name: filename(note.title) + '.' + format, data })
        }
      }
      if (paper) {
        setReady(false)
        setPreview(URL.createObjectURL(new Blob([htmlDocument(pages)], { type: formats.html.mime })))
      } else {
        const bytes = zip ? bundle(files) : files[0].data
        download(zip ? archive : files[0].name, new Blob([bytes.slice().buffer], {
          type: zip ? 'application/zip' : formats[format].mime,
        }))
        onClose()
      }
    } catch (err) {
      if (!signal.aborted) setError(err instanceof Error ? err.message : '导出失败，请重试。')
    } finally {
      request.current = null
      if (!signal.aborted) setProgress('')
    }
  }

  function print() {
    const sheet = frame.current?.contentWindow
    if (!ready || !sheet) return
    try {
      sheet.focus()
      sheet.print()
    } catch {
      setError('当前浏览器无法打印，请下载 HTML 后在浏览器中打开并打印。')
    }
  }

  return <dialog className="export-dialog" data-preview={!!preview} ref={modal} aria-label="导出笔记"
    onKeyDown={e => { if (e.key === 'Escape') e.stopPropagation() }}
    onCancel={e => { e.preventDefault(); onClose() }}>
    <header>
      <div>
        <h2>{preview ? '打印预览' : zip ? '批量导出' : '导出笔记'}</h2>
        <p title={title}>{title}</p>
      </div>
      <button type="button" aria-label="关闭导出" onClick={onClose}>×</button>
    </header>
    {preview ? <>
      <iframe ref={frame} src={preview} title="PDF 内容预览" sandbox="allow-same-origin allow-modals"
        onLoad={() => setReady(true)} />
      <p className="export-help">选择「另存为 PDF」，使用 A4 纸张。若页码未显示，可在打印设置中开启「页眉和页脚」。
        <a href={preview} download={filename(title) + '.html'}>下载 HTML 备用</a></p>
    </> : <fieldset disabled={!!progress}>
      <legend>文件格式</legend>
      <div className="export-formats">
        {(Object.keys(formats) as Format[]).map(key =>
          <button key={key} type="button" aria-pressed={key === format} aria-label={formats[key].label}
            data-format={key} onClick={() => { setFormat(key); setError('') }}>
            <span aria-hidden="true">{formats[key].badge}</span>
            {formats[key].label}
          </button>)}
      </div>
      <p className="export-help">{formats[format].hint}</p>
      <h3>导出内容</h3>
      <div className="export-options">
        {(Object.keys(labels) as (keyof ExportOptions)[]).map(key => {
          const disabled = key === 'source' ? !linked && !saved :
            (key === 'annotations' || key === 'transcript') && !saved
          return <label key={key} title={disabled ? '当前笔记没有可导出的关联内容' : undefined}>
            <input type="checkbox" disabled={disabled} checked={options[key]}
              onChange={() => setOptions(o => ({ ...o, [key]: !o[key] }))} />
            {labels[key]}
          </label>
        })}
      </div>
      <p className="export-help">{options.annotations ? '批注将连同摘录一起附在文末。' : ''}
        {options.transcript || options.annotations ? '仅附加已保存的内容，缺少的项目会跳过。' : '正文始终保留，原文和批注需手动勾选。'}</p>
    </fieldset>}
    {error && <p className="note-message note-error" role="alert">{error}</p>}
    <footer>
      <small role="status">{progress || (paper ? zip ? '合并为一份 PDF' : 'A4 · 含页码'
        : zip ? notes.length + ' 个 .' + format + ' 文件 · ZIP' : '.' + format + ' 文件')}</small>
      {preview ? <>
        <button type="button" className="note-secondary" onClick={() => { setPreview(''); setError('') }}>上一步</button>
        <button type="button" className="note-primary" disabled={!ready} onClick={print}>打印 / 保存 PDF</button>
      </> : <>
        <button type="button" className="note-secondary" onClick={onClose}>取消</button>
        <button type="button" className="note-primary" disabled={!!progress || !notes.length}
          onClick={() => void submit()}>{progress ? '导出中…' : caption}</button>
      </>}
    </footer>
  </dialog>
}
