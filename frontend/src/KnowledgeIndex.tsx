import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { knowledgeApi, type IndexStatus } from './knowledgeApi'

interface Props {
  account: string
  reload: number
  onReady: (signal: AbortSignal) => void
}

// Keep the index independent of the chat request. A slow or unavailable local
// model must never block a keyword search, a conversation or navigation.
export function KnowledgeIndex({ account, reload, onReady }: Props) {
  const [index, setIndex] = useState<IndexStatus>()
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const retry = useRef(false)
  const reportReady = useEffectEvent(onReady)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let timer: number | undefined
    async function check(retryFailed = false) {
      try {
        const result = await knowledgeApi.index(account, signal, retryFailed)
        if (signal.aborted) return
        setIndex(result)
        setError('')
        if (result.status === 'indexing') {
          timer = window.setTimeout(check, 1500)
        } else if (result.status === 'ready') {
          reportReady(signal)
        }
      } catch (err) {
        if (!signal.aborted) setError(err instanceof Error ? err.message : '无法读取语义索引进度。')
      }
    }
    void check(retry.current)
    retry.current = false
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [account, reload, attempt])

  function recheck() {
    // Only an explicit retry can enqueue failed passages. Polls and refocusing
    // the window always request status without resubmitting the work.
    retry.current = !error
    setError('')
    setIndex(undefined)
    setAttempt(n => n + 1)
  }

  if (error) return <div className="kb-index" role="status" data-state="error">
    <span>{error}</span><button onClick={recheck}>重新检查</button>
  </div>
  if (!index) return <div className="kb-index" role="status">正在检查语义索引…</div>
  const { status, model, total, ready, failed, message } = index
  if (status === 'empty') return null
  return <div className="kb-index" data-state={status} role="status" title={'本机向量模型 · ' + model}>
    {status === 'ready' ? <>
      <svg width="16" height="16" viewBox="0 0 20 20" fill="none" aria-hidden="true">
        <circle cx="10" cy="10" r="10" fill="#e0f1e6" />
        <path d="m5.8 10.2 2.8 2.9 5.8-6" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      语义检索已就绪 · {total} 个片段
    </> : status === 'indexing' ? <>
      <progress aria-label="语义索引进度" max={total || 1} value={ready} />
      <span>正在建立语义索引 · {ready} / {total} 个片段</span>
      <span>未就绪的范围暂用关键词检索</span>
    </> : <>
      {status === 'failed'
        ? <span>{failed} / {total} 个片段索引失败，相关范围暂用关键词检索。</span>
        : <span>{message || '语义索引暂不可用，已切换到关键词检索。'}</span>}
      <button onClick={recheck}>{status === 'failed' ? '重试失败项' : '重新检查'}</button>
    </>}
  </div>
}
