import type { ReactNode } from 'react'

export default function NoteTitle({ children, model }: { children: ReactNode; model?: string | null }) {
  return <div className="note-heading">
    <h2>{children}</h2>
    {model && <span className="note-model" title={'生成模型 · ' + model}>{model}</span>}
  </div>
}
