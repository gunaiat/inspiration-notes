import { useEffect, useRef, useState, type FormEvent } from 'react'
import { descendants, folderOptions, type Changes, type Folder, type Selected } from './organizationApi'
import { noFilters, noteType, splitTags, type Criteria, type Entry } from './library'

const paths = {
  star: 'm12 3 2.8 5.8 6.4.9-4.6 4.5 1.1 6.3-5.7-3-5.7 3 1.1-6.3-4.6-4.5 6.4-.9z',
  pin: 'M9 3h6m-6 0v7l-3 3v2h12v-2l-3-3V3m-3 12v6',
  folder: 'M3 7h7l2 2h9v10H3z M3 7V5h8l2 2',
  filter: 'M4 5h16l-6 8v5l-4 2v-7z',
  cards: 'M4 4h6v6H4zm10 0h6v6h-6zM4 14h6v6H4zm10 0h6v6h-6z',
  list: 'M4 6h1m4 0h11M4 12h1m4 0h11M4 18h1m4 0h11',
  organize: 'M3 4h9l9 9-8 8-10-10z M8.5 8a.6.6 0 1 1-1.2 0 .6.6 0 1 1 1.2 0',
  edit: 'm4 16 12-12 4 4-12 12H4zM13 7l4 4',
  add: 'M12 5v14M5 12h14',
  ask: 'M4 4h16v13H9l-5 4z M8 9h8m-8 4h4',
}

export function LibraryIcon({ name }: { name: keyof typeof paths }) {
  return <svg viewBox="0 0 24 24" fill="none" width="16" height="16" strokeWidth="1.7"
    stroke="currentColor" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>
}

export type LibraryDialog =
  | { kind: 'folder'; folder?: Folder; parent: string | null }
  | { kind: 'organize'; row: Entry; selected: Selected[] }
  | { kind: 'move' | 'tags'; selected: Selected[] }

interface DialogProps {
  dialog: LibraryDialog
  folders: Folder[]
  tags: string[]
  busy: boolean
  close: () => void
  onFolder: (name: string, parent: string | null, folder?: Folder) => Promise<void>
  onRemove: (folder: Folder) => Promise<void>
  onChange: (selected: Selected[], changes: Changes) => Promise<void>
}

export function LibraryEditor({ dialog, folders, tags, busy, close, onFolder, onRemove, onChange }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null)
  const folder = dialog.kind === 'folder' ? dialog.folder : undefined
  const row = dialog.kind === 'organize' ? dialog.row : undefined
  const [name, setName] = useState(folder?.name ?? '')
  const [parent, setParent] = useState((dialog.kind === 'folder' ? dialog.parent : row?.meta?.folder_id) ?? '')
  const [tagText, setTagText] = useState(row?.meta?.tags.join('，') ?? '')
  const [tagMode, setTagMode] = useState<'add' | 'remove'>('add')
  const [error, setError] = useState('')
  const excluded = folder && descendants(folders, folder.id)
  const parsed = splitTags(tagText)
  const title = dialog.kind === 'folder' ? (folder ? '编辑文件夹' : '新建文件夹')
    : dialog.kind === 'organize' ? '整理笔记' : (dialog.kind === 'move' ? '移动笔记' : '批量修改标签')
  useEffect(() => {
    const element = ref.current!
    element.showModal()
    return () => element.close()
  }, [])
  async function run(action: () => Promise<void>) {
    if (busy) return
    setError('')
    try { await action(); close() } catch (err) {
      setError(err instanceof Error ? err.message : '操作失败，请重试。')
    }
  }
  function submit(event: FormEvent) {
    event.preventDefault()
    if (dialog.kind === 'folder') {
      if (!name.trim() || name.includes('/')) return setError('请输入不含斜杠的文件夹名称。')
      return void run(() => onFolder(name.trim(), parent || null, folder))
    }
    const changes: Changes = {}
    if (dialog.kind !== 'tags') changes.folder_id = parent || null
    if (dialog.kind !== 'move') {
      if (parsed.some(tag => tag.length > 30) || parsed.length > 30) return setError('每篇笔记最多 30 个标签，每个标签最多 30 字。')
      if (!parsed.length && dialog.kind === 'tags') return setError('请至少输入一个标签。')
      changes.tags = parsed
      changes.tag_mode = dialog.kind === 'tags' ? tagMode : 'set'
    }
    void run(() => onChange(dialog.selected, changes))
  }
  return <dialog className="organize-dialog" aria-label={title} ref={ref} onCancel={event => {
    event.preventDefault()
    if (!busy) close()
  }}>
    <form onSubmit={submit}>
      <fieldset disabled={busy}>
        <header><h2>{title}</h2><button type="button" className="text-button" aria-label="关闭" onClick={close}>×</button></header>
        {dialog.kind === 'folder' ? <label>文件夹名称
          <input autoFocus required maxLength={60} value={name} placeholder="例如，后端开发" onChange={event => setName(event.target.value)} />
        </label> : <p>{row?.title ?? '已选择 ' + dialog.selected.length + ' 篇笔记'}</p>}
        {dialog.kind !== 'tags' && <label>{dialog.kind === 'folder' ? '上级文件夹' : '移动到'}
          <select value={parent} onChange={event => setParent(event.target.value)}>
            <option value="">{dialog.kind === 'folder' ? '顶层' : '未分类'}</option>
            {folderOptions(folders).filter(item => !excluded?.has(item.id)).map(item =>
              <option key={item.id} value={item.id}>{item.path}</option>)}
          </select>
        </label>}
        {dialog.kind === 'tags' && <div className="library-segment">
          <button type="button" aria-pressed={tagMode === 'add'} onClick={() => setTagMode('add')}>添加标签</button>
          <button type="button" aria-pressed={tagMode === 'remove'} onClick={() => setTagMode('remove')}>移除标签</button>
        </div>}
        {(dialog.kind === 'tags' || dialog.kind === 'organize') && <>
          <label>标签
            <input value={tagText} maxLength={960} onChange={event => setTagText(event.target.value)} placeholder="多个标签用逗号分隔" />
          </label>
          {!!tags.length && <div className="library-suggest">{tags.map(tag => {
            const index = parsed.findIndex(value => value.toLowerCase() === tag.toLowerCase())
            return <button key={tag} type="button" aria-pressed={index >= 0}
              onClick={() => setTagText((index < 0 ? [...parsed, tag] : parsed.filter((_, i) => i !== index)).join('，'))}>
              {tag}</button>
          })}</div>}
        </>}
        {error && <p className="note-error" role="alert">{error}</p>}
        <footer>
          {folder && <button type="button" className="note-delete" onClick={() => {
            if (folders.some(item => item.parent_id === folder.id)) return setError('请先移走或删除子文件夹。')
            if (window.confirm('删除文件夹「' + folder.name + '」？其中的笔记将移至' +
                (folder.parent_id ? '上级文件夹' : '未分类') + '，原有笔记会保留。')) void run(() => onRemove(folder))
          }}>删除文件夹</button>}
          <button type="button" className="note-secondary" onClick={close}>取消</button>
          <button className="note-primary" type="submit">{busy ? '保存中…' : '保存'}</button>
        </footer>
      </fieldset>
    </form>
  </dialog>
}

interface OptionsProps {
  entries: Entry[]
  tags: string[]
  filters: Criteria
  change: (next: Criteria) => void
}

export function LibraryOptions({ entries, tags, filters, change }: OptionsProps) {
  const models = Array.from(new Set(entries.map(row => row.note?.model ?? row.task?.model).filter((model): model is string => !!model)))
  const types = Array.from(new Set(entries.map(noteType)))
  return <div className="library-advanced">
    {([['tag', '标签', tags], ['model', '模型', models], ['type', '笔记类型', types]] as const).map(([key, label, options]) =>
      <label key={key}>{label}
        <select value={filters[key]} onChange={event => change({ ...filters, [key]: event.target.value })}>
          <option value="">全部{label}</option>
          {options.map(value => <option key={value} value={value}>{value}</option>)}
        </select>
      </label>)}
    <label>更新起始日期<input type="date" value={filters.from} max={filters.to}
      onChange={event => change({ ...filters, from: event.target.value })} /></label>
    <label>更新结束日期<input type="date" value={filters.to} min={filters.from}
      onChange={event => change({ ...filters, to: event.target.value })} /></label>
    <button className="text-button" onClick={() => change({ ...noFilters, folder: filters.folder })}>重置筛选</button>
  </div>
}
