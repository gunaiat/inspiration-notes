import { useRef, useState } from 'react'
import type { VideoSource } from './notesApi'
import { detailNames, reviewNote } from './noteReview'
import './quality.css'

export default function NoteQuality({ source, content }: { source: VideoSource; content: string }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [groups, setGroups] = useState<ReturnType<typeof reviewNote>>([])
  if (!source.transcript) return null
  return <>
    <button className="text-button" type="button" onClick={() => {
      setGroups(reviewNote(content, source.transcript))
      dialog.current?.showModal()
    }}>内容核对</button>
    <dialog className="quality-dialog" ref={dialog} aria-label="内容核对"
      onKeyDown={event => { if (event.key === 'Escape') event.stopPropagation() }}>
      <header><h2>内容核对</h2>
        <button className="text-button" type="button" onClick={() => dialog.current?.close()} aria-label="关闭核对">×</button>
      </header>
      {source.detail && <small>{detailNames[source.detail]} · 提示词 V{source.prompt_version}</small>}
      <p>以下片段在原文中出现，正文未逐字提及。改写、取舍或转写误差都会影响匹配。每类最多列出 6 项，供你回看原文。</p>
      {!groups.length && <p role="status">未发现需要逐字核对的数据、术语或案例。仍建议对照原文确认关键结论。</p>}
      {groups.map(group => <section key={group.kind}>
        <h3>{group.kind}</h3>
        {group.items.map(item => <details key={item.label}><summary>{item.label}</summary><p>{item.excerpt}</p></details>)}
      </section>)}
      <footer>在本机比对，不调用模型，不消耗额度。</footer>
    </dialog>
  </>
}
