import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type RefObject } from 'react'
import { aiApi } from './aiApi'
import { requestAnalysis } from './noteAnalysisApi'
import { buildOutlineRequest, layoutMap, mapTree, pageSize, readMindMapResult,
  type MapBox, type MapHeading, type MapResult } from './mindMapData'
import { downloadMap } from './mindMapExport'
import type { Note } from './notesApi'
import './mindMap.css'

interface Props {
  account: string
  note: Note
  sections: MapHeading[]
  onJump: (section: number) => void
  onBusy: (busy: boolean) => void
}

type Layout = ReturnType<typeof layoutMap>
const colors = [
  ['#80af95', '#e5f2e9', '#24533e'], ['#87a8d0', '#e9f1fd', '#365a88'],
  ['#d2a361', '#fdf1dc', '#88591f'], ['#a194cd', '#f1edfd', '#604f91'],
  ['#76b4b8', '#e5f4f4', '#255e61'], ['#d89583', '#fbeee9', '#924e3e'],
]

function icon(path: string) {
  return <svg aria-hidden="true" viewBox="0 0 24 24" width="17" height="17" fill="none"
    stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d={path} /></svg>
}
const star = 'm10 4 2.3 6.2L19 13l-6.7 2.6L10 22l-2.5-6.4L1 13l6.5-2.8L10 4ZM19 2v6m-3-3h6'

function activate(event: KeyboardEvent, callback: () => void) {
  if (event.key === 'Enter' || event.key === ' ') {
    event.preventDefault()
    callback()
  }
}

interface DrawingProps {
  layout: Layout
  collapsed: Set<string>
  onJump: Props['onJump']
  onFold: (id?: string) => void
}

function edge({ from, to }: Layout['links'][number], compact: boolean) {
  if (compact) {
    const start = from.x - from.width / 2 + 16
    return 'M' + start + ' ' + (from.y + from.height / 2) + ' V' + (to.y - 10) + ' q0 10 10 10 h10'
  }
  const start = from.x + to.side * from.width / 2
  const end = to.x - to.side * to.width / 2
  const mid = (start + end) / 2
  return 'M' + start + ' ' + from.y + ' C' + mid + ' ' + from.y + ' ' + mid + ' ' + to.y + ' ' + end + ' ' + to.y
}

// Keep the tree stable while panning. All visual attributes are inline so
// downloaded diagrams display identically without the app's stylesheets.
const Drawing = memo(function Drawing({ layout, collapsed, onJump, onFold }: DrawingProps) {
  return <>
    {layout.links.map(link => <path key={link.to.node.id} fill="none" d={edge(link, layout.compact)}
      stroke={colors[link.to.color % colors.length][0]} strokeWidth={link.to.depth === 1 ? 2.4 : 1.6} />)}
    {layout.boxes.map(({ node, badge, depth, x, y, width, height, lines, size, color, side }, index) => {
      const [accent, tint, ink] = colors[color % colors.length]
      const root = depth === 0
      const main = depth === 1 && !node.point
      const folded = collapsed.has(node.id)
      const jump = () => onJump(node.section)
      const label = node.label.replace(/[\x00-\x1f\ufffe\uffff]/g, ' ')
      const provenance = badge && badge.label + '，未经原文核实'
      return <g key={node.id} data-box={index} transform={'translate(' + x + ' ' + y + ')'}>
        <g className="mm-node" tabIndex={0} role="button" aria-label={'阅读「' + label + '」'}
          aria-description={provenance}
          onClick={jump} onKeyDown={event => activate(event, jump)}>
          <title>{provenance ? label + '（' + provenance + '）' : label}</title>
          <rect x={-width / 2} y={-height / 2} rx={root ? 15 : 10} width={width} height={height}
            fill={root ? '#315e4c' : main ? tint : 'white'} stroke={root ? '#254d3d' : accent}
            strokeWidth={main ? 1.4 : 1} strokeOpacity={main ? .9 : .72} />
          {badge && <g transform={'translate(0 ' + (18 - height / 2) + ')'}>
            <rect x="-34" y="-10" width="68" height="20" rx="6" fill={tint} />
            <path fill={ink} d="M-22 -6 Q-21 -1 -16 0 Q-21 1 -22 6 Q-23 1 -28 0 Q-23 -1 -22 -6" />
            <text x="7" y="4.2" fontSize="12" fontWeight="650" fill={ink} textAnchor="middle">{badge.label}</text>
          </g>}
          <text fontSize={size} fill={root ? 'white' : main ? ink : '#30463d'}
            fontWeight={root || main ? 650 : node.point ? 400 : 500} textAnchor="middle">
            {lines.map((line, i) => <tspan key={i} x={0}
              y={(i - (lines.length - 1) / 2) * (size + 7) + size * .35 + (badge?.height ?? 0) / 2}>{line}</tspan>)}
          </text>
        </g>
        {!root && !!node.children.length && <g className="mm-fold" tabIndex={0} role="button"
          aria-expanded={!folded} aria-label={(folded ? '展开' : '收起') + '「' + label + '」'}
          transform={'translate(' + side * (width / 2 + 10) + ' 0)'} onClick={() => onFold(node.id)}
          onKeyDown={event => activate(event, () => onFold(node.id))}>
          <circle r="15" fill="transparent" />
          <circle r="10" fill="white" stroke={accent} strokeWidth="1.5" />
          <path d={folded ? 'M-4 0H4M0 -4V4' : 'M-4 0H4'} stroke={ink} strokeWidth="1.5" strokeLinecap="round" />
        </g>}
      </g>
    })}
  </>
})

type XY = { x: number; y: number }
type Size = { width: number; height: number }
interface Camera extends XY { scale: number }
function zoom(view: Camera, factor: number, center: XY): Camera {
  const scale = Math.min(3, Math.max(Math.min(view.scale, .1), factor * view.scale))
  return { scale, x: center.x - (center.x - view.x) * scale / view.scale,
    y: center.y - (center.y - view.y) * scale / view.scale }
}

function Canvas({ diagram, full, onFull, size, onSize, ...drawing }: DrawingProps & {
  diagram: RefObject<SVGSVGElement | null>; full: boolean; onFull: () => void
  size: Size; onSize: (size: Size) => void
}) {
  const { layout, collapsed, onFold } = drawing
  const host = useRef<HTMLDivElement>(null)
  const [camera, move] = useState<Camera>()
  const pointers = useRef(new Map<number, XY>())
  const center = { x: size.width / 2, y: size.height / 2 }
  const fit = Math.min(Math.max(1, size.width - 58) / layout.width, Math.max(1, size.height - 44) / layout.height, 1.3)
  const initial = layout.compact ? Math.min(Math.max(.75, fit), Math.max(.7, (size.width - 58) / layout.width)) : Math.max(.7, fit)
  const focus: XY = fit < .7 && !layout.compact ? layout.boxes[0] : { x: layout.width / 2, y: layout.height / 2 }
  const view = camera ?? { scale: initial, x: center.x - focus.x * initial,
    y: layout.compact ? Math.max(20, center.y - focus.y * initial) : center.y - focus.y * initial }
  const change = (factor: number) => move(zoom(view, factor, center))
  const fitMap = () => move({ scale: fit, x: center.x - layout.width * fit / 2, y: center.y - layout.height * fit / 2 })
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([{ contentRect: { width, height } }]) => {
      if (width && height && (width !== size.width || height !== size.height)) onSize({ width, height })
    })
    observer.observe(host.current!)
    return () => observer.disconnect()
  }, [size, onSize])
  useLayoutEffect(() => { move(undefined) }, [layout, size])
  useEffect(() => {
    const canvas = host.current!
    function wheel(event: WheelEvent) {
      event.preventDefault()
      const rect = canvas.getBoundingClientRect()
      const cursor = { x: event.clientX - rect.left, y: event.clientY - rect.top }
      move(current => zoom(current ?? view, Math.exp(-Math.sign(event.deltaY) * .14), cursor))
    }
    canvas.addEventListener('wheel', wheel, { passive: false })
    return () => canvas.removeEventListener('wheel', wheel)
  }, [view])
  function follow(box: MapBox) {
    const x = box.x * view.scale + view.x
    const y = box.y * view.scale + view.y
    const gap = box.width * view.scale / 2 + 20
    const pad = box.height * view.scale / 2 + 8
    if (x < gap || x > size.width - gap || y < pad || y > size.height - pad)
      move({ ...view, x: view.x + center.x - x, y: view.y + center.y - y })
  }
  return <>
    <div className="mm-frame" ref={host}>
      <svg ref={diagram} className="mm-diagram" role="group" aria-label="章节导图"
        fontFamily="system-ui, 'Microsoft YaHei', 'PingFang SC', sans-serif"
        onFocus={event => {
          const target = event.target as SVGElement
          if (target.matches(':focus-visible')) {
            const index = target.parentElement?.getAttribute('data-box')
            if (index) follow(layout.boxes[Number(index)])
          }
        }}
        onPointerDown={event => {
          if (!event.button) {
            pointers.current.set(event.pointerId, { x: event.clientX, y: event.clientY })
            if (pointers.current.size > 1) for (const id of pointers.current.keys()) event.currentTarget.setPointerCapture(id)
          }
        }}
        onPointerMove={event => {
          const { pointerId, clientX: x, clientY: y, currentTarget: svg } = event
          const previous = pointers.current.get(pointerId)
          if (!previous || !event.buttons) return
          const dx = x - previous.x, dy = y - previous.y
          if (!svg.hasPointerCapture(pointerId)) {
            if (Math.hypot(dx, dy) < 4) return
            svg.setPointerCapture(pointerId)
          }
          const other = Array.from(pointers.current.values()).find(p => p !== previous)
          pointers.current.set(pointerId, { x, y })
          if (other) {
            const before = Math.max(1, Math.hypot(previous.x - other.x, previous.y - other.y))
            const rect = svg.getBoundingClientRect()
            const pivot = { x: other.x - rect.left, y: other.y - rect.top }
            const factor = Math.hypot(x - other.x, y - other.y) / before
            move(c => zoom(c ?? view, factor, pivot))
          } else move(c => ({ ...view, x: (c ?? view).x + dx, y: (c ?? view).y + dy }))
        }}
        onPointerUp={event => pointers.current.delete(event.pointerId)}
        onPointerCancel={event => pointers.current.delete(event.pointerId)}
        onPointerLeave={event => pointers.current.delete(event.pointerId)}>
        <g transform={'translate(' + view.x + ' ' + view.y + ') scale(' + view.scale + ')'}>
          <Drawing {...drawing} />
        </g>
      </svg>
    </div>
    <div className="mm-dock">
      <button type="button" aria-label="缩小" title="缩小" onClick={() => change(1 / 1.25)}>{icon('M5 12h14')}</button>
      <button type="button" className="mm-scale" aria-label="重置到原始大小" title="重置到原始大小"
        onClick={() => change(1 / view.scale)}>{Math.round(view.scale * 100)}%</button>
      <button type="button" aria-label="放大" title="放大" onClick={() => change(1.25)}>{icon('M5 12h14M12 5v14')}</button>
      <i />
      <button type="button" aria-label="适应画布" title="适应画布" onClick={fitMap}>
        {icon('M3 9V4h5m8 0h5v5m0 6v5h-5M8 20H3v-5M8 9h8v6H8z')}<span>适应画布</span>
      </button>
      {(!!collapsed.size || layout.boxes.some(b => b.depth && b.node.children.length > 0)) &&
        <button type="button" onClick={() => onFold()}>{collapsed.size ? '全部展开' : '收起分支'}</button>}
      <i />
      <button type="button" aria-label={full ? '退出全屏' : '全屏查看'} title={full ? '退出全屏' : '全屏查看'} onClick={onFull}>
        {icon(full ? 'M3 8h5V3m8 0v5h5m0 8h-5v5m-8 0v-5H3' : 'M3 9V3h6m6 0h6v6m0 6v6h-6M9 21H3v-6')}
      </button>
    </div>
  </>
}

export default function MindMap({ account, note, sections, onJump, onBusy }: Props) {
  const [size, setSize] = useState({ width: 0, height: 0 })
  const [page, setPage] = useState(0)
  const pages = Math.ceil(sections.length / pageSize)
  const [result, setResult] = useState<MapResult>()
  const [showPoints, setShowPoints] = useState(false)
  const [collapsed, setCollapsed] = useState(new Set<string>())
  const [full, setFull] = useState(false)
  const [status, setStatus] = useState('')
  const [error, setError] = useState('')
  const job = useRef<AbortController | null>(null)
  const modal = useRef<HTMLDialogElement>(null)
  const diagram = useRef<SVGSVGElement>(null)
  const tree = useMemo(() => mapTree(note.title, sections, showPoints && result ? result.points : [], page),
    [note.title, sections, showPoints, result, page])
  const compact = size.width < 620
  const layout = useMemo(() => layoutMap(tree, collapsed, compact), [tree, collapsed, compact])
  useLayoutEffect(() => {
    if (full) modal.current!.showModal()
  }, [full])
  useEffect(() => () => {
    if (job.current) {
      job.current.abort()
      onBusy(false)
    }
  }, [onBusy])

  function fold(id?: string) {
    const next = new Set(collapsed)
    if (!id) setCollapsed(next.size ? new Set() : new Set(tree.children.filter(n => n.children.length).map(n => n.id)))
    else {
      if (next.has(id)) next.delete(id)
      else next.add(id)
      setCollapsed(next)
    }
  }

  async function generate() {
    if (job.current) return
    const controller = new AbortController()
    const { signal } = controller
    job.current = controller
    onBusy(true)
    setError('')
    setStatus('正在确认模型…')
    try {
      const status = await aiApi.status(account, signal)
      signal.throwIfAborted()
      if (!status.configured) throw new Error('请先在「模型设置」配置文字模型。章节导图仍可免费使用。')
      if (status.call_limit !== null && status.calls >= status.call_limit) throw new Error('AI 额度已用完。章节导图仍可免费使用。')
      if (!window.confirm('将章节标题和笔记正文节选发送给 ' + status.model +
        ' 提炼知识点？\n计 1 次 AI 额度，服务商可能另行计费。结果仅在本次阅读中保留。')) return
      setStatus('正在提炼知识点…')
      const request = buildOutlineRequest(sections)
      const raw = await requestAnalysis('mindmap', account, note, { headings: request.headings }, status.model_version, signal)
      signal.throwIfAborted()
      const next = readMindMapResult(raw, request)
      setResult(next)
      setShowPoints(true)
      setPage(Math.max(0, Math.floor(next.points[0].section / pageSize)))
      setCollapsed(new Set())
    } catch (err) {
      if (!signal.aborted) setError(err instanceof Error ? err.message : '知识点提炼失败，请重试。')
    } finally {
      job.current = null
      onBusy(false)
      setStatus('')
    }
  }

  async function save(format: 'png' | 'svg') {
    if (!diagram.current) return
    setError('')
    try {
      await downloadMap(diagram.current, layout, format, note.title + (pages > 1 ? '-第' + (page + 1) + '页' : ''))
    } catch {
      setError('无法导出图片，请收起部分分支或改用 SVG 格式。')
    }
  }

  const panel = <section className="mind-map" aria-label="思维导图">
    <div className="mm-tools">
      <div className="mm-mode">
        {result ? <button type="button" aria-pressed={showPoints} onClick={() => {
          setShowPoints(!showPoints)
          setCollapsed(new Set())
        }}>{showPoints ? '隐藏知识点' : '显示知识点'}</button> : <span>{sections.length} 个章节</span>}
        <button type="button" className="mm-ai" disabled={!!status || !note.content.trim()} onClick={generate}>
          {icon(star)}{result ? '重新提炼' : 'AI 提炼知识点'}
        </button>
      </div>
      {pages > 1 && <div className="mm-pages">
        <button type="button" aria-label="上一页" disabled={!page} onClick={() => setPage(page - 1)}>‹</button>
        {page + 1} / {pages}
        <button type="button" aria-label="下一页" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>›</button>
      </div>}
      <div className="mm-save" title="导出当前页所有已展开的节点">
        <span>导出</span>
        <button type="button" aria-label="导出 PNG" onClick={() => save('png')}>PNG</button>
        <button type="button" aria-label="导出 SVG" onClick={() => save('svg')}>SVG</button>
      </div>
    </div>
    {status ? <div className="mm-notice" role="status">{status}
      <button type="button" onClick={() => job.current?.abort()} title="停止后已发出的请求仍可能计费">停止</button></div>
      : error ? <div className="mm-notice" role="alert">{error}
        <button type="button" onClick={() => setError('')}>关闭</button></div>
      : !sections.length && !showPoints && <div className="mm-notice">正文没有章节标题。添加 Markdown 标题可自动生成分支，也可以用 AI 提炼知识点。</div>}
    {showPoints && result && <div className="mm-notice" role="note">
      AI 提炼的 {result.points.length} 个知识点未经原文核实，请对照正文确认。{result.partial && '本次仅参考了部分内容。'}
    </div>}
    <Canvas layout={layout} diagram={diagram} size={size} onSize={setSize} full={full} collapsed={collapsed} onFold={fold}
      onFull={() => setFull(!full)} onJump={index => { setFull(false); onJump(index) }} />
    <p className="mm-hint">拖动平移 · 滚轮或双指缩放 · 点击节点阅读正文</p>
  </section>
  return full ? <dialog ref={modal} className="mm-full" aria-label="全屏思维导图"
    onCancel={() => setFull(false)} onKeyDown={event => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        setFull(false)
      }
    }}>{panel}</dialog> : panel
}
