import { useEffect, useRef, useState } from 'react'
import { filesApi, type LibraryFile } from './filesApi'
import { formatFileSize, splitFileName, validateFileName } from './fileLibrary'
import { readTranscriptFile } from './transcript'

export type FileAction =
  | { kind: 'upload'; file: File }
  | { kind: 'rename' | 'remove'; file: LibraryFile }

interface Props {
  accountEmail: string
  action: FileAction
  onClose: () => void
  onSaved: (file: LibraryFile) => void
  onRemoved: (id: string) => void
}

export default function FileActionDialog({ accountEmail, action, onClose, onSaved, onRemoved }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const { stem, suffix } = splitFileName(action.file.name)
  const [name, setName] = useState(stem)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const removing = action.kind === 'remove'
  const uploading = action.kind === 'upload'
  const title = removing ? '删除文件' : uploading ? '上传文件' : '重命名文件'

  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])

  useEffect(() => {
    if (!busy) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [busy])

  async function submit() {
    if (busy) return
    const fullName = name + suffix
    const warning = removing ? '' : validateFileName(fullName)
    if (warning) return setError(warning)
    setBusy(true)
    setError('')
    try {
      if (action.kind === 'remove') {
        await filesApi.remove(accountEmail, action.file)
        onRemoved(action.file.id)
      } else if (action.kind === 'upload') {
        // Validate locally, then send the original bytes including BOM and line endings.
        await readTranscriptFile(action.file)
        onSaved(await filesApi.upload(accountEmail, action.file, fullName))
      } else {
        onSaved(await filesApi.rename(accountEmail, action.file, fullName))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '操作失败，请稍后重试。')
      setBusy(false)
    }
  }

  return <dialog ref={dialog} className="file-dialog" aria-labelledby="file-action-title"
    onCancel={(event) => { event.preventDefault(); if (!busy) onClose() }}>
    <form onSubmit={(event) => { event.preventDefault(); void submit() }}>
      <h2 id="file-action-title">{title}</h2>
      {action.kind === 'remove' ? <>
        <p className="file-dialog-name">{action.file.name}</p>
        <p className="import-help">{formatFileSize(action.file.size)} · 上传于 {new Date(action.file.created_at).toLocaleString('zh-CN')}</p>
        <p className="import-help">删除后无法恢复原文件。已从该文件创建的笔记会保留。</p>
      </> : <>
        {uploading && <p className="import-help">原文件（{formatFileSize(action.file.size)}）将保存在本机数据库中，仅当前账号可见。同名文件会分别保留。</p>}
        <label htmlFor="file-name">文件名</label>
        <div className="file-name-input">
          <input id="file-name" value={name} disabled={busy} onFocus={(event) => event.target.select()}
            onChange={(event) => { setName(event.target.value); setError('') }} />
          <span>{suffix}</span>
        </div>
      </>}
      {error && <p className="note-message note-error" role="alert">{error}</p>}
      <div className="import-actions">
        <button type="button" className="note-secondary" onClick={onClose} disabled={busy}>取消</button>
        <button type="submit" className={removing ? 'note-delete' : 'note-primary'}
          disabled={busy || (action.kind === 'rename' && name === stem)}>
          {busy ? '处理中…' : removing ? '确认删除' : uploading ? '确认上传' : '保存名称'}
        </button>
      </div>
    </form>
  </dialog>
}
