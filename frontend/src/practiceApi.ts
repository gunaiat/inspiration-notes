export const kindNames = {
  single: '单选题', multiple: '多选题', judge: '判断题', blank: '填空题', short: '简答题',
}
export const difficulties = { easy: '基础', standard: '标准', challenge: '挑战' }
export type Kind = keyof typeof kindNames
export type Difficulty = keyof typeof difficulties
export type Answers = Record<string, string>
export interface Question {
  id: string
  note_id: string
  title: string
  version: number
  kind: Kind
  question: string
  options: string[]
}
export interface Review extends Question {
  run_id: string
  response: string
  answer: string
  keywords: string[]
  explanation: string
  correct: boolean
}
export interface Paper {
  id: string | null
  questions: Question[]
}
interface Summary {
  id: string
  title: string
  sources: number
  created_at: string
  total: number
}
export interface PracticeHistory {
  papers: (Summary & { model: string; difficulty: Difficulty; attempted: number })[]
  runs: (Summary & { retry: number; correct: number })[]
}
export interface Mistakes { total: number; questions: Review[] }

const letters = 'ABCDEF'
export function chooseLetter(current: string, letter: string) {
  return [...letters].filter(c => c === letter ? !current.includes(c) : current.includes(c)).join('')
}

export function answerText(item: Question, answer: string) {
  if (!answer.trim()) return '未作答'
  if (!item.options.length || !/^[A-F]+$/.test(answer)) return answer
  return [...answer].map(c => c + '. ' + item.options[letters.indexOf(c)]).join('、')
}

export function submission(paper: Paper, responses: Answers) {
  return {
    paper_id: paper.id,
    answers: paper.questions.map(({ id, version }) => ({ id, version, answer: responses[id]?.trim() ?? '' })),
  }
}

function isQuestion(value: unknown): value is Question {
  const q = value as Question
  return !!q && [q.id, q.note_id, q.title, q.question].every(v => typeof v === 'string' && v)
    && Object.hasOwn(kindNames, q.kind) && Number.isSafeInteger(q.version) && q.version >= 0
    && Array.isArray(q.options) && q.options.every(o => typeof o === 'string')
    && (q.kind === 'single' || q.kind === 'multiple' ? q.options.length >= 2 && q.options.length <= 6 : !q.options.length)
}
function isReview(value: unknown): value is Review {
  const q = value as Review
  return isQuestion(q) && typeof q.run_id === 'string' && typeof q.correct === 'boolean' && typeof q.response === 'string'
    && typeof q.answer === 'string' && typeof q.explanation === 'string'
    && Array.isArray(q.keywords) && q.keywords.every(k => typeof k === 'string')
}
function isPaper(value: unknown): value is Paper {
  const p = value as Paper
  return !!p && typeof p.id === 'string' && Array.isArray(p.questions)
    && p.questions.length > 0 && p.questions.every(isQuestion)
}
function isHistory(value: unknown): value is PracticeHistory {
  const h = value as PracticeHistory
  const valid = (s: Summary) => s && [s.id, s.title, s.created_at].every(v => typeof v === 'string')
    && Number.isInteger(s.sources) && Number.isInteger(s.total) && s.total > 0
  return !!h && Array.isArray(h.papers) && Array.isArray(h.runs)
    && h.papers.every(p => valid(p) && Object.hasOwn(difficulties, p.difficulty)
      && typeof p.model === 'string' && Number.isInteger(p.attempted))
    && h.runs.every(r => valid(r) && Number.isInteger(r.retry) && Number.isInteger(r.correct))
}

async function request<T>(account: string, path: string, signal: AbortSignal,
  valid: (value: unknown) => value is T, data?: object, modelVersion?: number, remove = false): Promise<T> {
  signal.throwIfAborted()
  const headers = new Headers({ 'X-Expected-Account': account })
  if (data) headers.set('Content-Type', 'application/json')
  if (modelVersion !== undefined) headers.set('X-Expected-Model-Version', String(modelVersion))
  const response = await fetch('/api/practice' + path, {
    method: remove ? 'DELETE' : data ? 'POST' : 'GET',
    credentials: 'same-origin', cache: 'no-store', headers, signal, body: data && JSON.stringify(data),
  }).catch(() => {
    signal.throwIfAborted()
    throw new Error('连接中断，请重新打开练习确认保存状态。')
  })
  const result = response.status === 204 ? null : await response.json().catch(() => null)
  signal.throwIfAborted()
  if (!response.ok) {
    if (response.status === 401 || result?.detail === 'Account changed') throw new Error('账号状态已变化，请刷新页面。')
    if (result?.detail === 'Model changed') throw new Error('模型配置已变更，请刷新后重新选择。')
    if (typeof result?.detail === 'string' && /[\u3400-\u9fff]/.test(result.detail)) throw new Error(result.detail)
    throw new Error('练习操作失败，请刷新后重试。')
  }
  if (!valid(result)) throw new Error('练习数据不完整，请刷新后重试。')
  return result
}
const isResults = (value: unknown): value is Review[] => Array.isArray(value) && !!value.length && value.every(isReview)

export const practiceApi = {
  history: (account: string, signal: AbortSignal) => request(account, '', signal, isHistory),
  mistakes(account: string, kind: Kind | '', offset: number, signal: AbortSignal) {
    return request(account, '/mistakes?offset=' + offset + (kind ? '&kind=' + kind : ''), signal,
      (value): value is Mistakes => {
        const m = value as Mistakes
        return !!m && Number.isInteger(m.total) && Array.isArray(m.questions) && m.questions.every(isReview)
      })
  },
  create: (account: string, data: object, version: number, signal: AbortSignal) =>
    request(account, '', signal, isPaper, data, version),
  paper: (account: string, id: string, signal: AbortSignal) =>
    request(account, '/' + encodeURIComponent(id), signal, isPaper),
  run: (account: string, id: string, signal: AbortSignal) =>
    request(account, '/runs/' + encodeURIComponent(id), signal, isResults),
  submit: (account: string, paper: Paper, answers: Answers, signal: AbortSignal) =>
    request(account, '/submit', signal, isResults, submission(paper, answers)),
  remove: (account: string, id: string, signal: AbortSignal) =>
    request(account, '/' + encodeURIComponent(id), signal, (value): value is null => value === null, undefined, undefined, true),
}
