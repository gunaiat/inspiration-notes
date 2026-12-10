import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { authApi } from './authApi'
import type { Session } from './authApi'

export default function LoginPage({ onLogin }: { onLogin: (session: Session) => void }) {
  const [email, setEmail] = useState('')
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [cooldown, setCooldown] = useState(0)

  useEffect(() => {
    if (cooldown <= 0) return
    const timer = window.setTimeout(() => setCooldown((seconds) => Math.max(0, seconds - 1)), 1000)
    return () => window.clearTimeout(timer)
  }, [cooldown])

  const sendCode = async () => {
    const address = email.trim()
    if (!address) { setError('请输入邮箱地址。'); return }
    setError(''); setNotice(''); setBusy(true)
    try {
      await authApi.requestCode(address)
      setNotice('验证码已发送，请查收邮件。')
      setCooldown(60)
    } catch (err) {
      setError(err instanceof Error ? err.message : '发送失败，请稍后重试。')
    } finally { setBusy(false) }
  }

  const verify = async (event: FormEvent) => {
    event.preventDefault()
    if (!email.trim() || !/^\d{6}$/.test(code)) { setError('请输入邮箱地址和 6 位验证码。'); return }
    setError(''); setNotice(''); setBusy(true)
    try {
      onLogin(await authApi.verifyCode(email.trim(), code))
    } catch (err) {
      setError(err instanceof Error ? err.message : '登录失败，请稍后重试。')
    } finally { setBusy(false) }
  }

  return <main className="auth-screen">
    <section className="auth-card" aria-labelledby="login-title">
      <div className="auth-brand">✳ <strong>灵感笔记</strong></div>
      <p className="eyebrow">YOUR CREATIVE SPACE</p>
      <h1 id="login-title">欢迎回来</h1>
      <p className="auth-subtitle">使用邮箱验证码登录，继续记录你的灵感。</p>
      <form onSubmit={verify}>
        <label htmlFor="login-email">邮箱</label>
        <input id="login-email" type="email" autoComplete="email" maxLength={254} required value={email} disabled={busy} placeholder="you@example.com" onChange={(event) => { setEmail(event.target.value); setNotice('') }} />
        <label htmlFor="login-code">验证码</label>
        <div className="auth-code-row"><input id="login-code" type="text" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} required value={code} disabled={busy} placeholder="6 位验证码" onChange={(event) => setCode(event.target.value)} /><button className="note-secondary" type="button" disabled={busy || cooldown > 0} onClick={sendCode}>{cooldown > 0 ? `${cooldown} 秒后重发` : '发送验证码'}</button></div>
        {error && <p className="auth-error" role="alert">{error}</p>}
        {notice && <p className="auth-notice" role="status">{notice}</p>}
        <button className="note-primary auth-submit" disabled={busy} type="submit">{busy ? '处理中…' : '登录 / 注册'}</button>
      </form>
    </section>
  </main>
}
