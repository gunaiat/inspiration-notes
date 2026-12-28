import { useEffect, useRef, useState } from 'react'
import { defaults, layouts, preferencesApi, tableModes, type Preferences, type WritingStyle } from './generationPreferences'
import { detailNames } from './noteReview'
import './generationPreferences.css'

const choices = [
  ['explain_terms', '术语解释', '首次出现时简要解释，保留原文拼写'],
  ['annotate_code', '代码注释', '保留原始代码，补充关键步骤的说明'],
  ['keep_examples', '保留案例', '保留具体过程与结果，关闭后合并相似案例'],
  ['timestamps', '章节时间戳', '仅在与字幕匹配的章节标题后标记时间'],
  ['summary', '开头摘要', '用一小段话概括核心问题和结论'],
  ['conclusion', '结尾总结', '在文末梳理可执行的要点'],
] as const

function Choices<T extends string>({ label, items, value, set }: {
  label: string; items: Record<T, string>; value: T; set: (next: T) => void
}) {
  return <div className="writer-options">
    <strong>{label}</strong>
    <div role="group" aria-label={label}>
      {(Object.keys(items) as T[]).map(key => <button key={key} type="button" aria-pressed={value === key}
        onClick={() => set(key)}>{items[key]}</button>)}
    </div>
  </div>
}

interface Props {
  account: string
  initial: Preferences
  canSave: boolean
  onApply: (preferences: Preferences, saved: boolean) => void
  onClose: () => void
}

export default function GenerationPreferencesDialog({ account, initial, canSave, onApply, onClose }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [draft, setDraft] = useState(initial)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const style = draft.writing
  const update = (patch: Partial<WritingStyle>) => setDraft({ ...draft, writing: { ...style, ...patch } })

  useEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])

  async function save() {
    setSaving(true)
    setError('')
    try { onApply(await preferencesApi.save(account, draft), true) }
    catch (err) {
      setError(err instanceof Error ? err.message : '偏好保存失败，请重试。')
      setSaving(false)
    }
  }

  return <dialog ref={dialog} className="writer-dialog" aria-labelledby="writer-title"
    onCancel={event => { event.preventDefault(); if (!saving) onClose() }}>
    <header>
      <div><h2 id="writer-title">生成偏好 <small>V3</small></h2>
        <p>设置下一篇或整批笔记的写法。保存为默认后，本账号下次会自动使用。</p></div>
      <button type="button" className="text-button" aria-label="关闭生成偏好" disabled={saving} onClick={onClose}>×</button>
    </header>
    <fieldset disabled={saving}>
      <Choices label="详细程度" items={detailNames} value={draft.detail} set={detail => setDraft({ ...draft, detail })} />
      <Choices label="排版风格" items={layouts} value={style.layout} set={layout => update({ layout })} />
      <Choices label="表格使用" items={tableModes} value={style.tables} set={tables => update({ tables })} />
      <div className="writer-toggles">
        {choices.map(([key, name, hint]) =>
          <label key={key}>
            <span><strong>{name}</strong><small>{hint}</small></span>
            <input type="checkbox" role="switch" aria-label={name} checked={style[key]}
              onChange={event => update({ [key]: event.target.checked })} />
          </label>)}
      </div>
      <p>精华速读不单列摘要和总结。更改偏好后会重新检查缓存，不会自动发起生成。</p>
    </fieldset>
    {error && <p role="alert">{error}</p>}
    <footer>
      <button type="button" className="text-button" disabled={saving}
        onClick={() => setDraft({ ...defaults, revision: draft.revision })}>恢复推荐值</button>
      <button type="button" className="note-secondary" disabled={saving} onClick={() => onApply(draft, false)}>本次应用</button>
      <button type="button" className="note-primary" disabled={saving || !canSave} onClick={() => void save()}
        title={canSave ? undefined : '请先重新读取账号偏好'}>{saving ? '保存中…' : '保存为默认'}</button>
    </footer>
  </dialog>
}
