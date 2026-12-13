import { useEffect, useRef, useState } from 'react'
import { AdminError, adminApi, type AdminOverview, type AdminSettings, type AdminUser, maxCallLimit } from './adminApi'
import { ApiError, authApi } from './authApi'
import './admin.css'

const pages = {
  overview: ['数据概览', 'OVERVIEW'],
  users: ['用户管理', 'USERS'],
  settings: ['系统设置', 'SETTINGS'],
  events: ['操作记录', 'ACTIVITY'],
}
type Page = keyof typeof pages
const icons = {
  spark: <path d="M12 2.5 13.9 8l5.6 1.9-5.6 1.9-1.9 5.6-1.9-5.6-5.6-1.9L10.1 8 12 2.5Z M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15Z" />,
  overview: <><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></>,
  users: <><circle cx="9" cy="8" r="4" /><path d="M2 20v-1a7 5 0 0 1 14 0v1M16 4.5a4 4 0 0 1 0 7M18 15q4 1 4 5" /></>,
  settings: <><circle cx="8" cy="7" r="3" /><circle cx="16" cy="17" r="3" /><path d="M3 7h2m6 0h10M3 17h10m6 0h2" /></>,
  events: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>,
  notes: <><rect x="5" y="3" width="14" height="18" rx="2" /><path d="M8.5 8h7M8.5 12h7M8.5 16h4" /></>,
  files: <path d="M3 18V6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18" />,
  mail: <><rect x="3" y="5" width="18" height="14" rx="2" /><path d="m4 6 8 7 8-7" /></>,
  back: <path d="M20 12H4m5-5-5 5 5 5" />,
  refresh: <path d="M20 4v6h-6M4 20v-6h6M4 9a8.5 8.5 0 0 1 16 1M20 15a8.5 8.5 0 0 1-16-1" />,
}

function Icon({ name }: { name: keyof typeof icons }) {
  return <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{icons[name]}</svg>
}

const format = (value: number) => value.toLocaleString('zh-CN')
const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const message = (error: unknown) => error instanceof AdminError ? error.message : '操作失败，请稍后重试。'

function Events({ events }: Pick<AdminOverview, 'events'>) {
  if (!events.length) return <p className="admin-panel admin-empty">还没有操作记录。保存设置或更新账号后，记录会显示在这里。</p>
  return <ol className="admin-panel admin-list">
    {events.map((item, index) => <li key={index}>
      <span className="admin-event-icon"><Icon name={item.action === 'settings_saved' ? 'settings' : 'users'} /></span>
      <div><strong>{item.actor}</strong>{item.action === 'settings_saved' ? ' 保存了系统设置' : <> 更新了账号 <strong>{item.target}</strong></>}</div>
      <time dateTime={new Date(item.created_at * 1000).toISOString()}>{date.format(item.created_at * 1000)}</time>
    </li>)}
  </ol>
}

function Overview({ data, navigate }: { data: AdminOverview; navigate: (page: Page) => void }) {
  const metrics = [
    ['users', '用户总数', data.users.length],
    ['notes', '笔记总数', data.note_count],
    ['files', '文件总数', data.file_count],
  ] as const
  return <>
    <dl className="admin-metrics">{metrics.map(([icon, label, value]) =>
      <div className="admin-panel" key={icon}>
        <dt><span className={'action-icon admin-' + icon}><Icon name={icon} /></span>{label}</dt>
        <dd>{format(value)}</dd>
      </div>)}
    </dl>
    <section className="admin-usage">
      <h2><Icon name="spark" /> AI 累计用量</h2>
      <dl>
        <div><dt>调用次数</dt><dd>{format(data.users.reduce((sum, user) => sum + user.calls, 0))}</dd></div>
        <div><dt>已记录 Token</dt><dd>{format(data.users.reduce((sum, user) => sum + user.total_tokens, 0))}</dd></div>
      </dl>
      <button className="note-secondary" onClick={() => navigate('users')}>管理用户额度</button>
    </section>
    <div className="section-heading">
      <h2>最近操作</h2>
      <button className="text-button" onClick={() => navigate('events')}>查看全部 →</button>
    </div>
    <Events events={data.events.slice(0, 4)} />
  </>
}

interface UsersProps {
  account: string
  users: AdminUser[]
  onSaved: () => void
}

function UserDialog({ account, user, onSaved, onClose }: Omit<UsersProps, 'users'> & { user: AdminUser; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [active, setActive] = useState(user.is_active)
  const [limit, setLimit] = useState(String(user.ai_call_limit ?? ''))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const value = limit === '' ? null : Number(limit)
  const changed = active !== user.is_active || value !== user.ai_call_limit
  useEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])

  async function save() {
    if (busy || !changed) return
    setBusy(true)
    setError('')
    try {
      await adminApi.updateUser(account, user, active, value)
      onSaved()
    } catch (err) {
      setError(message(err))
      setBusy(false)
    }
  }

  return <dialog ref={dialog} className="transcript-dialog admin-dialog" aria-labelledby="user-title"
    onCancel={(event) => { event.preventDefault(); if (!busy) onClose() }}>
    <form onSubmit={(event) => { event.preventDefault(); void save() }}>
      <h2 id="user-title">编辑用户</h2>
      <p className="import-source">{user.email}</p>
      <label className="admin-check">
        <input type="checkbox" checked={active} disabled={busy || user.is_admin} onChange={(event) => setActive(event.target.checked)} />
        {user.is_admin ? '管理员账号始终启用' : '启用账号'}
      </label>
      {!active && <p className="admin-warning">禁用后，该用户会立即退出，重新启用前无法登录。</p>}
      <label className="admin-field">AI 累计调用上限
        <input type="number" min="0" max={maxCallLimit} step="1" placeholder="不限" value={limit}
          disabled={busy} onChange={(event) => setLimit(event.target.value)} />
      </label>
      <p className="import-help">已调用 {format(user.calls)} 次。留空表示不限，填 0 停用 AI 整理。</p>
      {value !== null && value > 0 && value <= user.calls && <p className="admin-warning">已达此上限，保存后无法再调用 AI。</p>}
      {error && <p className="note-message note-error" role="alert">{error}</p>}
      <div className="import-actions">
        <button type="button" className="note-secondary" disabled={busy} onClick={onClose}>取消</button>
        <button className={user.is_active && !active ? 'note-delete' : 'note-primary'} disabled={busy || !changed}>
          {busy ? '保存中…' : user.is_active && !active ? '确认禁用' : '保存修改'}
        </button>
      </div>
    </form>
  </dialog>
}

function Users({ account, users, onSaved }: UsersProps) {
  const [editing, setEditing] = useState<AdminUser | null>(null)
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('')
  const matches = users.filter((user) => user.email.toLowerCase().includes(query.trim().toLowerCase())
    && (!status || user.is_active === (status === 'active')))
  return <section className="admin-panel">
    <div className="admin-filters">
      <input type="search" placeholder="搜索邮箱" aria-label="搜索邮箱" value={query} onChange={(event) => setQuery(event.target.value)} />
      <select aria-label="账号状态" value={status} onChange={(event) => setStatus(event.target.value)}>
        <option value="">全部状态</option><option value="active">已启用</option><option value="inactive">已禁用</option>
      </select>
      <span>共 {format(matches.length)} 位用户</span>
    </div>
    {!matches.length ? <p className="admin-empty">没有匹配的用户。</p> :
      <ul className="admin-list">{matches.map((user) => <li className="admin-user" key={user.id}>
        <div>
          <strong>{user.email}</strong>
          <small>{user.is_admin ? '管理员' : '普通用户'} · {date.format(user.created_at * 1000)} 注册</small>
        </div>
        <span className={user.is_active ? 'admin-badge' : 'admin-badge muted'}>{user.is_active ? '已启用' : '已禁用'}</span>
        <div>AI 调用 {format(user.calls)} / {user.ai_call_limit === null ? '不限' : format(user.ai_call_limit)}
          <small>{format(user.total_tokens)} Token</small>
        </div>
        <button className="note-secondary" aria-label={'编辑 ' + user.email} onClick={() => setEditing(user)}>编辑</button>
      </li>)}</ul>}
    {editing && <UserDialog account={account} user={editing} onClose={() => setEditing(null)} onSaved={onSaved} />}
  </section>
}

function Secret({ name, label, saved }: { name: 'ai_key' | 'smtp_password'; label: string; saved: boolean }) {
  const [clear, setClear] = useState(false)
  return <div className="admin-field">
    <div className="admin-secret">
      <label htmlFor={name}>{label}</label>
      {saved && <label className="admin-check">
        <input type="checkbox" name={'clear_' + name} checked={clear} onChange={(event) => setClear(event.target.checked)} />
        清除已保存的{name === 'ai_key' ? '密钥' : '密码'}
      </label>}
    </div>
    <input key={String(clear)} type="password" name={name} id={name} autoComplete="new-password" disabled={clear}
      maxLength={name === 'ai_key' ? 512 : 1024}
      placeholder={clear ? '保存后清除' : saved ? '已设置，留空保留' : '尚未设置'} />
  </div>
}

type Operation = 'logout' | 'save' | 'ai' | 'smtp' | null
interface SettingsProps {
  account: string
  saved: AdminSettings
  onSave: (settings: AdminSettings) => void
  pending: Operation
  setPending: (operation: Operation) => void
  dirty: boolean
  setDirty: (value: boolean) => void
}

function Settings({ account, saved, onSave, pending, setPending, dirty, setDirty }: SettingsProps) {
  const [mode, setMode] = useState(saved.mail_backend)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  function edit() {
    setNotice('')
    setError('')
    setDirty(true)
  }
  async function run(operation: 'ai' | 'smtp' | 'save', form?: HTMLFormElement) {
    if (pending) return
    if (operation === 'ai' && !window.confirm('将向阿里云百炼发起一次简短的生成请求，可能产生费用。确认测试吗？')) return
    setPending(operation)
    setNotice('')
    setError('')
    try {
      if (operation === 'save') {
        onSave(await adminApi.saveSettings(account, saved, new FormData(form)))
        setDirty(false)
        setNotice('系统设置已保存。')
      } else {
        await adminApi.test(account, operation)
        setNotice(operation === 'ai' ? '百炼测试成功，模型已响应。' : '测试邮件已发送，请查收管理员邮箱。')
      }
    } catch (err) {
      setError(message(err))
    } finally {
      setPending(null)
    }
  }

  return <form key={saved.version} className="admin-form" autoComplete="off" method="post" onChange={edit}
    onSubmit={(event) => { event.preventDefault(); if (dirty) void run('save', event.currentTarget) }}>
    <fieldset disabled={!!pending}>
      <section className="admin-panel">
        <h2><Icon name="settings" /> 注册与上传</h2>
        <div className="admin-fields">
          <label className="admin-check">
            <input name="registration_enabled" type="checkbox" defaultChecked={saved.registration_enabled} /> 允许新用户注册
          </label>
          <label className="admin-field">文件库单个文件大小上限
            <select name="upload_limit_mb" defaultValue={saved.upload_limit_mb}>
              {[1, 2, 3, 4].map((size) => <option key={size} value={size}>{size} MB</option>)}
            </select>
          </label>
        </div>
      </section>
      <section className="admin-panel">
        <h2><Icon name="spark" /> AI 整理 <span>阿里云百炼 · 北京</span></h2>
        <div className="admin-fields">
          <label className="admin-field">模型名称
            <input name="ai_model" defaultValue={saved.ai_model} required maxLength={128} placeholder="qwen-plus" />
          </label>
          <Secret name="ai_key" label="API Key" saved={saved.ai_key_set} />
          <label className="admin-field">截图文字识别 · 视觉模型
            <input name="vision_model" defaultValue={saved.vision_model} maxLength={128} placeholder="例如 qwen3-vl-plus" />
            <small>留空关闭。使用上方百炼密钥，用户确认识别后每张图计 1 次额度。</small>
          </label>
        </div>
        <div className="admin-test">
          <span>测试会调用一次已保存的模型，可能产生费用。</span>
          <button type="button" className="note-secondary" disabled={dirty || !saved.ai_key_set}
            onClick={() => run('ai')}>{pending === 'ai' ? '测试中…' : '测试 AI'}</button>
        </div>
      </section>
      <section className="admin-panel">
        <h2><Icon name="mail" /> 邮件服务</h2>
        <div className="admin-fields">
          <label className="admin-field">邮件发送方式
            <select name="mail_backend" value={mode} onChange={(event) => setMode(event.target.value as AdminSettings['mail_backend'])}>
              <option value="disabled">关闭邮件</option>
              <option value="console">后端终端（仅本机开发）</option>
              <option value="smtp">SMTP</option>
            </select>
          </label>
          <p className="import-help">{mode === 'disabled' ? '关闭邮件后，用户无法接收注册验证码。'
            : mode === 'console' ? '验证码只显示在后端终端，不会发送邮件。' : '验证码由下方 SMTP 服务器发送。'}</p>
          <label className="admin-field">SMTP 服务器
            <input name="smtp_host" defaultValue={saved.smtp_host} required={mode === 'smtp'} maxLength={253} placeholder="smtp.example.com" />
          </label>
          <label className="admin-field">发件邮箱
            <input name="smtp_from" type="email" defaultValue={saved.smtp_from} required={mode === 'smtp'} maxLength={254} />
          </label>
          <label className="admin-field">加密方式
            <select name="smtp_security" defaultValue={saved.smtp_security}>
              <option value="starttls">STARTTLS</option>
              <option value="ssl">SSL / TLS</option>
            </select>
          </label>
          <label className="admin-field">端口
            <input name="smtp_port" type="number" required min="1" max="65535" defaultValue={saved.smtp_port} />
          </label>
          <label className="admin-field">SMTP 用户名
            <input name="smtp_username" defaultValue={saved.smtp_username} maxLength={254} placeholder="无需认证时留空" />
          </label>
          <Secret name="smtp_password" label="SMTP 密码" saved={saved.smtp_password_set} />
        </div>
        {saved.smtp_password_set && <p className="import-help">更换服务器、端口、加密方式或用户名后，请重新输入密码或勾选清除。</p>}
        <div className="admin-test">
          <span>仅向当前管理员邮箱 {account} 发送测试邮件。</span>
          <button type="button" className="note-secondary" disabled={dirty || saved.mail_backend !== 'smtp'}
            onClick={() => run('smtp')}>{pending === 'smtp' ? '发送中…' : '发送测试邮件'}</button>
        </div>
      </section>
    </fieldset>
    <div className="admin-save">
      {error ? <p className="note-error" role="alert">{error}</p> :
        <p role="status">{notice || (dirty ? '有未保存的修改，保存后可测试。' : '测试使用已保存的设置。')}</p>}
      <button type="submit" className="note-primary" disabled={!dirty || !!pending}>{pending === 'save' ? '保存中…' : '保存设置'}</button>
    </div>
  </form>
}

export default function AdminPage({ accountEmail, onLoggedOut }: { accountEmail: string; onLoggedOut: () => void }) {
  const [page, setPage] = useState<Page>('overview')
  const [data, setData] = useState<AdminOverview | AdminSettings | null>(null)
  const [revision, setRevision] = useState(0)
  const [dirty, setDirty] = useState(false)
  const [pending, setPending] = useState<Operation>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    const load = page === 'settings' ? adminApi.settings : adminApi.overview
    load(accountEmail, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setData(result) })
      .catch((err: unknown) => { if (!controller.signal.aborted) setError(message(err)) })
    return () => controller.abort()
  }, [page, revision, accountEmail])

  useEffect(() => {
    if (!dirty && !pending) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty, pending])

  function canLeave() {
    return !pending && (!dirty || window.confirm('系统设置有未保存的修改，确认放弃吗？'))
  }
  function navigate(next: Page, success = '') {
    if (!canLeave()) return
    setDirty(false)
    setError('')
    setNotice(success)
    setData(null)
    setPage(next)
    setRevision((value) => value + 1)
  }
  async function logout() {
    if (!canLeave()) return
    setPending('logout')
    try {
      await authApi.logout(accountEmail)
      onLoggedOut()
    } catch (err) {
      setError(err instanceof ApiError && err.status === 409 ? '账号已切换，请刷新页面。' : '退出失败，请稍后重试。')
      setPending(null)
    }
  }

  return <div className="app-shell admin">
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark"><Icon name="spark" /></div><div><strong>灵感笔记</strong><span>INSPIRATION NOTES</span></div></div>
      <p className="nav-label">ADMIN <span>管理后台</span></p>
      <nav className="navigation" aria-label="管理后台">{(Object.keys(pages) as Page[]).map((item) =>
        <button key={item} className={page === item ? 'nav-item active' : 'nav-item'}
          aria-current={page === item ? 'page' : undefined} disabled={!!pending} onClick={() => { if (item !== page) navigate(item) }}>
          <Icon name={item} />{pages[item][0]}{page === item && <span className="active-dot" />}
        </button>)}
      </nav>
      <div className="sidebar-bottom"><div className="sidebar-footer"><span className="status-dot" /> 本机管理后台</div></div>
    </aside>
    <main className="main">
      <div className="topbar">
        <a href="/" onClick={(event) => { if (pending) event.preventDefault() }}><Icon name="back" /> 返回笔记</a>
        <div className="account-menu">
          <span title={accountEmail}>{accountEmail}</span>
          <button onClick={logout} disabled={!!pending}>{pending === 'logout' ? '退出中…' : '退出登录'}</button>
        </div>
      </div>
      <div className="content" inert={pending === 'logout'}>
        <div className="heading-row">
          <div><p className="eyebrow">{pages[page][1]} <span>✳</span></p><h1>{pages[page][0]}</h1></div>
          <button className="note-secondary admin-refresh" disabled={!!pending || (!data && !error)}
            onClick={() => navigate(page)}><Icon name="refresh" /> 刷新</button>
        </div>
        {notice && <p className="note-message note-success" role="status">{notice}</p>}
        {error && <p className="note-message note-error" role="alert">{error}</p>}
        {!data && !error && <p className="admin-empty" role="status">正在加载…</p>}
        {data && ('users' in data ? <>
          {page === 'overview' && <Overview data={data} navigate={navigate} />}
          {page === 'users' && <Users account={accountEmail} users={data.users} onSaved={() => navigate('users', '账号设置已更新。')} />}
          {page === 'events' && <><p className="note-local-info">最近 50 条管理员操作，按时间倒序排列。</p><Events events={data.events} /></>}
        </> : <Settings account={accountEmail} saved={data} onSave={setData} pending={pending} setPending={setPending}
          dirty={dirty} setDirty={setDirty} />)}
      </div>
    </main>
  </div>
}
