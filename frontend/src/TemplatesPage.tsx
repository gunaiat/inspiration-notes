import { useEffect, useRef, useState } from 'react'
import { applyTemplate, builtInTemplates } from './noteTemplates'
import type { NoteTemplate } from './noteTemplates'
import type { NoteInput } from './notesApi'
import { templatesApi } from './templatesApi'
import type { SavedTemplate } from './templatesApi'
import './templates.css'

const marker = '{{content}}'
const message = (err: unknown) => err instanceof Error ? err.message : '操作失败，请稍后重试。'

const covers: Record<string, { description: string; icon: string }> = {
  'builtin-course': {
    description: '梳理核心概念，留出举例和课后复习的位置。',
    icon: 'M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1v14',
  },
  'builtin-meeting': {
    description: '记下会议结论、待确认的问题和每项任务的负责人。',
    icon: 'M9 5H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1h-4M9 3h6v4H9zM8 14l3 3 5-6',
  },
  'builtin-video': {
    description: '摘录想回看的片段，标注时间点和自己的理解。',
    icon: 'M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM10 9l5 3-5 3z',
  },
}

type EditorState = { preset?: NoteTemplate; saved?: SavedTemplate }
interface EditorProps extends EditorState {
  accountEmail: string
  onClose: () => void
  onSaved: (template: SavedTemplate) => void
  onRemoved: (id: string) => void
}

function TemplateEditor({ accountEmail, preset, saved, onClose, onSaved, onRemoved }: EditorProps) {
  const dialog = useRef<HTMLDialogElement>(null)
  const body = useRef<HTMLTextAreaElement>(null)
  const originalName = saved?.name ?? (preset ? preset.name + '（副本）' : '')
  const originalContent = saved?.content ?? preset?.content ?? ''
  const [name, setName] = useState(originalName)
  const [content, setContent] = useState(originalContent)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const dirty = name !== originalName || content !== originalContent
  const length = Array.from(content).length

  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])

  useEffect(() => {
    if (!dirty && !busy) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty, busy])

  function close() {
    if (busy || (dirty && !window.confirm('模板尚未保存，确定放弃修改吗？'))) return
    onClose()
  }

  function insertMarker() {
    const field = body.current!
    field.setRangeText(marker, field.selectionStart, field.selectionStart, 'end')
    setContent(field.value)
    field.focus()
  }

  async function save() {
    if (busy) return
    if (!name.trim() || Array.from(name.trim()).length > 60) return setError('请输入 1 至 60 个字符的模板名称。')
    if (!content.trim() || length > 20_000) return setError('模板正文不能为空，最多可写 20,000 个字符。')
    if (content.indexOf(marker) !== content.lastIndexOf(marker)) return setError('原文占位符只能使用一次。')
    setBusy(true)
    setError('')
    try {
      const input = { name: name.trim(), content }
      onSaved(saved ? await templatesApi.update(accountEmail, saved, input) : await templatesApi.create(accountEmail, input))
    } catch (err) {
      setError(message(err))
      setBusy(false)
    }
  }

  async function remove() {
    if (!saved || busy || !window.confirm('确定删除「' + saved.name + '」及未保存的修改吗？已创建的笔记会保留。')) return
    setBusy(true)
    setError('')
    try {
      await templatesApi.remove(accountEmail, saved)
      onRemoved(saved.id)
    } catch (err) {
      setError(message(err))
      setBusy(false)
    }
  }

  return <dialog ref={dialog} className="template-dialog note-editor" aria-labelledby="editor-title"
    onCancel={(event) => { event.preventDefault(); close() }}>
    <form onInput={() => setError('')} onSubmit={(event) => { event.preventDefault(); void save() }}>
      <div className="note-editor-heading">
        <div>
          <p className="eyebrow">MARKDOWN</p>
          <h2 id="editor-title">{saved ? '编辑模板' : preset ? '自定义模板副本' : '新建模板'}</h2>
        </div>
        <button className="import-close" type="button" aria-label="关闭" disabled={busy} onClick={close}>×</button>
      </div>
      <label htmlFor="template-name">模板名称</label>
      <input id="template-name" value={name} placeholder="例如，每周回顾" disabled={busy} autoFocus
        onChange={(event) => setName(event.target.value)} />
      <div className="template-tools">
        <label htmlFor="template-content">模板正文</label>
        <button className="text-button" type="button" disabled={busy || content.includes(marker)}
          onClick={insertMarker}>插入原文占位符</button>
      </div>
      <textarea id="template-content" ref={body} value={content} placeholder="用 Markdown 写下常用的标题和提纲"
        aria-describedby="template-help" disabled={busy} onChange={(event) => setContent(event.target.value)} />
      <p className="template-help" id="template-help">导入时，<code>{marker}</code> 会替换为原文。省略它时，原文会追加到末尾。直接新建笔记时占位符会留空。</p>
      {error && <p className="note-message note-error" role="alert">{error}</p>}
      <div className="note-editor-actions">
        {saved && <button className="note-delete" type="button" disabled={busy} onClick={remove}>删除模板</button>}
        <span className="template-count">{length.toLocaleString('zh-CN')} / 20,000</span>
        <div>
          <button className="note-secondary" type="button" disabled={busy} onClick={close}>取消</button>
          <button className="note-primary" type="submit" disabled={busy || (!!saved && !dirty)}>{busy ? '处理中…' : '保存模板'}</button>
        </div>
      </div>
    </form>
  </dialog>
}

interface TemplatesPageProps {
  accountEmail: string
  onUse: (draft: NoteInput) => void
}

export default function TemplatesPage({ accountEmail, onUse }: TemplatesPageProps) {
  const [templates, setTemplates] = useState<SavedTemplate[]>([])
  const [editor, setEditor] = useState<EditorState | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadVersion, setLoadVersion] = useState(0)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    setNotice('')
    templatesApi.list(accountEmail, controller.signal)
      .then((items) => { if (!controller.signal.aborted) setTemplates(items) })
      .catch((err: unknown) => { if (!controller.signal.aborted) setError(message(err)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [accountEmail, loadVersion])

  function startNote(template: NoteTemplate) {
    onUse({ title: template.name, content: applyTemplate(template, '') })
  }

  return <>
    <div className="heading-row templates-heading">
      <div>
        <p className="eyebrow">YOUR TOOLKIT <span>✳</span></p>
        <h1>笔记模板</h1>
        <p className="subtitle">从提纲开始写笔记，也可以在导入字幕或文稿时套用模板。</p>
      </div>
      <button className="note-primary" disabled={loading || !!error} onClick={() => setEditor({})}>新建模板</button>
    </div>
    <section aria-labelledby="built-in-title">
      <div className="section-heading"><h2 id="built-in-title">内置模板</h2></div>
      <div className="template-grid">
        {builtInTemplates.map((preset) => <article className="template-card" key={preset.id}>
          <div className="template-title">
            <span className={'action-icon ' + preset.id}>
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinejoin="round" strokeLinecap="round" aria-hidden="true">
                <path d={covers[preset.id].icon} />
              </svg>
            </span>
            <h3>{preset.name}</h3>
          </div>
          <p>{covers[preset.id].description}</p>
          <div className="template-buttons">
            <button className="text-button" disabled={loading || !!error} onClick={() => setEditor({ preset })}>自定义副本</button>
            <button className="note-secondary" onClick={() => startNote(preset)}>使用模板</button>
          </div>
        </article>)}
      </div>
    </section>
    <section aria-labelledby="my-templates-title">
      <div className="section-heading">
        <h2 id="my-templates-title">我的模板</h2>
        <button className="text-button" disabled={loading} onClick={() => setLoadVersion((n) => n + 1)}>刷新列表</button>
      </div>
      {notice && <p role="status" className="note-message note-success">{notice}</p>}
      {loading ? <p role="status" className="notes-empty">正在加载模板…</p>
        : error ? <p role="alert" className="note-message note-error">{error}</p>
        : templates.length === 0 ? <div className="template-empty">
          <p>还没有个人模板。可以新建一份，或从内置模板创建副本。</p>
        </div>
        : <div className="template-grid">
          {templates.map((template) => <article className="template-card" key={template.id}>
            <h3>{template.name}</h3>
            <p className="template-excerpt">{template.content.trim().slice(0, 160)}</p>
            <div className="template-buttons">
              <button className="text-button" onClick={() => setEditor({ saved: template })}>编辑模板</button>
              <button className="note-secondary" onClick={() => startNote(template)}>使用模板</button>
            </div>
          </article>)}
        </div>}
    </section>
    {editor && <TemplateEditor {...editor} accountEmail={accountEmail} onClose={() => setEditor(null)}
      onSaved={(saved) => {
        setTemplates((items) => [saved, ...items.filter((item) => item.id !== saved.id)])
        setNotice('模板已保存。')
        setEditor(null)
      }}
      onRemoved={(id) => {
        setTemplates((items) => items.filter((item) => item.id !== id))
        setNotice('模板已删除。')
        setEditor(null)
      }}
    />}
  </>
}
