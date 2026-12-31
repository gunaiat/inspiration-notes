import { useEffect, useRef, useState } from 'react'
import StudyGenerator, { type StudyInput } from './StudyGenerator'
import { formatDate } from './library'
import { answerText, chooseLetter, difficulties, kindNames, practiceApi,
  type Answers, type Difficulty, type Kind, type Mistakes, type Paper, type PracticeHistory,
  type Question, type Review } from './practiceApi'
import './practice.css'

interface Props {
  account: string
  mistakes: boolean
  initialNoteIds?: string[]
  initialCourseId?: string
  onOpen: (noteId: string) => void
  onBlockChange: (dirty: boolean, busy: boolean) => void
  hidden: boolean
}

const allKinds = Object.keys(kindNames) as Kind[]
const message = (err: unknown) => err instanceof Error ? err.message : '练习服务暂不可用。'

function QuestionInput({ item, value, change }: {
  item: Question; value: string; change: (value: string) => void
}) {
  if (item.kind === 'short') return <>
    <textarea autoComplete="off" aria-label="简答题答案" rows={5} maxLength={3000} value={value}
      onChange={e => change(e.target.value)} placeholder="写下你的理解和关键概念…" />
    <small>交卷后按参考答案中的关键词估分，命中至少三分之二视为答对。请对照解析复核。</small>
  </>
  if (item.kind === 'blank') return <input type="text" autoComplete="off" aria-label="填空题答案" value={value}
    maxLength={3000} onChange={e => change(e.target.value)} placeholder="填写答案，注意大小写" />
  const multiple = item.kind === 'multiple'
  const options = item.kind === 'judge' ? ['正确', '错误'] : item.options
  return <div className="pr-choices" role="group" aria-label={kindNames[item.kind] + '选项'}>
    {options.map((text, i) => {
      const letter = item.kind === 'judge' ? text : 'ABCDEF'[i]
      const checked = multiple ? value.includes(letter) : value === letter
      return <label key={letter} data-active={checked}>
        <input type={multiple ? 'checkbox' : 'radio'} name={item.id} checked={checked}
          onChange={() => change(multiple ? chooseLetter(value, letter) : letter)} />
        {item.kind !== 'judge' && <b>{letter}</b>}<span>{text}</span>
      </label>
    })}
  </div>
}

function TakePaper({ paper, answers, update, submit, close }: {
  paper: Paper; answers: Answers; update: (answers: Answers) => void; submit: () => void; close: () => void
}) {
  const [index, setIndex] = useState(0)
  const questions = paper.questions
  const item = questions[index]
  const done = questions.filter(q => answers[q.id]?.trim()).length
  const change = (answer: string) => update({ ...answers, [item.id]: answer })
  const remaining = questions.length - done
  return <section className="pr-panel pr-sheet">
    <div className="pr-row">
      <h2>{paper.id ? '正在作答' : '错题重练'}</h2>
      <span role="status">已答 {done} / {questions.length} 题</span>
      <button className="text-button pr-push" onClick={close}>退出作答</button>
    </div>
    <div className="pr-numbers" role="group" aria-label="题号">
      {questions.map((q, i) => <button key={q.id} data-done={!!answers[q.id]?.trim()}
        aria-label={'第 ' + (i + 1) + ' 题' + (answers[q.id]?.trim() ? '，已答' : '，未答')}
        aria-current={index === i ? 'step' : undefined} onClick={() => setIndex(i)}>{i + 1}</button>)}
    </div>
    <div className="pr-question">
      <span className="pr-tag">{kindNames[item.kind]}</span>
      <h3>{index + 1}. {item.question}</h3>
      <QuestionInput key={item.id} item={item} value={answers[item.id] || ''} change={change} />
    </div>
    <div className="pr-row">
      <button className="note-secondary" disabled={index === 0} onClick={() => setIndex(index - 1)}>上一题</button>
      <button className="note-secondary" disabled={index === questions.length - 1} onClick={() => setIndex(index + 1)}>下一题</button>
      <button className="note-primary pr-push" disabled={!done} onClick={() => {
        if (!remaining || window.confirm('还有 ' + remaining + ' 题未作答，交卷后会记为错题。确定交卷吗？')) submit()
      }}>交卷评分</button>
    </div>
  </section>
}

function Feedback({ item, onOpen }: { item: Review; onOpen: Props['onOpen'] }) {
  return <div className="pr-feedback">
    {item.options.length > 0 && <ol type="A">{item.options.map((option, i) => <li key={i}>{option}</li>)}</ol>}
    <p data-wrong={!item.correct}><b>你的答案</b>{answerText(item, item.response)}</p>
    <p><b>参考答案</b>{answerText(item, item.answer)}</p>
    {!!item.keywords.length && <p><b>评分关键词</b>{item.keywords.join('、')}（命中至少三分之二视为答对，仅供参考）</p>}
    <p><b>解析</b>{item.explanation}</p>
    <button className="text-button" onClick={() => onOpen(item.note_id)}>查看原笔记 · {item.title} ↗</button>
  </div>
}

function Results({ items, onOpen, close, retry, back }: {
  items: Review[]; onOpen: Props['onOpen']; close: () => void; retry?: (items: Review[]) => void; back: string
}) {
  const wrong = items.filter(q => !q.correct)
  const [onlyWrong, setOnlyWrong] = useState(false)
  const correct = items.length - wrong.length
  return <>
    <section className="pr-panel pr-row pr-score">
      <strong>{Math.round(correct / items.length * 100)}<small> 分</small></strong>
      <div><h2>答对 {correct} / {items.length} 题</h2>
        <small>{wrong.length ? '本次错题 ' + wrong.length + ' 道，可在错题本中重练。' : '全部答对，继续保持！'}</small>
      </div>
      <div className="pr-row pr-push">
        {wrong.length > 0 && retry && <button className="note-primary" onClick={() => retry(wrong)}>重练错题</button>}
        <button className="note-secondary" onClick={close}>返回{back}</button>
      </div>
    </section>
    <div className="pr-row pr-tools"><h2>答案解析</h2>
      {!!wrong.length && <label className="pr-push"><input type="checkbox" checked={onlyWrong}
        onChange={e => setOnlyWrong(e.target.checked)} /> 只看错题</label>}
    </div>
    {items.map((q, i) => onlyWrong && q.correct ? null : <article className="pr-panel" key={q.id}>
      <div className="pr-row"><span className="pr-tag">{kindNames[q.kind]}</span>
        <strong data-wrong={!q.correct}>{q.correct ? '答对' : q.response ? '答错' : '未作答'}</strong></div>
      <h3>{i + 1}. {q.question}</h3>
      <Feedback item={q} onOpen={onOpen} />
    </article>)}
  </>
}

function WrongList({ list, kind, offset, select, onOpen, retry }: {
  list?: Mistakes; kind: Kind | ''; offset: number; select: (kind: Kind | '', offset: number) => void
  onOpen: Props['onOpen']; retry: (questions: Review[]) => void
}) {
  return <>
    <div className="pr-row pr-tools">
      <h2>待巩固{list && ' · ' + list.total + ' 题'}</h2>
      <select aria-label="筛选题型" value={kind} onChange={e => select(e.target.value as Kind | '', 0)}>
        <option value="">全部题型</option>
        {allKinds.map(k => <option key={k} value={k}>{kindNames[k]}</option>)}
      </select>
      {list && !!list.total && <button className="note-primary pr-push"
        onClick={() => retry(list.questions)}>{list.total > 20 ? '重练本页' : '全部重练'}</button>}
    </div>
    {!list ? <p role="status">正在读取错题…</p> : !list.total ? <div className="pr-panel pr-empty">
      <svg aria-hidden="true" width="62" height="62" viewBox="0 0 64 64" fill="none" strokeWidth="2" stroke="#73957e">
        <rect x="12" y="8" width="37" height="48" rx="6" fill="#f2f7ef" />
        <path d="M21 20h19m-19 8h15m-15 8h8" strokeLinecap="round" />
        <circle cx="46" cy="44" r="13" fill="#fff" /><path d="m40 44 4 4 8-9" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      <h2>{kind ? '这个题型暂无错题' : '暂无待巩固的题目'}</h2>
      <p>在「智能练习」中交卷后，错题会自动收录到这里。重练答对即可移出。</p>
    </div> : <>
      <p className="pr-help">仅保留最近一次答错的题目。答对后自动移出，重练不消耗 AI 额度。</p>
      {list.questions.map((q, i) => <article key={q.id} className="pr-panel">
        <div className="pr-row"><span className="pr-tag">{kindNames[q.kind]}</span>
          <span className="pr-source">{q.title}</span>
          <button className="note-secondary pr-push" onClick={() => retry([q])}>重新作答</button>
        </div>
        <h3>{offset + i + 1}. {q.question}</h3>
        <details><summary>上次作答与解析</summary><Feedback item={q} onOpen={onOpen} /></details>
      </article>)}
      {list.total > 20 && <div className="pr-row pr-pages">
        <button className="note-secondary" disabled={!offset} onClick={() => select(kind, offset - 20)}>上一页</button>
        <span>{offset / 20 + 1} / {Math.ceil(list.total / 20)}</span>
        <button className="note-secondary" disabled={offset + 20 >= list.total}
          onClick={() => select(kind, offset + 20)}>下一页</button>
      </div>}
    </>}
  </>
}

function History({ data, open, remove }: {
  data: PracticeHistory; open: (id: string, run: boolean) => void; remove: (id: string) => void
}) {
  const [runs, setRuns] = useState(false)
  const [size, setSize] = useState(10)
  const items = runs ? data.runs : data.papers
  if (!data.papers.length) return null
  return <section className="pr-panel pr-history">
    <div className="pr-row">
      <div className="pr-toggle" role="group" aria-label="练习记录">
        <button aria-pressed={!runs} onClick={() => { setRuns(false); setSize(10) }}>我的练习 · {data.papers.length}</button>
        <button aria-pressed={runs} onClick={() => { setRuns(true); setSize(10) }}>作答记录 · {data.runs.length}</button>
      </div>
      <small className="pr-push">重复练习不消耗 AI 额度</small>
    </div>
    {!items.length && <p className="pr-help">交卷后可以在这里回看每次作答的分数和解析。</p>}
    {items.slice(0, size).map(row => {
      const run = 'correct' in row
      return <div className="pr-row pr-record" key={row.id}>
        <div>
          <h3>{run && !!row.retry && '错题重练 · '}{row.title}{row.sources > 1 && ' 等 ' + row.sources + ' 篇'}</h3>
          <small>{formatDate(row.created_at)} · {row.total} 题 · {run
            ? '答对 ' + row.correct + ' 题' : difficulties[row.difficulty] + ' · ' + row.model}</small>
        </div>
        {run && <strong>{Math.round(row.correct / row.total * 100)} 分</strong>}
        <button className="note-secondary" onClick={() => open(row.id, run)}>
          {run ? '查看解析' : row.attempted ? '再练一次' : '开始作答'}</button>
        {!run && <button className="text-button" onClick={() => remove(row.id)}>删除</button>}
      </div>
    })}
    {items.length > size && <button className="text-button" onClick={() => setSize(n => n + 10)}>加载更多</button>}
  </section>
}

export default function PracticePage({ account, mistakes, initialNoteIds, initialCourseId, onOpen, onBlockChange, hidden }: Props) {
  const [history, setHistory] = useState<PracticeHistory>()
  const [wrong, setWrong] = useState<Mistakes>()
  const [filter, setFilter] = useState<Kind | ''>('')
  const [offset, setOffset] = useState(0)
  const [refresh, setRefresh] = useState(0)
  const [show, setShow] = useState(!!initialNoteIds?.length || !!initialCourseId)
  const [kinds, setKinds] = useState<Kind[]>(['single'])
  const [difficulty, setDifficulty] = useState<Difficulty>('standard')
  const [paper, setPaper] = useState<Paper>()
  const [answers, setAnswers] = useState<Answers>({})
  const [results, setResults] = useState<{ items: Review[]; fresh: boolean }>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const job = useRef<AbortController | null>(null)
  const returning = useRef(false)
  const top = useRef<HTMLFieldSetElement>(null)
  const dirty = !!paper && Object.values(answers).some(value => value.trim())
  const browsing = !paper && !results
  const generator = show || history?.papers.length === 0

  useEffect(() => () => job.current?.abort(), [])
  useEffect(() => {
    if (hidden) return
    onBlockChange(dirty, busy)
    return () => onBlockChange(false, false)
  }, [busy, dirty, hidden, onBlockChange])
  // The source reader can delete a note. Re-query the run on return so its
  // linked questions and score disappear together with the note.
  useEffect(() => {
    if (hidden) { returning.current = !!results; return }
    if (!results || !returning.current) return
    const controller = new AbortController()
    const { signal } = controller
    practiceApi.run(account, results.items[0].run_id, signal).then(items => {
      if (!signal.aborted) {
        returning.current = false
        setResults({ ...results, items })
      }
    }).catch(() => {
      if (!signal.aborted) {
        returning.current = false
        setResults(undefined)
      }
    })
    return () => controller.abort()
  }, [account, hidden, results])
  useEffect(() => {
    if (hidden || !browsing) return
    const controller = new AbortController()
    const { signal } = controller
    setError('')
    if (mistakes) {
      setWrong(undefined)
      practiceApi.mistakes(account, filter, offset, signal).then(data => {
        if (signal.aborted) return
        if (offset > 0 && !data.questions.length) setOffset(0)
        else setWrong(data)
      }).catch(err => { if (!signal.aborted) setError(message(err)) })
    } else {
      practiceApi.history(account, signal).then(data => {
        if (!signal.aborted) setHistory(data)
      }).catch(err => { if (!signal.aborted) setError(message(err)) })
    }
    return () => controller.abort()
  }, [account, hidden, mistakes, filter, offset, refresh, browsing])

  function focusStart() {
    requestAnimationFrame(() => top.current?.scrollIntoView({ block: 'start' }))
  }
  function openPaper(next: Paper) {
    setError('')
    setPaper(next)
    setAnswers({})
    setResults(undefined)
    setShow(false)
    focusStart()
  }
  function back() {
    if (dirty && !window.confirm('退出后本次未提交的答案会丢失，确定退出吗？')) return
    setPaper(undefined)
    setResults(undefined)
    setAnswers({})
    setError('')
    focusStart()
  }
  async function request(action: (signal: AbortSignal) => Promise<void>) {
    if (job.current || busy) return
    const controller = new AbortController()
    job.current = controller
    setError('')
    setBusy(true)
    try {
      await action(controller.signal)
    } catch (err) {
      if (!controller.signal.aborted) setError(message(err))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      job.current = null
    }
  }
  async function generate(input: StudyInput, version: number, signal: AbortSignal) {
    setBusy(true)
    try {
      const next = await practiceApi.create(account, { ...input, kinds, difficulty }, version, signal)
      if (!signal.aborted) openPaper(next)
    } finally { setBusy(false) }
  }
  const retry = (questions: Review[]) => openPaper({ id: null, questions })
  const remove = (id: string) => {
    if (!window.confirm('永久删除这份练习和关联的作答记录、错题？原笔记会保留。')) return
    void request(async signal => {
      await practiceApi.remove(account, id, signal)
      setRefresh(n => n + 1)
    })
  }
  const open = (id: string, run: boolean) => void request(async signal => {
    if (run) {
      setResults({ items: await practiceApi.run(account, id, signal), fresh: false })
      focusStart()
    } else openPaper(await practiceApi.paper(account, id, signal))
  })
  return <fieldset ref={top} className="practice" disabled={busy} hidden={hidden}>
    {error && <p className="note-message note-error" role="alert">{error}
      {browsing && <button onClick={() => setRefresh(n => n + 1)}>刷新</button>}</p>}
    {paper ? <TakePaper paper={paper} answers={answers} update={setAnswers} close={back}
      submit={() => void request(async signal => {
        const items = await practiceApi.submit(account, paper, answers, signal)
        setPaper(undefined)
        setResults({ items, fresh: true })
        focusStart()
      })} />
      : results ? <Results items={results.items} onOpen={onOpen} close={back}
        back={mistakes ? '错题本' : '智能练习'} retry={results.fresh ? retry : undefined} />
      : mistakes ? (!error || wrong) && <WrongList list={wrong} kind={filter} offset={offset}
        select={(kind, start) => { setFilter(kind); setOffset(start) }} retry={retry} onOpen={onOpen} />
      : !history && !generator ? !error && <p role="status">正在读取练习…</p> : <>
        <div className="pr-row pr-tools">
          <h2>{generator ? '创建练习' : '练习与回顾'}</h2>
          {!!history?.papers.length && <button className={generator ? 'text-button pr-push' : 'note-primary pr-push'}
            onClick={() => setShow(!generator)}>{generator ? '收起设置' : '＋ 创建练习'}</button>}
        </div>
        {generator && <section className="pr-panel"><StudyGenerator account={account} initialNoteIds={initialNoteIds} initialCourseId={initialCourseId}
          kind="practice" disabled={busy} onGenerate={generate} minCount={Math.max(1, kinds.length)}
          invalid={!kinds.length ? '请至少选择一种题型。' : ''}>
          <div className="pr-row pr-options" role="group" aria-label="选择题型">
            <strong>题型</strong>
            {allKinds.map(k => <label key={k} data-active={kinds.includes(k)}>
              <input type="checkbox" checked={kinds.includes(k)} onChange={e =>
                setKinds(e.target.checked ? [...kinds, k] : kinds.filter(v => v !== k))} />{kindNames[k]}
            </label>)}
          </div>
          <div className="pr-row pr-options" role="group" aria-label="难度">
            <strong>难度</strong>
            <div className="pr-toggle">
              {(Object.keys(difficulties) as Difficulty[]).map(key => <button key={key} type="button"
                aria-pressed={key === difficulty} onClick={() => setDifficulty(key)}>{difficulties[key]}</button>)}
            </div>
          </div>
        </StudyGenerator></section>}
        {history && <History data={history} open={open} remove={remove} />}
      </>}
  </fieldset>
}
