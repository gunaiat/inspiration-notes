import { useEffect, useRef, useState, type FormEvent } from 'react'
import { authApi, type Session } from './authApi'

interface LoginProps {
  admin: boolean
  onLogin: (session: Session) => void
}

export function AdminAccessDenied({ email, onLoggedOut }: { email: string; onLoggedOut: () => void }) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function logout() {
    setBusy(true)
    try {
      await authApi.logout(email)
      onLoggedOut()
    } catch (err) {
      setError(err instanceof Error ? err.message : '退出失败，请重试。')
      setBusy(false)
    }
  }

  return <main className="auth-screen">
    <section className="auth-card">
      <h1>需要管理员权限</h1>
      <p className="auth-subtitle">当前账号 {email} 无权访问管理后台。</p>
      {error && <p className="auth-error" role="alert">{error}</p>}
      <button type="button" className="note-primary" disabled={busy} onClick={logout}>退出并切换账号</button>
      <a className="auth-link" href="/">返回工作台</a>
    </section>
  </main>
}

export default function LoginPage({ admin, onLogin }: LoginProps) {
  const [mode, setMode] = useState<'login' | 'register' | 'setup' | 'checking'>(admin ? 'checking' : 'login')
  const [email, setEmail] = useState('')
  const emailField = useRef<HTMLInputElement>(null)
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [cooldown, setCooldown] = useState(0)
  const registering = mode === 'register'
  const setup = mode === 'setup'

  useEffect(() => {
    if (!admin) return
    let active = true
    authApi.setupRequired()
      .then((required) => { if (active) setMode(required ? 'setup' : 'login') })
      .catch(() => { if (active) setError('无法检查管理员状态，请刷新页面重试。') })
    return () => { active = false }
  }, [admin])

  useEffect(() => {
    if (cooldown <= 0) return
    const timer = window.setTimeout(() => setCooldown((seconds) => seconds - 1), 1000)
    return () => window.clearTimeout(timer)
  }, [cooldown])

  function switchMode(next: 'login' | 'register') {
    if (next === mode) return
    setMode(next)
    setCode('')
    setPassword('')
    setError('')
    setNotice('')
  }

  async function sendCode() {
    if (!emailField.current?.reportValidity()) return
    setError('')
    setNotice('')
    setBusy(true)
    try {
      const delivery = await authApi.requestCode(email.trim())
      setNotice(delivery === 'console' ? '本地调试模式，请在后端日志查看验证码。' : '请查收邮件，验证码 10 分钟内有效。')
      setCooldown(60)
    } catch (err) {
      setError(err instanceof Error ? err.message : '发送失败，请稍后重试。')
    } finally { setBusy(false) }
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy) return
    if (!password.trim() || Array.from(password).length < 8) {
      setError('密码至少需要 8 个字符，不能全为空格。')
      return
    }
    setError('')
    setNotice('')
    setBusy(true)
    try {
      const address = email.trim()
      if (setup) onLogin(await authApi.setupAdmin(address, password, token.trim()))
      else if (registering) onLogin(await authApi.register(address, code, password))
      else onLogin(await authApi.login(address, password))
    } catch (err) {
      setError(err instanceof Error ? err.message : '操作失败，请稍后重试。')
    } finally { setBusy(false) }
  }

  if (mode === 'checking') return <main className="auth-screen">
    {error ? <p className="auth-error" role="alert">{error}</p> : <p role="status">正在检查管理员状态…</p>}
  </main>

  return <main className="auth-screen">
    <section className="auth-card" aria-labelledby="login-title">
      <div className="brand auth-brand">
        <div className="brand-mark" aria-hidden="true">✳</div>
        <div><strong>灵感笔记</strong><span>INSPIRATION NOTES</span></div>
      </div>
      <h1 id="login-title">{setup ? '创建首位管理员' : admin ? '管理员登录' : registering ? '注册账号' : '欢迎回来'}</h1>
      {setup && <p className="auth-subtitle">使用未注册的邮箱。初始化凭证已写入后端数据库旁的文件，默认路径为 <code>backend/data/notes.sqlite3.setup-token</code>。完成后凭证失效。</p>}
      {!admin && <div className="auth-modes" role="group" aria-label="账号操作">
        <button type="button" aria-pressed={!registering} disabled={busy} onClick={() => switchMode('login')}>密码登录</button>
        <button type="button" aria-pressed={registering} disabled={busy} onClick={() => switchMode('register')}>邮箱注册</button>
      </div>}
      <form onSubmit={submit}>
        <label htmlFor="login-email">邮箱</label>
        <input id="login-email" ref={emailField} name="email" type="email" autoComplete="username" maxLength={254} required value={email} disabled={busy} placeholder="you@example.com" onChange={(event) => {
          setEmail(event.target.value)
          setCode('')
          setNotice('')
          setError('')
        }} />
        {registering && <>
          <label htmlFor="login-code">验证码</label>
          <div className="auth-code-row">
            <input id="login-code" type="text" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} required value={code} disabled={busy} placeholder="6 位验证码" onChange={(event) => setCode(event.target.value)} />
            <button className="note-secondary" type="button" disabled={busy || cooldown > 0} onClick={sendCode}>{cooldown > 0 ? `${cooldown} 秒后重发` : '发送验证码'}</button>
          </div>
          {notice && <p className="auth-notice" role="status">{notice}</p>}
        </>}
        {setup && <>
          <label htmlFor="setup-token">初始化凭证</label>
          <input id="setup-token" type="password" autoComplete="off" required value={token} disabled={busy} placeholder="粘贴本机凭证文件中的内容" onChange={(event) => setToken(event.target.value)} />
        </>}
        <label htmlFor="login-password">密码</label>
        <input id="login-password" name="password" type="password" autoComplete={mode === 'login' ? 'current-password' : 'new-password'} minLength={8} maxLength={128} required value={password} disabled={busy} placeholder={mode === 'login' ? '请输入密码' : '设置 8 至 128 位密码'} onChange={(event) => setPassword(event.target.value)} />
        {error && <p className="auth-error" role="alert">{error}</p>}
        <button className="note-primary auth-submit" disabled={busy} type="submit">{busy ? '处理中…' : setup ? '创建管理员并登录' : registering ? '注册并登录' : '登录'}</button>
      </form>
      {!admin && <p className="auth-hint">{registering ? '旧账号使用原邮箱验证并设置密码，即可保留已有数据。' :
        <>之前用验证码登录？<button type="button" disabled={busy} onClick={() => switchMode('register')}>首次设置密码</button></>}</p>}
      <a className="auth-link" href={admin ? '/' : '/admin'}>{admin ? '返回用户登录' : '管理后台'}</a>
    </section>
  </main>
}
