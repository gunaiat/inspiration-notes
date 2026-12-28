import { useEffect, useMemo, useRef, useState } from 'react'
import { aiApi, type AiStatus } from './aiApi'
import { applyEdit, editActions, editBody, suggestEdit, type EditAction, type EditRange } from './aiEditApi'
import { noteSections } from './noteSections'
import type { Note, NoteInput } from './notesApi'
import { NoteBody } from './NoteReader'
import './aiEdit.css'

interface Props {
  account: string
  note: Note | null
  draft: NoteInput
  selection: EditRange
  hasSource: boolean
  sourceVersion?: number
  onClose: () => void
  onApply: (content: string, selection: EditRange) => void
}

const message = (err: unknown) => err instanceof Error ? err.message : '操作失败，请稍后再试。'

export default function AiEditDialog({ account, note, draft, selection, hasSource, sourceVersion, onClose, onApply }: Props) {
  const { content } = draft
  const ranges = useMemo(() => {
    const selected = editBody(content, selection)
    const chapters = noteSections(content)
    let nearest = 0
    chapters.forEach((chapter, index) => {
      if (chapter.start <= selection.start && selection.start < chapter.end) nearest = index
    })
    return { selected, chapters, nearest, whole: editBody(content) }
  }, [content, selection])
  const selected = ranges.selected.start < ranges.selected.end
  const [mode, setMode] = useState(selected ? 'selection' : ranges.chapters.length ? 'chapter' : 'whole')
  const [index, setIndex] = useState(ranges.nearest)
  const [operation, setOperation] = useState<EditAction>('polish')
  const [instructions, setInstructions] = useState('')
  const [model, setModel] = useState<AiStatus>()
  const [modelError, setModelError] = useState('')
  const [retry, setRetry] = useState(0)
  const [result, setResult] = useState('')
  const [previous, setPrevious] = useState(false)
  const [stream, setStream] = useState('')
  const [generating, setGenerating] = useState(false)
  const [markdown, setMarkdown] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const ref = useRef<HTMLDialogElement>(null)
  const output = useRef<HTMLDivElement>(null)
  const request = useRef<AbortController | null>(null)
  const section = mode === 'chapter'
  const range = section ? editBody(content, ranges.chapters[index]) : mode === 'selection' ? ranges.selected : ranges.whole
  const input = content.slice(range.start, range.end)
  const length = Array.from(input).length
  const available = !!note && hasSource && sourceVersion != null
  const exhausted = model?.call_limit != null && model.calls >= model.call_limit
  const tooLong = length > 12_000
  const canRun = model?.configured && !exhausted && !modelError && length > 0 && !tooLong &&
    (operation !== 'custom' || instructions.trim()) && (operation !== 'rewrite' || available)
  const shown = generating ? stream : result

  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => { request.current?.abort(); dialog.close() }
  }, [])

  useEffect(() => {
    if (generating) return
    const controller = new AbortController()
    const { signal } = controller
    setModel(undefined)
    setModelError('')
    aiApi.status(account, signal).then(data => {
      if (!signal.aborted) setModel(data)
    }).catch(err => { if (!signal.aborted) setModelError(message(err)) })
    const refresh = () => setRetry(n => n + 1)
    window.addEventListener('focus', refresh)
    return () => { controller.abort(); window.removeEventListener('focus', refresh) }
  }, [account, generating, retry])

  useEffect(() => {
    if (output.current) output.current.scrollTop = generating ? output.current.scrollHeight : 0
  }, [stream, generating])

  function clear() {
    setResult('')
    setPrevious(false)
    setNotice('')
    setError('')
  }

  async function generate() {
    if (!canRun || !model || request.current) return
    const controller = new AbortController()
    request.current = controller
    setGenerating(true)
    setPrevious(false)
    setError('')
    setNotice('')
    setStream('')
    try {
      const next = await suggestEdit(account, { operation, note, text: input, instructions, section, sourceVersion },
        model.model_version, controller.signal, setStream)
      if (!controller.signal.aborted) setResult(next)
    } catch (err) {
      setPrevious(!!result)
      if (controller.signal.aborted) setNotice('已停止生成。已发出的请求仍可能计费。')
      else setError(message(err))
    } finally {
      request.current = null
      setGenerating(false)
      setStream('')
    }
  }

  function apply(insert: boolean) {
    try {
      const next = applyEdit(content, range, result, insert)
      onApply(next.content, next.selection)
    } catch (err) { setError(message(err)) }
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(result)
      setNotice('已复制 Markdown。')
      setError('')
    } catch {
      setMarkdown(true)
      setError('无法访问剪贴板，请选中右侧内容手动复制。')
    }
  }

  return <dialog className="edit-dialog" ref={ref} aria-labelledby="edit-title"
    onCancel={event => { event.preventDefault(); if (!generating) onClose() }}
    onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}>
    <header>
      <h2 id="edit-title">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true">
          <path d="M10 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-5M8 16l1-4 9-9 3 3-9 9-4 1ZM16 5l3 3"/>
        </svg>AI 编辑
      </h2>
      <span title={draft.title}>{draft.title || '未命名笔记'}</span>
      <button type="button" className="text-button" disabled={generating} aria-label="关闭 AI 编辑" onClick={onClose}>×</button>
    </header>
    <div className="edit-form">
      <fieldset disabled={generating}>
        <div className="edit-row">
          <strong>编辑范围</strong>
          <div className="edit-mode" role="group" aria-label="编辑范围">
            <button aria-pressed={mode === 'selection'} disabled={!selected} title={selected ? '' : '请先在正文中选中文字'}
              onClick={() => { if (mode !== 'selection') { clear(); setMode('selection') } }}>选中文字</button>
            <button aria-pressed={section} disabled={!ranges.chapters.length} title={ranges.chapters.length ? '' : '请先添加 Markdown 标题'}
              onClick={() => { if (!section) { clear(); setMode('chapter') } }}>按章节</button>
            {!ranges.chapters.length && <button aria-pressed={mode === 'whole'}
              onClick={() => { if (mode !== 'whole') { clear(); setMode('whole') } }}>正文</button>}
          </div>
          {section ? <select aria-label="选择章节" value={index} onChange={event => {
            clear()
            setIndex(Number(event.target.value))
          }}>
            {ranges.chapters.map((chapter, i) => <option value={i} key={chapter.start}>
              {i + 1}. {'　'.repeat(chapter.level - 1)}{chapter.title.slice(0, 120)}
            </option>)}
          </select> : <small>{selected && mode === 'selection' ? '只修改选中部分' : '可回到编辑器选择更小的片段'}</small>}
        </div>
        <div className="edit-operations" role="group" aria-label="编辑方式">
          {(Object.keys(editActions) as EditAction[]).map(action => <button type="button" key={action}
            aria-pressed={operation === action} disabled={action === 'rewrite' && !available}
            title={action === 'rewrite' && !available ? '仅支持保存了原文字幕的视频笔记' : undefined}
            onClick={() => { if (action !== operation) { clear(); setOperation(action) } }}>
            {editActions[action]}
          </button>)}
        </div>
        <textarea aria-label="编辑要求" rows={2} maxLength={1000} value={instructions}
          placeholder={operation === 'custom' ? '请填写具体要求，例如按优缺点和适用场景对比两种方案'
            : operation === 'translate' ? '可指定目标语言，默认中英文互译' : '补充要求（可选），例如保留原有代码和专业术语'}
          onChange={event => { setInstructions(event.target.value); setNotice('') }} />
      </fieldset>
      <div className="edit-panels">
        <section>
          <h3>修改前 <small>{length.toLocaleString()} 字{section && ' · 包含下级章节'}</small></h3>
          <div className="edit-pane">{input ? <div className="edit-raw">{tooLong ? input.slice(0, 600) + '…' : input}</div>
            : <p className="edit-placeholder">请先在编辑器填写正文，再选取需要处理的内容。</p>}</div>
        </section>
        <section>
          <h3>{previous ? '上次成功的建议' : '修改建议'}
            {result && !generating && <button type="button" className="text-button" onClick={() => setMarkdown(!markdown)}>
              {markdown ? '预览效果' : '查看 Markdown'}
            </button>}
          </h3>
          <div className="edit-pane" ref={output}>
            {shown ? generating || markdown ? <div className="edit-raw">{shown}</div>
              : <div className="note-reader"><NoteBody content={shown} /></div>
              : <p className="edit-placeholder" role="status">{generating ? '正在生成修改建议…' : '生成后可与原文对照，应用后仍需保存笔记。'}</p>}
          </div>
        </section>
      </div>
    </div>
    <footer>
      {tooLong && <p role="alert">选段超过 12,000 字，请选择更小的章节或手动选取一段文字。</p>}
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      <div className="edit-row">
        <div className="edit-model">
          <a href="/?page=models" target="_blank" rel="noopener noreferrer" title={model?.provider_host}>
            {modelError ? '查看模型设置' : !model ? '正在读取模型设置…' : !model.configured ? '请先配置模型 ↗'
              : (model.personal ? '个人' : '系统') + ' · ' + model.model + ' ↗'}
          </a>
          <small>{exhausted ? '额度已用完' : '每次生成计 1 次额度'}</small>
          {modelError && <p role="alert">{modelError} <button className="text-button" onClick={() => setRetry(n => n + 1)}>重试</button></p>}
        </div>
        <div className="edit-buttons">
          {generating ? <button className="note-secondary" onClick={() => request.current?.abort()}>停止生成</button> : <>
            <button className={result ? 'note-secondary' : 'note-primary'} disabled={!canRun} onClick={generate}>
              {result ? '重新生成' : error ? '重试生成' : '生成修改建议'}
            </button>
            {result && <>
              <button className="note-secondary" onClick={copy}>复制结果</button>
              <button className="note-secondary" onClick={() => apply(true)}>插入到下方</button>
              <button className="note-primary" onClick={() => apply(false)}>替换原文</button>
            </>}
          </>}
        </div>
      </div>
      <p>将{operation === 'rewrite' ? '所选内容、编辑要求和相关字幕片段' : '所选内容和编辑要求'}发送给当前模型。关闭窗口可放弃修改。</p>
    </footer>
  </dialog>
}
