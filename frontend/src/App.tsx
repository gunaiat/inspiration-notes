import { useCallback, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import ModelSettings from './ModelSettings'
import NotesPage from './NotesPage'
import VideoWorkspace from './VideoWorkspace'
import TemplatesPage from './TemplatesPage'
import FilesPage from './FilesPage'
import TranscriptImport from './TranscriptImport'
import type { Note, NoteInput } from './notesApi'
import LoginPage, { AdminAccessDenied } from './LoginPage'
import AdminPage from './AdminPage'
import { ApiError, authApi } from './authApi'
import type { Session } from './authApi'

type Page = 'overview' | 'notes' | 'templates' | 'files' | 'models'
type IconName = 'spark' | 'grid' | 'note' | 'template' | 'folder' | 'sliders'

const navigation: { id: Page; label: string; icon: IconName }[] = [
  { id: 'overview', label: '工作台', icon: 'grid' },
  { id: 'notes', label: '我的笔记', icon: 'note' },
  { id: 'files', label: '文件库', icon: 'folder' },
  { id: 'templates', label: '笔记模板', icon: 'template' },
  { id: 'models', label: '模型设置', icon: 'sliders' },
]

function Icon({ name, size = 20 }: { name: IconName; size?: number }) {
  const paths: Record<IconName, ReactNode> = {
    spark: <><path d="M12 2.5 13.9 8l5.6 1.9-5.6 1.9-1.9 5.6-1.9-5.6-5.6-1.9L10.1 8 12 2.5Z" /><path d="m19 15 .8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15Z" /></>,
    grid: <><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></>,
    note: <><rect x="5" y="3" width="14" height="18" rx="2" /><path d="M8.5 8h7M8.5 12h7M8.5 16h4" /></>,
    sliders: <><path d="M3 7h3m6 0h9M3 17h9m6 0h3" /><circle cx="9" cy="7" r="3" /><circle cx="15" cy="17" r="3" /></>,
    folder: <path d="M3 18V6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18" />,
    template: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16M12.5 8H17M12.5 12H17" /></>,
  }
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>
}

interface View {
  page: Page
  opened?: Note | NoteInput
  noteId?: string
  history?: boolean
  videoUrl?: string
  sourceNoteId?: string
  templateId?: string
}

function Workspace({ session, onLoggedOut }: { session: Session; onLoggedOut: () => void }) {
  const [{ page, opened, noteId, history, videoUrl, templateId, sourceNoteId }, setView] = useState<View>(() => ({
    page: new URLSearchParams(window.location.search).get('page') === 'models' ? 'models' : 'overview',
  }))
  const openNote = useCallback((id: string) => setView({ page: 'notes', noteId: id }), [])
  const setOpened = useCallback((note?: Note | NoteInput) => {
    setView((view) => view.page === 'notes' ? { ...view, opened: note, noteId: undefined } : view)
  }, [])
  const startVideo = (url: string, type?: string, source?: string) =>
    setView({ page: 'overview', videoUrl: url, templateId: type, sourceNoteId: source })
  const [importSource, setImportSource] = useState<{ url?: string; file?: File } | null>(null)
  const [noteBlock, setNoteBlock] = useState({ dirty: false, busy: false })
  const [loggingOut, setLoggingOut] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const onBlockChange = useCallback((dirty: boolean, busy: boolean) => setNoteBlock({ dirty, busy }), [])
  const openDraft = (draft: NoteInput) => {
    setImportSource(null)
    setView({ page: 'notes', opened: draft })
  }
  const navigate = (next: Page) => {
    if (next === page && !opened) return
    if (noteBlock.busy) return
    if (noteBlock.dirty && !window.confirm('当前页面有未保存的修改，确定放弃吗？')) return
    setView({ page: next })
  }
  const logout = async () => {
    if (loggingOut || noteBlock.busy) return
    if (noteBlock.dirty && !window.confirm('当前页面有未保存的修改，退出后将丢失。确定退出吗？')) return
    setLoggingOut(true)
    setLogoutError('')
    try {
      await authApi.logout(session.email)
      onLoggedOut()
    } catch (error) {
      setLogoutError(error instanceof Error ? error.message : '退出失败，请重试。')
    } finally { setLoggingOut(false) }
  }
  return <div className={opened ? 'app-shell note-open' : 'app-shell'}>
    <aside className="sidebar" inert={loggingOut}>
      <div className="brand"><div className="brand-mark"><Icon name="spark" size={21} /></div><div><strong>灵感笔记</strong><span>INSPIRATION NOTES</span></div></div>
      <p className="nav-label">WORKSPACE <span>工作空间</span></p>
      <nav className="navigation" aria-label="主导航">{navigation.map((item) => <button key={item.id} className={page === item.id ? 'nav-item active' : 'nav-item'} aria-current={page === item.id ? 'page' : undefined} onClick={() => navigate(item.id)}><Icon name={item.icon} size={19} />{item.label}{page === item.id && <span className="active-dot" />}</button>)}</nav>
      <div className="sidebar-bottom"><div className="sidebar-note"><span>✳</span><p>为每个稍纵即逝的<br />想法，留一个位置。</p><small>CAPTURE THE MOMENT</small></div><div className="sidebar-footer"><span className="status-dot" /> 灵感笔记 <span>·</span> 本机存储</div></div>
    </aside>
    <main className="main">
      {!opened && <div className="topbar">
        <span>工作空间 <span className="separator">/</span> <strong>{navigation.find((item) => item.id === page)?.label}</strong></span>
        <div className="account-menu">
          <span title={session.email}>{session.email}</span>
          {session.is_admin && <a href="/admin" target="_blank" rel="noopener">管理后台</a>}
          <button type="button" onClick={logout} disabled={loggingOut || noteBlock.busy}>{loggingOut ? '退出中…' : '退出登录'}</button>
        </div>
      </div>}
      <div className="content" inert={loggingOut}>
        {logoutError && <p className="note-message note-error" role="alert">{logoutError}</p>}
        {page === 'overview' && <VideoWorkspace
          account={session.email} isAdmin={session.is_admin} initialUrl={videoUrl} initialType={templateId} initialSource={sourceNoteId}
          onOpen={openNote} onHistory={() => setView({ page: 'notes', history: true })} onImport={() => setImportSource({})}
          onTemplates={(url, source) => setView({ page: 'templates', videoUrl: url, sourceNoteId: source })} />}
        {page === 'notes' && <NotesPage onBlockChange={onBlockChange} accountEmail={session.email}
          opened={opened} setOpened={setOpened} initialNoteId={noteId} history={history} onGenerate={startVideo} />}
        {page === 'models' && <ModelSettings accountEmail={session.email} isAdmin={session.is_admin} onBlockChange={onBlockChange} />}
        {page === 'files' && <FilesPage accountEmail={session.email} onBlockChange={onBlockChange} onImport={(file) => setImportSource({ file })} />}
        {page === 'templates' && <TemplatesPage accountEmail={session.email} onUse={openDraft} onGenerate={(id) => startVideo(videoUrl ?? '', id, sourceNoteId)} />}
        {!opened && <footer className="footer"><span>灵感笔记 · 让知识慢慢生长</span><span>MADE FOR CURIOUS MINDS ✳</span></footer>}
      </div>
    </main>
    {importSource && <TranscriptImport
      accountEmail={session.email}
      isAdmin={session.is_admin}
      initialFile={importSource.file}
      sourceUrl={importSource.url}
      onCancel={() => setImportSource(null)}
      onImport={openDraft}
    />}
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
  const admin = /^\/admin\/?$/.test(window.location.pathname)
  const onLoggedOut = () => { setSession(null); setStatus('signed-out') }
  if (status === 'signed-out' || !session) return <LoginPage admin={admin} onLogin={(current) => { setSession(current); setStatus('signed-in') }} />
  if (admin) return session.is_admin
    ? <AdminPage accountEmail={session.email} onLoggedOut={onLoggedOut} />
    : <AdminAccessDenied email={session.email} onLoggedOut={onLoggedOut} />
  return <Workspace key={session.email} session={session} onLoggedOut={onLoggedOut} />
}
