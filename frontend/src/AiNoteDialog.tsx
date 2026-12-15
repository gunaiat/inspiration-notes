import { useEffect, useMemo, useRef, useState } from 'react'
import { aiApi, type AiStatus, type AiUsage } from './aiApi'
import { aiDraft, aiTextLimit, instructionLimit } from './aiDraft'
import type { NoteTemplate } from './noteTemplates'
import type { NoteInput } from './notesApi'
import './aiNote.css'

interface Props {
  accountEmail: string
  isAdmin: boolean
  filename: string
  text: string
  template?: NoteTemplate
  source?: string
  instructions: string
  onInstructionsChange: (value: string) => void
  onBack: () => void
  onImport: (draft: NoteInput) => void
}

type Result = { markdown: string; model: string; usage: AiUsage | null }
const count = (value: number) => value.toLocaleString('zh-CN')

export default function AiNoteDialog({
  accountEmail, isAdmin, filename, text, template, source, instructions, onInstructionsChange, onBack, onImport,
}: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const active = useRef<AbortController | null>(null)
  const preview = useRef<HTMLPreElement>(null)
  const follow = useRef(true)
  const [status, setStatus] = useState<AiStatus | null>(null)
  const [statusError, setStatusError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [includeOriginal, setIncludeOriginal] = useState(false)
  const [partial, setPartial] = useState<string | null>(null)
  const [result, setResult] = useState<Result | null>(null)
  const [error, setError] = useState('')
  const busy = partial !== null
  const textLength = useMemo(() => text.length > aiTextLimit * 2 ? text.length : Array.from(text).length, [text])
  const tooLong = textLength > aiTextLimit
  const promptLength = Array.from(instructions).length
  const remaining = status?.call_limit == null ? null : Math.max(0, status.call_limit - status.calls)
  const canGenerate = status?.configured && remaining !== 0 && !statusError && !tooLong && promptLength <= instructionLimit
  const draft = result && aiDraft(result.markdown, filename, source, includeOriginal ? text : undefined)

  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => {
      active.current?.abort()
      active.current = null
      element.close()
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setStatusError('')
    aiApi.status(accountEmail, controller.signal)
      .then((info) => { if (!controller.signal.aborted) setStatus(info) })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return
        setStatus(null)
        setStatusError(err instanceof Error ? err.message : '无法读取 AI 配置。')
      })
    return () => controller.abort()
  }, [accountEmail, refresh])

  useEffect(() => {
    const check = () => { if (!busy) setRefresh((n) => n + 1) }
    window.addEventListener('focus', check)
    return () => window.removeEventListener('focus', check)
  }, [busy])

  useEffect(() => {
    if (!busy && !result) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [busy, result])

  useEffect(() => {
    const element = preview.current
    if (!element) return
    if (!busy) element.scrollTop = 0
    else if (follow.current) element.scrollTop = element.scrollHeight
  }, [partial, busy])

  function back() {
    if (busy) return
    if (result && !window.confirm('返回后将丢弃本次 AI 结果，导入的原文会保留。确定返回吗？')) return
    onBack()
  }

  async function generate() {
    if (active.current || !canGenerate) return
    const controller = new AbortController()
    active.current = controller
    follow.current = true
    setError('')
    setPartial('')
    let markdown = ''
    try {
      const input = { text, template: template?.content ?? '', instructions: instructions.trim() }
      const response = await aiApi.generate(accountEmail, input, (delta) => {
        if (controller.signal.aborted) return
        markdown += delta
        setPartial(markdown)
      }, controller.signal, status.model_version)
      if (!controller.signal.aborted) setResult({ ...response, markdown })
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '生成失败，请稍后重试。')
    } finally {
      if (active.current === controller) {
        if (controller.signal.aborted) setError('已停止生成。已处理的部分仍可能计费。')
        active.current = null
        setPartial(null)
        setRefresh((value) => value + 1)
      }
    }
  }

  return <dialog className="ai-dialog" ref={dialog} aria-labelledby="ai-title"
    onCancel={(event) => { event.preventDefault(); back() }}>
    <div className="import-heading">
      <h2 id="ai-title"><span aria-hidden="true">✳</span> AI 整理笔记</h2>
      {status && <span className="ai-model">{status.model}</span>}
    </div>
    <p className="ai-file">{filename} · {template?.name || '自动提纲'}</p>
    {tooLong && <p className="note-message note-error" role="alert">
      AI 整理每次最多支持 {count(aiTextLimit)} 个原文字符。请分段导入，或返回直接打开笔记草稿。
    </p>}
    {statusError ? <p className="note-message note-error" role="alert">
      {statusError}<button onClick={() => setRefresh((n) => n + 1)}>重试</button>
    </p> : !status ? <p className="import-help" role="status">正在检查 AI 服务…</p>
      : (!status.configured || remaining === 0) && <div className="ai-setup">
        <strong>{!status.configured ? '尚未配置生成模型' : '当前账号已达到 AI 调用上限'}</strong>
        <p>{!status.configured ? <>请前往<a href="/?page=models" target="_blank" rel="noopener">模型设置</a>添加个人 API Key。</>
          : isAdmin ? <>请前往<a href="/admin" target="_blank" rel="noopener">管理后台</a>调整额度。</> : '请联系管理员调整额度。'}
          也可以返回导入，直接打开原文草稿。</p>
        <button className="note-secondary" onClick={() => setRefresh((n) => n + 1)}>重新检查</button>
      </div>}
    {status?.configured && remaining !== 0 && !tooLong && <>
      <details className="ai-input">
        <summary>查看发送内容 · 原文 {count(textLength)} 字符{template && ' · 含模板'}</summary>
        {template && <><strong>模板</strong><pre>{template.content}</pre></>}
        <strong>原文</strong><pre>{text}</pre>
      </details>
      <div className="ai-label">
        <label htmlFor="ai-instructions">自定义提示词（可选）</label>
        <span>{count(promptLength)} / {count(instructionLimit)}</span>
      </div>
      <textarea id="ai-instructions" rows={3} disabled={busy} value={instructions}
        onChange={(event) => onInstructionsChange(event.target.value)}
        placeholder="默认生成标题、摘要、核心观点和章节目录。也可以写下你的要求，例如重点整理老师举的例子。" />
      {promptLength > instructionLimit && <p className="note-message note-error" role="alert">提示词不能超过 2,000 个字符。</p>}
      <p className="ai-disclosure">将原文、模板和提示词发送至{status.personal ? '个人模型服务（' + status.provider_host + '）' : '阿里云百炼'}，可能产生费用。请确认内容适合发送。</p>
    </>}

    {error && <p role="alert" className="note-message note-error">{error}{result && ' 已保留上次完整结果。'}</p>}
    {(busy || result) && <section className="ai-result" aria-label="生成结果">
      <div className="ai-label">
        <strong role="status">{busy ? '正在生成…' : error ? '上次生成结果' : '生成结果'}</strong>
        {!busy && result && <span>{result.model} · {result.usage
          ? '输入 ' + count(result.usage.prompt_tokens) + ' / 输出 ' + count(result.usage.completion_tokens) + ' Token'
          : '本次用量未返回'}</span>}
      </div>
      <pre className="import-preview" ref={preview} tabIndex={0} onScroll={(event) => {
        const el = event.currentTarget
        follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 36
      }}>{busy ? partial || '正在等待模型响应…' : result?.markdown}</pre>
      {!busy && <label className="ai-attach">
        <input type="checkbox" checked={includeOriginal} onChange={(event) => setIncludeOriginal(event.target.checked)} />
        在草稿末尾附上完整原文
      </label>}
      {!busy && <p className="import-help">请核对 AI 生成的内容。{source && '视频来源会自动加到草稿开头。'}打开草稿后可编辑，保存前不会写入笔记。</p>}
    </section>}
    {status && (status.calls > 0 || remaining !== null) && <p className="ai-usage">
      当前账号累计调用 {count(status.calls)} 次{remaining !== null && `，剩余 ${count(remaining)} 次`}，已统计 {count(status.total_tokens)} Token
      {status.calls > status.metered_calls && '（其中 ' + count(status.calls - status.metered_calls) + ' 次用量缺失或不完整）'}
    </p>}
    <div className="import-actions ai-actions">
      <button type="button" className="note-secondary" disabled={busy} onClick={back}>返回导入</button>
      {busy ? <button type="button" className="note-delete" onClick={() => active.current?.abort()}>停止生成</button> : <>
        {status?.configured && remaining !== 0 && !tooLong && <button type="button" className={result ? 'note-secondary' : 'note-primary'}
          disabled={!canGenerate} onClick={generate}>{error ? '重试生成' : result ? '重新生成' : '发送并生成'}</button>}
        {draft && <button type="button" className="note-primary" onClick={() => onImport({ ...draft, model: result?.model })}>使用结果创建草稿</button>}
      </>}
    </div>
  </dialog>
}
