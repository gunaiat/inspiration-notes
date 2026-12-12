import { useEffect, useRef, useState, type ReactNode } from 'react'
import { applyTemplate, builtInTemplates } from './noteTemplates'
import type { NoteTemplate } from './noteTemplates'
import type { NoteInput } from './notesApi'
import { templatesApi } from './templatesApi'
import type { SavedTemplate } from './templatesApi'
import { videoIcons, videoTypes } from './videoTypes'
import './templates.css'

const marker = '{{content}}'
const message = (err: unknown) => err instanceof Error ? err.message : '操作失败，请稍后重试。'

const icons: Record<string, string> = {
  ...videoIcons,
  video: 'M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM10 9l5 3-5 3z',
}

const covers: Record<string, { description: string; icon: string }> = {
  'builtin-course': {
    description: '梳理核心概念，留出举例和课后复习的位置。',
    icon: 'course',
  },
  'builtin-meeting': {
    description: '记下会议结论、待确认的问题和每项任务的负责人。',
    icon: 'tutorial',
  },
  'builtin-video': {
    description: '摘录想回看的片段，标注时间点和自己的理解。',
    icon: 'video',
  },
}

function TemplateTitle({ icon, name }: { icon: string; name: string }) {
  return <div className="template-title">
    <span className="action-icon" data-icon={icon}>
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinejoin="round" strokeLinecap="round" aria-hidden="true">
        <path d={icons[icon]} />
      </svg>
    </span>
    <h3>{name}</h3>
  </div>
}

interface DialogProps {
  title: string
  children: ReactNode
  onClose: () => void
  busy?: boolean
}

function TemplateDialog({ title, children, onClose, busy }: DialogProps) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])

  return <dialog ref={dialog} className="template-dialog note-editor" aria-labelledby="editor-title"
    onCancel={(event) => { event.preventDefault(); onClose() }}>
    <div className="note-editor-heading">
      <h2 id="editor-title">{title}</h2>
      <button className="import-close" type="button" aria-label="关闭" disabled={busy} onClick={onClose}>×</button>
    </div>
    {children}
  </dialog>
}

type EditorState = { preset?: Pick<NoteTemplate, 'name' | 'content'>; saved?: SavedTemplate }
type TemplatePanel = { preview: typeof videoTypes[number] } | EditorState
interface EditorProps extends EditorState {
  accountEmail: string
  onClose: () => void
  onSaved: (template: SavedTemplate) => void
  onRemoved: (id: string) => void
}

function TemplateEditor({ accountEmail, preset, saved, onClose, onSaved, onRemoved }: EditorProps) {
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

  return <TemplateDialog title={saved ? '编辑模板' : preset ? '自定义模板副本' : '新建模板'} busy={busy} onClose={close}>
    <form onInput={() => setError('')} onSubmit={(event) => { event.preventDefault(); void save() }}>
      <label htmlFor="template-name">模板名称</label>
      <input id="template-name" value={name} placeholder="例如，课程复习卡片" disabled={busy} autoFocus
        onChange={(event) => setName(event.target.value)} />
      <div className="template-tools">
        <label htmlFor="template-content">提示词或 Markdown 提纲</label>
        <button className="text-button" type="button" disabled={busy || content.includes(marker)}
          onClick={insertMarker}>插入原文占位符</button>
      </div>
      <textarea id="template-content" ref={body} value={content} placeholder="写下生成要求或期望的结构，例如，把每个知识点整理成一张问答卡片，先写问题，再用两句话解答。"
        aria-describedby="template-help" disabled={busy} onChange={(event) => setContent(event.target.value)} />
      <p className="template-help" id="template-help">生成视频笔记时，AI 会遵循这里的要求和结构。手动新建时会保留模板正文并清空占位符。直接导入时，原文会替换 <code>{marker}</code>，没有占位符则追加到末尾。</p>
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
  </TemplateDialog>
}

interface TemplatesPageProps {
  accountEmail: string
  onUse: (draft: NoteInput) => void
  onGenerate: (templateId: string) => void
}

export default function TemplatesPage({ accountEmail, onUse, onGenerate }: TemplatesPageProps) {
  const [templates, setTemplates] = useState<SavedTemplate[]>([])
  const [editor, setEditor] = useState<TemplatePanel | null>(null)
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
        <p className="subtitle">选好笔记类型后，去工作台粘贴视频链接。也可以查看提示词，复制后按需修改。</p>
      </div>
      <button className="note-primary" disabled={loading || !!error} onClick={() => setEditor({})}>新建模板</button>
    </div>
    <section aria-labelledby="built-in-title">
      <div className="section-heading"><h2 id="built-in-title">视频笔记类型</h2></div>
      <div className="template-grid template-video-grid">
        {videoTypes.map((type) => <article className="template-card" key={type.id}>
          <TemplateTitle icon={type.id} name={type.name} />
          <p>{type.description}</p>
          <div className="template-buttons">
            <button className="text-button" onClick={() => setEditor({ preview: type })}
              aria-label={`查看${type.name}提示词`}>查看提示词</button>
            <button className="note-primary" onClick={() => onGenerate(type.id)}
              aria-label={`去生成${type.name}`}>去生成笔记</button>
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
          <p>还没有个人模板。新建模板写下生成要求，或从上方的提示词创建副本。</p>
        </div>
        : <div className="template-grid">
          {templates.map((template) => <article className="template-card" key={template.id}>
            <div className="template-title">
              <h3>{template.name}</h3>
              <button className="text-button" onClick={() => setEditor({ saved: template })}>编辑模板</button>
            </div>
            <p className="template-excerpt">{template.content.trim().slice(0, 160)}</p>
            <div className="template-buttons">
              <button className="text-button" onClick={() => startNote(template)}>手动新建</button>
              <button className="note-primary" onClick={() => onGenerate(template.id)}>去生成笔记</button>
            </div>
          </article>)}
        </div>}
    </section>
    <details className="template-manual">
      <summary>手动新建与导入模板</summary>
      <p className="template-help">从 Markdown 提纲开始写笔记，也可以在导入字幕或文稿时套用这些提纲。</p>
      <div className="template-grid">
        {builtInTemplates.map((preset) => <article className="template-card" key={preset.id}>
          <TemplateTitle icon={covers[preset.id].icon} name={preset.name} />
          <p>{covers[preset.id].description}</p>
          <div className="template-buttons">
            <button className="text-button" disabled={loading || !!error} onClick={() => setEditor({ preset })}>自定义副本</button>
            <button className="note-secondary" onClick={() => startNote(preset)}>手动新建</button>
          </div>
        </article>)}
      </div>
    </details>
    {editor && ('preview' in editor
      ? <TemplateDialog title={editor.preview.name + '提示词'} onClose={() => setEditor(null)}>
        <p className="template-prompt">{editor.preview.prompt}</p>
        <div className="import-actions">
          <button className="note-secondary" disabled={loading || !!error}
            onClick={() => setEditor({ preset: { name: editor.preview.name, content: editor.preview.prompt } })}>复制并编辑</button>
          <button className="note-primary" onClick={() => onGenerate(editor.preview.id)}>去生成笔记</button>
        </div>
      </TemplateDialog>
      : <TemplateEditor {...editor} accountEmail={accountEmail} onClose={() => setEditor(null)}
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
    />)}
  </>
}
