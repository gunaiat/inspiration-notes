import { useEffect, useRef, useState, type ReactNode } from 'react'
import { folderOptions, type Folder } from './organizationApi'
import type { Conversation, Scope, NoteRef } from './knowledgeApi'
import { sessionScope } from './knowledgeApi'
import { formatDate } from './library'

const symbols = {
  history: 'M3 12a9 9 0 1 0 3-6.7L3 8m0-5v5h5m4-1v5l3 2',
  add: 'M5 12h14M12 5v14',
  close: 'M6 6l12 12M6 18 18 6',
  search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
  send: 'M21.5 2.5 14 21l-4-7-7-4 18.5-7.5ZM10 14 21 3',
  notebook: 'M5 3h13a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5V3Zm-2 4h4m-4 5h4m-4 5h4m4-9h5m-5 4h4',
  folder: 'M2 7V5a1 1 0 0 1 1-1h6l3 3h9a1 1 0 0 1 1 1v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V7Zm1 3h18',
  remove: 'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15m-9 4v7m4-7v7',
  more: 'm6 9 6 6 6-6',
  save: 'M5 4a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v17l-7-5-7 5V4Zm4 5h6m-3-3v6',
  arrow: 'M6 18 18 6M7 6h11v11',
  idea: 'M9 18h6m-5 3h4M9 15a7 7 0 1 1 6 0',
  compare: 'M4 7h16l-4-4M20 17H4l4 4',
  quiz: 'M5 3h14v18H5V3ZM9 9a3 3 0 1 1 4 2.8q-1 .4-1 1.7m0 3v.2',
}
export function KIcon({ name, size = 16 }: { name: keyof typeof symbols; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={symbols[name]} /></svg>
}

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const modal = ref.current!
    modal.showModal()
    return () => modal.close()
  }, [])
  return <dialog className="kb-dialog" ref={ref} aria-label={title} onCancel={onClose}>
    <header><h2>{title}</h2><button aria-label="关闭" className="kb-icon" onClick={onClose}><KIcon name="close" size={19} /></button></header>
    {children}
  </dialog>
}

export function scopeName(scope: Scope, folders: Folder[]) {
  if (scope.noteIds) return '已选 ' + scope.noteIds.length + ' 篇笔记'
  if (scope.folderId) return folders.find(f => f.id === scope.folderId)?.name ?? '文件夹已移除'
  return '全部笔记'
}

type PickMode = 'all' | 'folder' | 'notes'
const modes = { all: '全部笔记', folder: '文件夹', notes: '自选笔记' }
export function ScopePicker({ scope, folders, catalog, active, onChoose, onClose }: {
  scope: Scope; folders: Folder[]; catalog: NoteRef[]; active: boolean
  onChoose: (next: Scope) => void; onClose: () => void
}) {
  const [mode, setMode] = useState<PickMode>(scope.noteIds ? 'notes' : scope.folderId ? 'folder' : 'all')
  const [folder, setFolder] = useState(scope.folderId)
  const [ids, setIds] = useState(() => new Set(scope.noteIds?.filter(id => catalog.some(note => note.id === id))))
  const [query, setQuery] = useState('')
  const shown = catalog.filter(note => note.title.toLowerCase().includes(query.trim().toLowerCase()))
  function confirm() {
    onChoose(mode === 'folder' ? { folderId: folder } : mode === 'notes' ? { noteIds: [...ids] } : {})
  }
  return <Modal title="选择问答范围" onClose={onClose}>
    <div className="kb-modes">{(Object.keys(modes) as PickMode[]).map(key =>
      <button key={key} aria-pressed={key === mode} onClick={() => setMode(key)}>{modes[key]}</button>)}</div>
    {mode === 'all' && <p className="kb-hint">在当前账号的 {catalog.length} 篇笔记及其原文字幕中查找相关片段。</p>}
    {mode === 'folder' && <>
      <p className="kb-hint">{folders.length ? '包含所选文件夹及其子文件夹中的笔记。' : '请先到「我的笔记」创建文件夹。'}</p>
      <div className="kb-choices">{folderOptions(folders).map(item => <label key={item.id}>
        <input type="radio" name="kb-folder" checked={folder === item.id} onChange={() => setFolder(item.id)} />
        <KIcon name="folder" />{item.path}
      </label>)}</div>
    </>}
    {mode === 'notes' && <>
      <input type="search" aria-label="按标题筛选笔记" placeholder="按标题筛选笔记" value={query}
        onChange={event => setQuery(event.target.value)} />
      <div className="kb-choices">{!shown.length && <p className="kb-hint">没有找到笔记。</p>}
        {shown.map(note => <label key={note.id}>
          <input type="checkbox" checked={ids.has(note.id)} disabled={ids.size >= 100 && !ids.has(note.id)}
            onChange={() => {
              const next = new Set(ids)
              if (next.has(note.id)) next.delete(note.id)
              else next.add(note.id)
              setIds(next)
            }} />{note.title}
        </label>)}
      </div>
    </>}
    <footer>
      {mode === 'notes' && <span>已选 {ids.size} / 100 篇</span>}
      <button className="note-secondary" onClick={onClose}>取消</button>
      <button className="note-primary" onClick={confirm}
        disabled={mode === 'notes' && !ids.size || mode === 'folder' && !folders.some(f => f.id === folder)}>
        {active ? '开始新对话' : '确认范围'}
      </button>
    </footer>
  </Modal>
}

export function History({ sessions, folders, current, busy, error, onClose, onPick, onRemove }: {
  sessions: Conversation[]; folders: Folder[]; current?: string; busy: boolean; error: string
  onClose: () => void; onPick: (item: Conversation) => void; onRemove: (item: Conversation) => void
}) {
  const [query, setQuery] = useState('')
  const items = sessions.filter(item => item.title.toLowerCase().includes(query.trim().toLowerCase()))
  return <Modal title="历史对话" onClose={onClose}>
    {sessions.length > 0 && <input type="search" aria-label="搜索对话" placeholder="搜索对话标题"
      value={query} onChange={e => setQuery(e.target.value)} />}
    {error && <p role="alert" className="kb-error">{error}</p>}
    <div className="kb-choices">
      {!items.length && <p className="kb-hint">{sessions.length ? '没有匹配的对话。' : '发送第一条问题后，对话将保存在这里。'}</p>}
      {items.map(item => <div key={item.id} className="kb-thread" aria-current={item.id === current}>
        <button disabled={busy} onClick={() => onPick(item)}>
          <strong>{item.title}</strong><span>{scopeName(sessionScope(item), folders)} · {formatDate(item.updated_at)}</span>
        </button>
        <button disabled={busy} aria-label={'删除对话 ' + item.title} title="删除对话" className="kb-icon"
          onClick={() => onRemove(item)}><KIcon name="remove" /></button>
      </div>)}
    </div>
  </Modal>
}
