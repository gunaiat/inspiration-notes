import { useEffect, useRef, useState } from 'react'
import FileActionDialog, { type FileAction } from './FileActionDialog'
import { filesApi, type LibraryFile } from './filesApi'
import { formatFileSize, splitFileName } from './fileLibrary'
import './files.css'

interface FilesPageProps {
  accountEmail: string
  onBlockChange: (dirty: boolean, busy: boolean) => void
  onImport: (file: File) => void
}

const message = (error: unknown) => error instanceof Error ? error.message : '文件操作失败，请重试。'
const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'medium' })

function download(file: File) {
  const link = document.createElement('a')
  link.href = URL.createObjectURL(file)
  link.download = file.name
  link.click()
  // Keep the URL valid until the browser has started the download.
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}

export default function FilesPage({ accountEmail, onBlockChange, onImport }: FilesPageProps) {
  const picker = useRef<HTMLInputElement>(null)
  const [files, setFiles] = useState<LibraryFile[] | null>(null)
  const [limitMB, setLimitMB] = useState(4)
  const [query, setQuery] = useState('')
  const [format, setFormat] = useState('')
  const [loading, setLoading] = useState(true)
  const [loadVersion, setLoadVersion] = useState(0)
  const [reading, setReading] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [action, setAction] = useState<FileAction | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const busy = loading || reading

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    setNotice('')
    filesApi.list(accountEmail, controller.signal)
      .then(({ items, limitMB }) => {
        if (controller.signal.aborted) return
        setFiles(items)
        setLimitMB(limitMB)
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setFiles(null)
          setError(message(err))
        }
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [accountEmail, loadVersion])

  useEffect(() => {
    onBlockChange(false, reading)
    return () => onBlockChange(false, false)
  }, [reading, onBlockChange])

  function choose(selected: FileList | null) {
    if (busy || !files || !selected?.length) return
    setError('')
    setNotice('')
    if (selected.length !== 1) return setError('每次只能上传一个文件。')
    const file = selected[0]
    if (file.size > limitMB * 1024 * 1024) return setError(`文件超过 ${limitMB} MB，请分段上传。`)
    if (!/\.(srt|vtt|txt)$/i.test(file.name)) return setError('请选择 SRT、VTT 字幕或 TXT 文稿。')
    setAction({ kind: 'upload', file })
  }

  async function read(file: LibraryFile, purpose: 'import' | 'download') {
    if (busy) return
    setReading(true)
    setError('')
    setNotice('')
    try {
      const original = await filesApi.read(accountEmail, file)
      if (purpose === 'import') onImport(original)
      else download(original)
    } catch (err) {
      setError(message(err))
    } finally {
      setReading(false)
    }
  }

  function clearFilters() {
    setQuery('')
    setFormat('')
  }

  const search = query.trim().toLowerCase()
  const matches = (files ?? []).filter(({ name }) => name.toLowerCase().includes(search) && name.toLowerCase().endsWith(format))
  const total = (files ?? []).reduce((sum, file) => sum + file.size, 0)

  return <>
    <div className="heading-row">
      <div>
        <p className="eyebrow">FILE LIBRARY <span>✳</span></p>
        <h1>文件库</h1>
        <p className="subtitle">保存字幕和文稿，随时从同一份原文创建不同的笔记。</p>
      </div>
    </div>
    <input type="file" accept=".srt,.vtt,.txt" hidden ref={picker}
      onChange={(event) => { choose(event.currentTarget.files); event.currentTarget.value = '' }} />
    <button className={dragging ? 'file-drop dragging' : 'file-drop'} disabled={busy || !files}
      onClick={() => picker.current?.click()}
      onDragOver={(event) => { event.preventDefault(); setDragging(true) }}
      onDragLeave={() => setDragging(false)}
      onDrop={(event) => { event.preventDefault(); setDragging(false); choose(event.dataTransfer.files) }}>
      <span className="file-drop-icon">
        <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 16V4m-5 5 5-5 5 5M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4" />
        </svg>
      </span>
      <span className="file-drop-copy">
        <strong>{dragging ? '松开以选择文件' : '拖放字幕或文稿到这里'}</strong>
        <span>SRT、VTT、TXT · UTF-8 编码 · 单个文件不超过 {limitMB} MB</span>
      </span>
      <span className="note-primary">选择文件</span>
    </button>

    <section aria-labelledby="library-title">
      <div className="section-heading file-heading">
        <h2 id="library-title">我的文件</h2>
        <button type="button" className="text-button" disabled={busy} onClick={() => setLoadVersion((n) => n + 1)}>刷新列表</button>
      </div>
      {error && <p className="note-message note-error" role="alert">{error}</p>}
      {notice && <p className="note-message note-success" role="status">{notice}</p>}
      {reading && <p className="note-local-info" role="status">正在读取原文件…</p>}
      <div className="file-panel">
        {loading ? <p className="file-empty" role="status">正在加载文件…</p>
          : !files ? <p className="file-empty">未能加载文件库，请刷新列表。</p>
          : files.length === 0 ? <p className="file-empty">还没有文件。确认上传后，原件会保存在本机，仅当前账号可见。</p>
          : <>
            <div className="file-toolbar">
              <input type="search" value={query} aria-label="搜索文件名" placeholder="搜索文件名"
                onChange={(event) => setQuery(event.target.value)} />
              <select value={format} aria-label="文件类型" onChange={(event) => setFormat(event.target.value)}>
                <option value="">全部类型</option>
                <option value=".srt">SRT</option>
                <option value=".vtt">VTT</option>
                <option value=".txt">TXT</option>
              </select>
              <span>{search || format ? '找到 ' + matches.length + ' 个文件' : files.length + ' 个文件 · ' + formatFileSize(total)}</span>
            </div>
            {matches.length === 0 ? <div className="file-empty">没有匹配的文件。<button className="text-button" onClick={clearFilters}>清除筛选</button></div>
              : <ul className="file-list">{matches.map((file) => {
                const ext = splitFileName(file.name).suffix.slice(1).toUpperCase()
                return <li key={file.id}>
                  <div className="file-details">
                    <span className="file-type" data-type={ext}>{ext}</span>
                    <div>
                      <strong>{file.name}</strong>
                      <span>{formatFileSize(file.size)} · 更新于 <time dateTime={file.updated_at}>{dateFormat.format(new Date(file.updated_at))}</time></span>
                    </div>
                  </div>
                  <div className="file-buttons">
                    <button className="note-secondary" disabled={busy} onClick={() => read(file, 'import')}>导入笔记</button>
                    <button disabled={busy} onClick={() => read(file, 'download')}>下载</button>
                    <button disabled={busy} onClick={() => setAction({ kind: 'rename', file })}>重命名</button>
                    <button disabled={busy} onClick={() => setAction({ kind: 'remove', file })}>删除</button>
                  </div>
                </li>
              })}</ul>}
          </>}
      </div>
    </section>
    {action && files && <FileActionDialog action={action} accountEmail={accountEmail} onClose={() => setAction(null)}
      onSaved={(saved) => {
        setFiles([saved, ...files.filter((item) => item.id !== saved.id)])
        clearFilters()
        setError('')
        setNotice(action.kind === 'upload' ? '文件已上传，可选择「导入笔记」预览原文。' : '文件已重命名。')
        setAction(null)
      }}
      onRemoved={(id) => {
        setFiles(files.filter((item) => item.id !== id))
        setError('')
        setNotice('原文件已删除，已有笔记不受影响。')
        setAction(null)
      }}
    />}
  </>
}
