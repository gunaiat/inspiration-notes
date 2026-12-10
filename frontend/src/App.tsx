import { useCallback, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import NotesPage from './NotesPage'
import TasksPage from './TasksPage'
import LoginPage from './LoginPage'
import { ApiError, authApi } from './authApi'
import type { Session } from './authApi'

type Page = 'overview' | 'notes' | 'tasks' | 'templates'
type IconName = 'spark' | 'grid' | 'note' | 'clock' | 'template' | 'link' | 'upload' | 'arrow' | 'file'

const navigation: { id: Page; label: string; icon: IconName }[] = [
  { id: 'overview', label: '工作台', icon: 'grid' },
  { id: 'notes', label: '我的笔记', icon: 'note' },
  { id: 'tasks', label: '任务记录', icon: 'clock' },
  { id: 'templates', label: '笔记模板', icon: 'template' },
]

const pages: Record<'tasks' | 'templates', { eyebrow: string; title: string; description: string; empty: string }> = {
  tasks: {
    eyebrow: 'YOUR ACTIVITY',
    title: '任务记录',
    description: '在这里关注内容的整理进度。',
    empty: '任务列表和进度跟踪功能正在规划中。',
  },
  templates: {
    eyebrow: 'YOUR TOOLKIT',
    title: '笔记模板',
    description: '找到适合内容的整理方式。',
    empty: '笔记模板和自定义提示词功能正在规划中。',
  },
}

function Icon({ name, size = 20 }: { name: IconName; size?: number }) {
  const paths: Record<IconName, ReactNode> = {
    spark: <><path d="M12 2.5 13.9 8l5.6 1.9-5.6 1.9-1.9 5.6-1.9-5.6-5.6-1.9L10.1 8 12 2.5Z" /><path d="m19 15 .8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15Z" /></>,
    grid: <><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></>,
    note: <><rect x="5" y="3" width="14" height="18" rx="2" /><path d="M8.5 8h7M8.5 12h7M8.5 16h4" /></>,
    clock: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></>,
    template: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16M12.5 8H17M12.5 12H17" /></>,
    link: <><path d="m10 13.5 4-4" /><path d="m8.5 16.5-1 1a3.5 3.5 0 0 1-5-5l3.3-3.3a3.5 3.5 0 0 1 5 0" transform="translate(2 0)" /><path d="m15.5 7.5 1-1a3.5 3.5 0 0 1 5 5l-3.3 3.3a3.5 3.5 0 0 1-5 0" transform="translate(-2 0)" /></>,
    upload: <><path d="M12 16V4m-4 4 4-4 4 4" /><path d="M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4" /></>,
    arrow: <><path d="M5 12h14M14 7l5 5-5 5" /></>,
    file: <><path d="M6 3h8l4 4v14H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Z" /><path d="M14 3v5h4M8.5 12h6M8.5 16h6" /></>,
  }
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>
}

function Overview({ onNavigate }: { onNavigate: (page: Page) => void }) {
  return (
    <>
      <div className="heading-row">
        <div><p className="eyebrow">YOUR CREATIVE SPACE <span>✳</span></p><h1>留住每一个灵感。</h1><p className="subtitle">把值得记录的内容，变成属于你的知识。</p></div>
        <span className="phase-tag"><span /> 项目搭建中</span>
      </div>

      <section className="intro-card" aria-labelledby="start-title">
        <div className="intro-content">
          <div className="intro-label"><Icon name="spark" size={16} /> 从这里开始</div>
          <h2 id="start-title">好内容，值得被<br /><em>好好记录。</em></h2>
          <p>未来你可以通过链接或上传文件，把音视频整理成一篇易读、可编辑的笔记。</p>
          <button className="text-button" onClick={() => onNavigate('notes')}>开始记录笔记 <Icon name="arrow" size={16} /></button>
        </div>
        <div className="intro-art" aria-hidden="true"><div className="art-orbit orbit-one" /><div className="art-orbit orbit-two" /><div className="art-paper"><span className="paper-spark">✳</span><i /><i /><i /><i /></div><div className="art-star">✦</div><div className="art-dot" /></div>
      </section>

      <div className="section-heading"><div><p className="eyebrow">CREATE A NOTE</p><h2>开启一篇新笔记</h2></div><span>选择适合你的方式</span></div>
      <div className="action-grid">
        <button type="button" className="action-card action-card-button" onClick={() => onNavigate('tasks')}><div className="action-icon mint"><Icon name="link" size={22} /></div><div className="action-body"><div className="card-title"><h3>保存 B 站链接</h3><span>转写待接入</span></div><p>先保存视频链接，稍后整理内容。</p></div><Icon name="arrow" size={19} /></button>
        <article className="action-card"><div className="action-icon peach"><Icon name="upload" size={22} /></div><div className="action-body"><div className="card-title"><h3>上传文件</h3><span>规划中</span></div><p>上传音视频或字幕，让想法慢慢成形。</p></div><Icon name="arrow" size={19} /></article>
      </div>

      <section className="recent-section" aria-labelledby="recent-title"><div className="section-heading"><div><p className="eyebrow">YOUR NOTES</p><h2 id="recent-title">我的笔记</h2></div><button className="text-button" onClick={() => onNavigate('notes')}>查看全部 <Icon name="arrow" size={16} /></button></div><div className="empty-state"><div className="empty-icon"><Icon name="file" size={25} /></div><div><h3>你的灵感，等待被记录</h3><p>前往我的笔记，创建和管理你的记录。</p></div></div></section>
    </>
  )
}

function Placeholder({ page }: { page: 'tasks' | 'templates' }) {
  const content = pages[page]
  return <><div className="heading-row"><div><p className="eyebrow">{content.eyebrow} <span>✳</span></p><h1>{content.title}</h1><p className="subtitle">{content.description}</p></div><span className="phase-tag"><span /> 项目搭建中</span></div><section className="placeholder"><div className="empty-icon"><Icon name={page === 'tasks' ? 'clock' : 'template'} size={27} /></div><h2>正在为你准备</h2><p>{content.empty}</p><span className="placeholder-tag">功能规划中</span></section></>
}

function Workspace({ session, onLoggedOut }: { session: Session; onLoggedOut: () => void }) {
  const [page, setPage] = useState<Page>('overview')
  const [noteBlock, setNoteBlock] = useState({ dirty: false, busy: false })
  const [loggingOut, setLoggingOut] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const onBlockChange = useCallback((dirty: boolean, busy: boolean) => setNoteBlock({ dirty, busy }), [])
  const navigate = (next: Page) => {
    if (next === page) return
    if (noteBlock.busy) return
    if (noteBlock.dirty && !window.confirm('当前笔记有未保存的修改，确定放弃吗？')) return
    setPage(next)
  }
  const logout = async () => {
    if (loggingOut || noteBlock.busy) return
    if (noteBlock.dirty && !window.confirm('当前笔记有未保存的修改，退出后将丢失。确定退出吗？')) return
    setLoggingOut(true)
    setLogoutError('')
    try {
      await authApi.logout(session.email)
      onLoggedOut()
    } catch (error) {
      setLogoutError(error instanceof Error ? error.message : '退出失败，请重试。')
    } finally { setLoggingOut(false) }
  }
  return <div className="app-shell">
    <aside className="sidebar" inert={loggingOut}>
      <div className="brand"><div className="brand-mark"><Icon name="spark" size={21} /></div><div><strong>灵感笔记</strong><span>INSPIRATION NOTES</span></div></div>
      <p className="nav-label">WORKSPACE <span>工作空间</span></p>
      <nav className="navigation" aria-label="主导航">{navigation.map((item) => <button key={item.id} className={page === item.id ? 'nav-item active' : 'nav-item'} aria-current={page === item.id ? 'page' : undefined} onClick={() => navigate(item.id)}><Icon name={item.icon} size={19} />{item.label}{page === item.id && <span className="active-dot" />}</button>)}</nav>
      <div className="sidebar-bottom"><div className="sidebar-note"><span>✳</span><p>为每个稍纵即逝的<br />想法，留一个位置。</p><small>CAPTURE THE MOMENT</small></div><div className="sidebar-footer"><span className="status-dot" /> 灵感笔记 <span>·</span> 项目初始化</div></div>
    </aside>
    <main className="main"><div className="topbar"><span>工作空间 <span className="separator">/</span> <strong>{navigation.find((item) => item.id === page)?.label}</strong></span><div className="account-menu"><span title={session.email}>{session.email}</span><button type="button" onClick={logout} disabled={loggingOut || noteBlock.busy}>{loggingOut ? '退出中…' : '退出登录'}</button></div></div><div className="content" inert={loggingOut}>{logoutError && <p className="note-message note-error" role="alert">{logoutError}</p>}{page === 'overview' ? <Overview onNavigate={navigate} /> : page === 'notes' ? <NotesPage onBlockChange={onBlockChange} accountEmail={session.email} /> : page === 'tasks' ? <TasksPage onBlockChange={onBlockChange} accountEmail={session.email} /> : <Placeholder page={page} />}<footer className="footer"><span>灵感笔记 · 让知识慢慢生长</span><span>MADE FOR CURIOUS MINDS ✳</span></footer></div></main>
  </div>
}

export default function App() {
  const [session, setSession] = useState<Session | null>(null)
  const [status, setStatus] = useState<'loading' | 'signed-out' | 'signed-in' | 'error'>('loading')
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let active = true
    setStatus('loading')
    authApi.me().then((current) => {
      if (active) { setSession(current); setStatus('signed-in') }
    }).catch((err: unknown) => {
      if (!active) return
      if (err instanceof ApiError && err.status === 401) { setSession(null); setStatus('signed-out') }
      else { setError(err instanceof Error ? err.message : '无法检查登录状态。'); setStatus('error') }
    })
    return () => { active = false }
  }, [attempt])

  if (status === 'loading') return <main className="auth-screen"><p role="status">正在检查登录状态…</p></main>
  if (status === 'error') return <main className="auth-screen"><section className="auth-card"><h1>无法连接服务</h1><p className="auth-error" role="alert">{error}</p><button className="note-primary" onClick={() => setAttempt((n) => n + 1)}>重试</button></section></main>
  if (status === 'signed-out' || !session) return <LoginPage onLogin={(current) => { setSession(current); setStatus('signed-in') }} />
  return <Workspace key={session.email} session={session} onLoggedOut={() => { setSession(null); setStatus('signed-out') }} />
}
