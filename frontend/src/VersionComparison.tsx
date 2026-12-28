import { useMemo, useState } from 'react'
import { NoteBody } from './NoteReader'
import { noteSections, type NoteSection } from './noteSections'
import { compareLines, changedText, mergeChapter, type Side } from './versionDiff'

interface Comparison {
  current: string
  reference: string
}
export type ApplyChapter = (content: string, range: { start: number; end: number }) => void

function DiffText({ item, other }: { item?: Side; other?: Side }) {
  if (!item) return <div aria-hidden="true" />
  const highlight = !!other && other.text !== item.text && item.text.length + other.text.length <= 20_000
  const [before, middle, after] = highlight ? changedText(item.text, other.text) : [item.text]
  return <div>
    <small aria-hidden="true">{item.number}</small>
    <span>{before}{middle && <mark>{middle}</mark>}{after}</span>
  </div>
}

const pageSize = 180
export function DiffView({ current, reference }: Comparison) {
  const { rows, counts } = useMemo(() => compareLines(current, reference), [current, reference])
  const [changes, setChanges] = useState(false)
  const [page, setPage] = useState(0)
  const visible = changes ? rows.filter(row => row.status !== 'same') : rows
  const pages = Math.ceil(visible.length / pageSize)
  if (!counts.added && !counts.changed && !counts.removed) return <div className="version-empty">两版正文相同。</div>
  return <>
    <div className="version-legend">
      <span className="old">− 移除 {counts.removed}</span>
      <span className="new">+ 新增 {counts.added}</span>
      <span className="change">修改 {counts.changed}</span>
      <label><input type="checkbox" checked={changes} onChange={e => { setPage(0); setChanges(e.currentTarget.checked) }} />仅看差异</label>
      {pages > 1 && <div>
        <button className="text-button" disabled={!page} onClick={() => setPage(page - 1)}>上一页</button>
        {page + 1} / {pages}
        <button className="text-button" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>下一页</button>
      </div>}
    </div>
    <div className="version-scroll diff-view" key={page + '-' + changes}>
      {visible.slice(page * pageSize, (page + 1) * pageSize).map(({ left, right, status }, index) =>
        <div className={'diff-row ' + status} key={index}>
          <DiffText item={left} other={right} />
          <DiffText item={right} other={left} />
        </div>)}
    </div>
  </>
}

export function ProseView({ current, reference }: Comparison) {
  return <div className="version-columns prose-view">
    {[current, reference].map((value, i) => <article className="note-reader" key={i}>
      {value.trim() ? <NoteBody content={value} /> : <p className="notes-empty">正文为空</p>}
    </article>)}
  </div>
}

function chapters(text: string) {
  const headings = noteSections(text)
  if (headings.length) return headings
  const start = /^视频来源：<[^>\n]+>\s*/.exec(text)?.[0].length ?? 0
  return text.slice(start).trim() ? [{ title: '全部正文', level: 1, start, end: text.length }] : []
}

function options(all: NoteSection[]) {
  return all.map((section, i) => <option value={i} key={i}>
    {i + 1} · {'　'.repeat(section.level - 1)}{section.title.slice(0, 100)}
  </option>)
}

export function MergeView({ current, reference, onMerge }: Comparison & { onMerge: ApplyChapter }) {
  const targets = useMemo(() => chapters(current), [current])
  const sources = useMemo(() => chapters(reference), [reference])
  const [source, setSource] = useState(0)
  const [target, setTarget] = useState(-1)
  const [error, setError] = useState('')
  if (!sources.length) return <div className="version-empty">对照版本没有可合并的正文。</div>
  const selected = sources[source], into = targets[target]
  const addition = reference.slice(selected.start, selected.end)
  const replaced = into ? current.slice(into.start, into.end) : ''
  function apply() {
    try {
      const result = mergeChapter(current, reference, selected, into)
      if (result.content === current) return setError('合并前后正文相同。')
      onMerge(result.content, result)
    } catch (err) { setError(err instanceof Error ? err.message : '合并失败，请更换章节。') }
  }
  return <>
    <div className="version-columns merge-controls">
      <label>写入当前草稿
        <select value={target} onChange={event => { setTarget(Number(event.target.value)); setError('') }}>
          <option value={-1}>追加到正文末尾</option>
          <optgroup label="替换以下章节及子章节">{options(targets)}</optgroup>
        </select>
      </label>
      <label>从对照版本选取
        <select value={source} onChange={event => { setSource(Number(event.target.value)); setError('') }}>
          {options(sources)}
        </select>
      </label>
    </div>
    <div className="version-columns prose-view" key={source + '/' + target}>
      <article className="note-reader">{into ? <NoteBody content={replaced} />
        : <div className="version-empty">保留当前正文，所选章节将追加在末尾。</div>}</article>
      <article className="note-reader"><NoteBody content={addition} /></article>
    </div>
    <div className="merge-footer">
      {error ? <span role="alert">{error}</span> : <span>包含子章节。合并后可继续编辑，点击保存才会生效。</span>}
      <button className="note-primary" onClick={apply}>{into ? '替换草稿章节' : '追加到草稿'}</button>
    </div>
  </>
}
