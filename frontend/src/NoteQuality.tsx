import { useMemo, useRef, useState } from 'react'
import type { VideoSource } from './notesApi'
import { detailNames, reviewNote } from './noteReview'
import { inspectNote, type Check } from './noteDiagnostics'
import './quality.css'

interface Props {
  source: VideoSource
  content: string
  onLocate: (range: Check) => void
  blocked: boolean
}

export default function NoteQuality({ source, content, onLocate, blocked }: Props) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [groups, setGroups] = useState<ReturnType<typeof reviewNote>>([])
  const result = useMemo(() => inspectNote(content, source.timestamps), [content, source.timestamps])
  return <>
    <button className="text-button" type="button" onClick={() => {
      setGroups(reviewNote(content, source.transcript))
      dialog.current?.showModal()
    }}>内容核对{!!result.total && <span className="check-count">{result.total}</span>}</button>
    <dialog className="quality-dialog" ref={dialog} aria-label="内容核对"
      onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}>
      <header><h2>内容核对</h2>
        <button className="text-button" type="button" onClick={() => dialog.current?.close()} aria-label="关闭核对">×</button>
      </header>
      {source.detail && <small>{detailNames[source.detail]} · 提示词 V{source.prompt_version}</small>}
      <div className="check-stats">{result.characters.toLocaleString()} 字 · {result.headings} 个标题 · {result.tables} 张表格</div>
      <h3>排版与完整性</h3>
      <p>{result.total ? '有 ' + result.total + ' 处建议复核。点击可在编辑器中定位，每类最多显示 6 处。'
        : '未发现明显的标题、表格、重复段落或结尾问题。'}</p>
      {result.checks.map(check => <button type="button" className="check-finding"
        key={check.line + check.kind} disabled={blocked} onClick={() => { dialog.current?.close(); onLocate(check) }}>
        <strong>{check.kind} · 第 {check.line} 行</strong>
        <span>{check.message}</span>
        <small>{check.excerpt}</small>
      </button>)}
      {source.transcript && <><h3>对照原文</h3>
        <p>{groups.length ? '以下片段在原文中出现，正文未逐字提及。改写、取舍或转写误差都会影响匹配。每类最多列出 6 项。'
          : '未发现需要逐字核对的数据、术语或案例。仍建议对照原文确认关键结论。'}</p></>}
      {groups.map(group => <section key={group.kind}>
        <h3>{group.kind}</h3>
        {group.items.map(item => <details key={item.label}><summary>{item.label}</summary><p>{item.excerpt}</p></details>)}
      </section>)}
      <footer>在本机比对，不调用模型，不消耗额度。</footer>
    </dialog>
  </>
}
