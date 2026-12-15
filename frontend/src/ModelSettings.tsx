import { useEffect, useRef, useState, type ClipboardEvent } from 'react'
import {
  bailianAsrModel, canUseSavedAsrKey, canUseSavedKey, deepseekBase, deepseekModels, modelApi, ModelError,
  type AsrChoice, type ModelConfig, type ModelDraft,
} from './modelApi'
import './modelSettings.css'

interface ModelSettingsProps {
  accountEmail: string
  isAdmin: boolean
  onBlockChange: (dirty: boolean, busy: boolean) => void
}

function failure(error: unknown) {
  return error instanceof ModelError ? error : new ModelError('操作失败，请稍后重试。')
}

function Problem({ error, refresh }: { error: ModelError; refresh: () => void }) {
  const session = error.kind === 'session'
  return <p role="alert" className="note-message note-error">
    {error.message}
    <button type="button" onClick={session ? () => window.location.reload() : refresh}>
      {session ? '刷新页面' : '刷新设置'}
    </button>
  </p>
}

interface EditorProps extends ModelSettingsProps {
  initial: ModelConfig
  reload: () => void
}

function asrService(asr?: AsrChoice) {
  return !asr ? 'system' : asr.base_url === undefined ? 'bailian' : 'custom'
}

function ModelEditor({ accountEmail, isAdmin, onBlockChange, initial, reload }: EditorProps) {
  const [saved, setSaved] = useState(initial)
  const [draft, setDraft] = useState<ModelDraft>(saved)
  const [advanced, setAdvanced] = useState(!saved.api_key_set || saved.provider === 'custom')
  const [hasKeyInput, setHasKeyInput] = useState(false)
  const [hasAsrInput, setHasAsrInput] = useState(false)
  const [clear, setClear] = useState(false)
  const [manual, setManual] = useState(false)
  const [models, setModels] = useState<string[]>([])
  const [asrModels, setAsrModels] = useState<string[]>([])
  const [manualAsr, setManualAsr] = useState(false)
  const [pending, setPending] = useState<'save' | 'models' | 'asr' | null>(null)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState<ModelError | null>(null)
  const keyInput = useRef<HTMLInputElement>(null)
  const asrKeyInput = useRef<HTMLInputElement>(null)
  const request = useRef<AbortController | null>(null)
  const busy = !!pending
  const deepseek = draft.provider === 'deepseek'
  const keepKey = canUseSavedKey(saved, draft)
  const { asr } = draft
  const keepAsrKey = asr && canUseSavedAsrKey(saved, asr)
  const changed = draft.enabled !== saved.enabled || clear || (draft.enabled && (
    draft.provider !== saved.provider || draft.base_url !== saved.base_url || draft.model !== saved.model || hasKeyInput
    || asr?.model !== saved.asr?.model || asr?.base_url !== saved.asr?.base_url || hasAsrInput
  ))
  const dirty = changed && error?.kind !== 'session'
  const locked = busy || error?.kind === 'conflict'
  const options = new Set(models.length ? models : deepseek ? deepseekModels : [])
  if (!models.length) {
    if (keepKey) options.add(saved.model)
    if (!manual && draft.model) options.add(draft.model)
  }

  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    onBlockChange(dirty, busy)
    return () => onBlockChange(false, false)
  }, [onBlockChange, dirty, busy])
  useEffect(() => {
    if (!dirty && !busy) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty, busy])

  function refresh() {
    if (!busy && (!dirty || window.confirm('刷新会放弃未保存的模型设置，确定继续吗？'))) reload()
  }

  function resetKey() {
    if (keyInput.current) keyInput.current.value = ''
    setHasKeyInput(false)
    setModels([])
    setClear(false)
  }

  function resetAsrKey() {
    if (asrKeyInput.current) asrKeyInput.current.value = ''
    setHasAsrInput(false)
    setAsrModels([])
  }

  function checkPaste(event: ClipboardEvent<HTMLInputElement>) {
    // Password inputs silently join lines before the API can validate the pasted key.
    if (/[\r\n]/.test(event.clipboardData.getData('text').trim())) {
      event.preventDefault()
      setNotice('')
      setError(new ModelError('API Key 中不能有换行，请只粘贴一行密钥。'))
    }
  }

  function switchSource(enabled: boolean) {
    resetKey()
    resetAsrKey()
    setDraft({ ...saved, enabled })
    setManual(false)
    setAdvanced(!saved.api_key_set || saved.provider === 'custom')
  }

  function switchProvider(provider: ModelDraft['provider']) {
    resetKey()
    const { base_url, model } = provider === saved.provider ? saved
      : provider === 'deepseek' ? { base_url: deepseekBase, model: deepseekModels[0] } : { base_url: '', model: '' }
    setDraft({ ...draft, provider, base_url, model })
    setManual(!model)
    setAdvanced(true)
  }

  function switchAsr(service: string) {
    resetAsrKey()
    const next = service === asrService(saved.asr) ? saved.asr
      : service === 'bailian' ? { model: bailianAsrModel }
      : service === 'custom' ? { base_url: '', model: '' } : undefined
    setDraft({ ...draft, asr: next })
  }

  async function run(action: 'save' | 'models' | 'asr') {
    if (locked || (action === 'save' && !dirty)) return
    if (action === 'save' && clear && !window.confirm('确定清除个人文字和语音识别密钥吗？下次使用时需要重新输入。')) return
    const controller = new AbortController()
    request.current = controller
    setPending(action)
    setNotice('')
    setError(null)
    const key = keyInput.current?.value ?? ''
    const asrKey = asrKeyInput.current?.value ?? ''
    try {
      if (action === 'save') {
        const data = await modelApi.save(accountEmail, saved, draft, key, clear, controller.signal, asrKey)
        if (controller.signal.aborted) return
        resetKey()
        resetAsrKey()
        setSaved(data)
        setDraft(data)
        setManual(false)
        setNotice(clear ? '已清除个人密钥。' : '模型设置已保存。')
      } else if (action === 'asr') {
        if (!asr) return
        const names = await modelApi.asrModels(accountEmail, saved, asr, asrKey, controller.signal)
        if (controller.signal.aborted) return
        setAsrModels(names)
        setManualAsr(!names.includes(asr.model))
        setNotice(names.length ? `已获取 ${names.length} 个模型，请选择支持语音转写的模型。` : '没有可用模型，请手动输入模型 ID。')
      } else {
        const names = await modelApi.models(accountEmail, saved, draft, key, controller.signal)
        if (controller.signal.aborted) return
        setModels(names)
        if (names.length) {
          const model = draft.model || names[0]
          setDraft({ ...draft, model })
          setManual(!names.includes(model))
        }
        setNotice(names.length ? `已获取 ${names.length} 个模型，请从列表中选择。` : '没有可用模型，请手动输入模型 ID。')
      }
    } catch (err) {
      if (controller.signal.aborted) return
      const problem = failure(err)
      if (problem.kind !== 'error') { resetKey(); resetAsrKey() }
      setError(problem)
      if (action !== 'asr') setAdvanced(true)
    } finally {
      if (!controller.signal.aborted) setPending(null)
    }
  }

  if (error?.kind === 'session') return <Problem error={error} refresh={refresh} />
  return <form className="model-form" autoComplete="off" method="post" noValidate
    onChange={() => { setNotice(''); setError(null) }}
    onSubmit={(event) => { event.preventDefault(); void run('save') }}>
    <div className="model-heading">
      <h2 id="model-source">模型来源</h2>
      {!error && <button className="text-button" type="button" disabled={busy} onClick={refresh}>
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M20 4v6h-6M4 20v-6h6M4 9a8.5 8.5 0 0 1 16 1M20 15a8.5 8.5 0 0 1-16-1" />
        </svg>
        刷新设置
      </button>}
    </div>
    <fieldset disabled={locked} aria-labelledby="model-source">
      <div className="model-sources">
        <label>
          <input type="radio" name="source" checked={!draft.enabled} onChange={() => switchSource(false)} aria-label="系统模型" />
          <span><strong>系统模型</strong><small>使用管理员配置的阿里云百炼</small></span>
        </label>
        <label>
          <input type="radio" name="source" checked={draft.enabled} onChange={() => switchSource(true)} aria-label="个人模型" />
          <span><strong>个人模型</strong><small>使用自己的 DeepSeek 或其他兼容服务</small></span>
        </label>
      </div>
      {draft.enabled ? <>
        <div className="model-fields">
          <div className="model-field">
            <label htmlFor="model-provider">服务商</label>
            <select id="model-provider" value={draft.provider} onChange={(event) => switchProvider(event.target.value as ModelDraft['provider'])}>
              <option value="deepseek">DeepSeek</option>
              <option value="custom">自定义（OpenAI 兼容）</option>
            </select>
          </div>
          <div className="model-field">
            <label htmlFor="model-choice">文字模型</label>
            <div className="model-choice">
              <select id="model-choice" value={manual ? '' : draft.model} onChange={(event) => {
                setManual(!event.target.value)
                setDraft({ ...draft, model: event.target.value })
              }}>
                {[...options].map((model) => <option key={model} value={model}>{model}</option>)}
                <option value="">手动输入</option>
              </select>
              <button type="button" className="note-secondary" onClick={() => run('models')}>
                {pending === 'models' ? '获取中…' : '获取模型'}
              </button>
            </div>
            {manual && <input aria-label="模型 ID" value={draft.model} maxLength={200} spellCheck={false}
              placeholder="请输入模型 ID" onChange={(event) => setDraft({ ...draft, model: event.target.value })} />}
          </div>
        </div>
        <button type="button" className="model-advanced" aria-label="高级设置" aria-expanded={advanced} aria-controls="model-connection"
          onClick={() => setAdvanced(!advanced)}>
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="m6 9 6 6 6-6" />
          </svg>
          高级设置
          <small>请求地址与 API Key</small>
        </button>
        <div id="model-connection" className="model-fields" hidden={!advanced}>
          <div className="model-field">
            <label htmlFor="model-url">请求地址</label>
            <input id="model-url" type="url" value={draft.base_url} readOnly={deepseek} maxLength={2048} spellCheck={false}
              placeholder="https://api.example.com/v1" aria-describedby="model-url-help" onChange={(event) => {
                resetKey()
                setDraft({ ...draft, base_url: event.target.value, model: manual ? draft.model : '' })
                setManual(true)
              }} />
            <small id="model-url-help">{deepseek ? 'DeepSeek 使用官方地址，切换到自定义可编辑。' : '填写可信服务商的公网 HTTPS 基址，可含 /v1。'}</small>
          </div>
          <div className="model-field">
            <label htmlFor="model-key">API Key</label>
            <input id="model-key" ref={keyInput} type="password" autoComplete="new-password"
              placeholder={keepKey ? '已保存，留空保留' : '请输入个人 API Key'} aria-describedby="model-key-help"
              onPaste={checkPaste}
              onChange={(event) => { setHasKeyInput(!!event.target.value); setModels([]) }} />
            <small id="model-key-help">{saved.api_key_set && !keepKey ? '更换服务商或地址后，请重新输入密钥。' : '密钥保存后不再显示。切换到系统模型可清除。'}</small>
          </div>
        </div>
        <p className="model-hint">生成时，文稿、模板和提示词会发送给文字模型服务商，费用由你的服务商账号承担。</p>
        <section className="model-asr" aria-labelledby="asr-heading">
          <h3 id="asr-heading">语音识别</h3>
          <p className="model-hint">视频没有公开字幕时，音轨会发送给所选服务进行转写。个人转写使用独立密钥，由对应服务商计费。</p>
          <div className="model-fields">
            <div className="model-field">
              <label htmlFor="asr-provider">转写服务</label>
              <select id="asr-provider" value={asrService(asr)} onChange={(event) => switchAsr(event.target.value)}>
                <option value="system">系统转写</option>
                <option value="bailian">个人百炼（北京）</option>
                <option value="custom">自定义（OpenAI 兼容）</option>
              </select>
              {!asr && <small>{saved.system_configured ? `使用系统百炼模型 ${bailianAsrModel}。` : '管理员尚未配置百炼密钥，可选择个人转写服务。'}
                {saved.asr && ' 保存后将清除个人转写配置。'}</small>}
            </div>
            {asr && <>
              <div className="model-field">
                <label htmlFor="asr-model">语音识别模型</label>
                <div className="model-choice">
                  {asrModels.length > 0
                    ? <select id="asr-model" value={manualAsr ? '' : asr.model} onChange={(event) => {
                      setManualAsr(!event.target.value)
                      setDraft({ ...draft, asr: { ...asr, model: event.target.value } })
                    }}>
                      {asrModels.map((name) => <option key={name} value={name}>{name}</option>)}
                      <option value="">手动输入</option>
                    </select>
                    : <input id="asr-model" value={asr.model} maxLength={200} spellCheck={false}
                      placeholder={asr.base_url === undefined ? bailianAsrModel : '例如 whisper-1'}
                      onChange={(event) => setDraft({ ...draft, asr: { ...asr, model: event.target.value } })} />}
                  {asr.base_url !== undefined && <button type="button" className="note-secondary" onClick={() => run('asr')}>
                    {pending === 'asr' ? '获取中…' : '获取转写模型'}
                  </button>}
                </div>
                {asrModels.length > 0 && manualAsr && <input aria-label="语音识别模型 ID" value={asr.model}
                  maxLength={200} spellCheck={false} placeholder="例如 whisper-1"
                  onChange={(event) => setDraft({ ...draft, asr: { ...asr, model: event.target.value } })} />}
                <small>{asr.base_url === undefined ? '使用支持返回句级时间戳的百炼模型。'
                  : '需支持 /audio/transcriptions 接口并返回 verbose_json.segments 时间段。'}</small>
              </div>
              {asr.base_url !== undefined && <div className="model-field">
                <label htmlFor="asr-url">转写请求地址</label>
                <input id="asr-url" type="url" value={asr.base_url} maxLength={2048} spellCheck={false}
                  placeholder="https://api.example.com/v1" onChange={(event) => {
                    resetAsrKey()
                    setDraft({ ...draft, asr: { ...asr, base_url: event.target.value } })
                  }} />
                <small>填写可信服务商的公网 HTTPS 基址，可含 /v1。</small>
              </div>}
              <div className="model-field">
                <label htmlFor="asr-key">转写 API Key</label>
                <input id="asr-key" ref={asrKeyInput} type="password" autoComplete="new-password"
                  placeholder={keepAsrKey ? '已保存，留空保留' : asr.base_url === undefined ? '请输入北京地域的百炼密钥' : '请输入转写服务密钥'}
                  onPaste={checkPaste} onChange={(event) => { setHasAsrInput(!!event.target.value); setAsrModels([]) }} />
                <small>密钥保存后不再显示。更换转写服务或地址后需重新输入。</small>
              </div>
            </>}
          </div>
        </section>
      </> : <>
        {saved.system_configured
          ? <p className="model-system"><span className="status-dot" /> 系统模型已配置 <strong>{saved.system_model}</strong></p>
          : <p className="model-system unavailable">系统模型尚未配置。请选择个人模型，或{isAdmin
            ? <a href="/admin" target="_blank" rel="noopener">前往管理后台配置</a> : '联系管理员配置'}。</p>}
        {saved.api_key_set && <label className="model-clear">
          <input type="checkbox" aria-label="清除已保存的密钥" checked={clear} onChange={(event) => setClear(event.target.checked)} />
          清除已保存的个人密钥
          <small>不勾选将保留个人配置</small>
        </label>}
      </>}
    </fieldset>
    {error && <Problem error={error} refresh={refresh} />}
    <div className="model-save">
      <p role="status">{notice || (dirty ? '有未保存的修改' : saved.enabled ? '正在使用个人模型' : '已选择系统模型')}</p>
      <button type="submit" className="note-primary" disabled={!dirty || locked}>{pending === 'save' ? '保存中…' : '保存设置'}</button>
    </div>
  </form>
}

export default function ModelSettings(props: ModelSettingsProps) {
  const { accountEmail } = props
  const [revision, setRevision] = useState(0)
  const [loaded, setLoaded] = useState<{ account: string; config: ModelConfig } | null>(null)
  const [error, setError] = useState<ModelError | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    setError(null)
    setLoaded(null)
    modelApi.get(accountEmail, controller.signal)
      .then((config) => { if (!controller.signal.aborted) setLoaded({ account: accountEmail, config }) })
      .catch((err) => { if (!controller.signal.aborted) setError(failure(err)) })
    return () => controller.abort()
  }, [accountEmail, revision])

  function reload() { setRevision((value) => value + 1) }
  return <div className="model-settings">
    <div className="heading-row">
      <div>
        <p className="eyebrow">MODEL SETTINGS <span>✳</span></p>
        <h1>模型设置</h1>
        <p className="subtitle">选择整理笔记的文字模型和无字幕视频的语音识别服务。</p>
      </div>
    </div>
    {error ? <Problem error={error} refresh={reload} /> : loaded?.account === accountEmail
      ? <ModelEditor key={accountEmail} {...props} initial={loaded.config} reload={reload} />
      : <p className="notes-empty" role="status">正在加载模型设置…</p>}
    <p className="model-footnote">系统模型和个人模型都受账号累计调用上限约束。获取模型列表会向相应服务商发送该服务的密钥。</p>
  </div>
}
