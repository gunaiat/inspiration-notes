import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import type { ChatInput } from './chatApi'
import { findSelection } from './noteSections'
import { captureSelection } from './AnnotationTools'
import type { Anchor } from './annotationsApi'

const actions = {
  解释: '用通俗的话解释这段文字，结合上下文举一个例子。',
  总结: '提炼这段文字的核心观点和依据。',
  翻译: '把这段文字翻译成中文。如果原文是中文，请译成英文。',
  扩写: '结合笔记和原文补充这段文字的细节，避免编造事实。',
}

interface Quote {
  selection: string
  editable: boolean
  left: number
  top: number
  bodyRange?: Range
}

export default function QuoteActions({ onSelect, content, onEdit, onAnnotate }: {
  onSelect: (input: ChatInput) => void
  content: string
  onEdit: (range: { start: number; end: number }) => void
  onAnnotate: (anchor: Anchor, text: string) => void
}) {
  const [quote, setQuote] = useState<Quote>()
  useEffect(() => {
    const hide = () => setQuote(undefined)
    function track() {
      const picked = document.getSelection()
      if (!picked?.rangeCount || picked.isCollapsed) return hide()
      const range = picked.getRangeAt(0)
      const node = range.commonAncestorContainer
      const element = node instanceof Element ? node : node.parentElement
      if (!element?.closest('.reading-surface .note-reader, .reading-surface .source-text ol')) return hide()
      let selection = picked.toString().trim()
      if (element.closest('.source-text ol')) {
        if (element.closest('.cue-jump, .cue-edit')) return hide()
        const fragment = range.cloneContents()
        fragment.querySelectorAll('.cue-jump, .cue-edit').forEach(control => control.remove())
        const lines = Array.from(fragment.querySelectorAll('li'), item => item.textContent?.trim())
        selection = (lines.length ? lines.join('\n') : fragment.textContent ?? '').trim()
      }
      if (!selection) return hide()
      const rect = range.getBoundingClientRect()
      const top = rect.top >= 58 ? rect.top - 52 : Math.min(rect.bottom + 8, window.innerHeight - 52)
      const margin = Math.min(195, window.innerWidth / 2)
      const left = Math.max(margin, Math.min(rect.left + rect.width / 2, window.innerWidth - margin))
      const editable = !!element.closest('.note-reader') && !element.closest('.note-heading, a')
      const bodyRange = element.closest('.annotation-body') && selection.length <= 4000 ? range.cloneRange() : undefined
      setQuote({ selection, editable, left, top, bodyRange })
    }
    document.addEventListener('selectionchange', track)
    window.addEventListener('resize', hide)
    document.addEventListener('scroll', hide, true)
    return () => {
      document.removeEventListener('selectionchange', track)
      window.removeEventListener('resize', hide)
      document.removeEventListener('scroll', hide, true)
    }
  }, [])

  useEffect(() => {
    if (!quote) return
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault()
        setQuote(undefined)
      }
    }
    document.addEventListener('keydown', escape)
    return () => document.removeEventListener('keydown', escape)
  }, [quote])

  if (!quote) return null
  const range = quote.editable && findSelection(content, quote.selection)
  return createPortal(<div role="group" aria-label="选中文字操作" className="quote-actions"
    style={{ top: quote.top, left: quote.left }} onMouseDown={event => event.preventDefault()}>
    {quote.bodyRange && <button type="button" onClick={() => {
      const captured = captureSelection(quote.bodyRange!)
      document.getSelection()?.removeAllRanges()
      setQuote(undefined)
      if (captured) onAnnotate(captured.anchor, captured.text)
    }}>划线批注</button>}
    {range && <button onClick={() => {
      document.getSelection()?.removeAllRanges()
      setQuote(undefined)
      onEdit(range)
    }}>AI 编辑</button>}
    {quote.selection.length > 4000 ? !range && <span>请选取 4,000 字以内的内容</span> :
      Object.entries(actions).map(([label, question]) => <button key={label} type="button" onClick={() => {
        onSelect({ question, selection: quote.selection })
        document.getSelection()?.removeAllRanges()
        setQuote(undefined)
      }}>{label}</button>)}
  </div>, document.body)
}
