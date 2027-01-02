import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import ModelSettings from './ModelSettings'
import NotesPage from './NotesPage'
import NoteWorkspace from './NoteWorkspace'
import type { Passage, Scope } from './knowledgeApi'
import VideoWorkspace from './VideoWorkspace'
import TemplatesPage from './TemplatesPage'
import TranscriptImport from './TranscriptImport'
import type { Note, NoteInput } from './notesApi'
import LoginPage, { AdminAccessDenied } from './LoginPage'
import AdminPage from './AdminPage'
import { ApiError, authApi } from './authApi'
import type { Session } from './authApi'
import type { StudyTab } from './StudyCenter'

const KnowledgePage = lazy(() => import('./KnowledgePage'))
const CoursesPage = lazy(() => import('./CoursesPage').then(module => ({ default: module.CoursesPage })))
const LessonReader = lazy(() => import('./LessonReader'))
const StudyCenter = lazy(() => import('./StudyCenter'))

type Page = 'overview' | 'notes' | 'courses' | 'knowledge' | 'study' | 'templates' | 'models'
type IconName = 'spark' | 'grid' | 'note' | 'course' | 'knowledge' | 'study' | 'template' | 'sliders'

const navigation: { id: Page; label: string; icon: IconName }[] = [
  { id: 'overview', label: '工作台', icon: 'grid' },
  { id: 'notes', label: '我的笔记', icon: 'note' },
  { id: 'courses', label: '我的课程', icon: 'course' },
  { id: 'knowledge', label: '知识库', icon: 'knowledge' },
  { id: 'study', label: '学习中心', icon: 'study' },
  { id: 'templates', label: '笔记模板', icon: 'template' },
  { id: 'models', label: '模型设置', icon: 'sliders' },
]

function Icon({ name, size = 20 }: { name: IconName; size?: number }) {
  const paths: Record<IconName, ReactNode> = {
    spark: <><path d="M12 2.5 13.9 8l5.6 1.9-5.6 1.9-1.9 5.6-1.9-5.6-5.6-1.9L10.1 8 12 2.5Z" /><path d="m19 15 .8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8L19 15Z" /></>,
    grid: <><rect x="3" y="3" width="7" height="7" rx="1.5" /><rect x="14" y="3" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></>,
    note: <><rect x="5" y="3" width="14" height="18" rx="2" /><path d="M8.5 8h7M8.5 12h7M8.5 16h4" /></>,
    course: <path d="m2 9 10-5 10 5-10 5L2 9Zm4 2v6q6 5 12 0v-6m4-2v7" />,
    knowledge: <><path d="M3 5q5-2 9 1 4-3 9-1v14q-5-2-9 1-4-3-9-1Zm9 1v14M6 9l3 .6M6 13l3 .6m6-4 3-.6m-3 4.6 3-.6"/></>,
    study: <><rect x="3" y="6" width="15" height="15" rx="3" /><path d="M7 13.5 9.5 16l4.5-5M8 3h10a3 3 0 0 1 3 3v10" /></>,
    sliders: <><path d="M3 7h3m6 0h9M3 17h9m6 0h3" /><circle cx="9" cy="7" r="3" /><circle cx="15" cy="17" r="3" /></>,
    template: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9 4v16M12.5 8H17M12.5 12H17" /></>,
  }
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>
}

interface View {
  page: Page
  scope?: Scope
  opened?: Note | NoteInput
  passage?: Passage
  noteId?: string
  history?: boolean
  videoUrl?: string
  sourceNoteId?: string
  templateId?: string
  courseId?: string
  lessonId?: string
  batchUrls?: string[]
  studyTab?: StudyTab
  studyNotes?: string[]
}

function Workspace({ session, onLoggedOut }: { session: Session; onLoggedOut: () => void }) {
  const [{ page, scope, opened, passage, noteId, history, videoUrl, templateId, sourceNoteId, courseId, lessonId, batchUrls, studyTab, studyNotes }, setView] = useState<View>(() => {
    const params = new URLSearchParams(window.location.search)
    const tab = params.get('tab')
    return { page: navigation.find(item => item.id === params.get('page'))?.id ?? 'overview',
      studyTab: tab === 'practice' || tab === 'mistakes' || tab === 'cards' ? tab : 'excerpts' }
  })
  const openNote = useCallback((id: string) => setView({ page: 'notes', noteId: id }), [])
  const reading = !!opened || (page === 'courses' && !!noteId)
  const setOpened = useCallback((note?: Note | NoteInput, passage?: Passage) => {
    setView((view) => view.page === 'notes' || view.page === 'knowledge' || view.page === 'study'
      ? { ...view, opened: note, passage, noteId: undefined } : view)
  }, [])
  const studyNote = (tab: 'practice' | 'cards', id: string) => setView({ page: 'study', studyTab: tab, studyNotes: [id] })
  const startVideo = (url: string, type?: string, source?: string) =>
    setView({ page: 'overview', videoUrl: url, templateId: type, sourceNoteId: source })
  const [importSource, setImportSource] = useState<{ url?: string } | null>(null)
  const [noteBlock, setNoteBlock] = useState({ dirty: false, busy: false })
  const [loggingOut, setLoggingOut] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const nav = useRef<HTMLElement>(null)
  useEffect(() => {
    const menu = nav.current
    if (!menu) return
    // Keep the active destination visible in the narrow, horizontally scrolling menu.
    const reveal = () => {
      const active = menu.querySelector<HTMLElement>('[aria-current="page"]')
      if (!active || menu.scrollWidth <= menu.clientWidth) return
      const item = active.getBoundingClientRect()
      const bounds = menu.getBoundingClientRect()
      if (item.right > bounds.right) menu.scrollLeft += item.right - bounds.right
      else if (item.left < bounds.left) menu.scrollLeft -= bounds.left - item.left
    }
    reveal()
    const observer = new ResizeObserver(reveal)
    observer.observe(menu)
    return () => observer.disconnect()
  }, [page])
  const onBlockChange = useCallback((dirty: boolean, busy: boolean) => setNoteBlock({ dirty, busy }), [])
  const openDraft = (draft: NoteInput) => {
    setImportSource(null)
    setView({ page: 'notes', opened: draft })
  }
  const navigate = (next: Page) => {
    if (next === page && !reading) return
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
  return <div className={reading ? 'app-shell note-open' : page === 'knowledge' ? 'app-shell kb-open' : 'app-shell'}>
    <aside className="sidebar" inert={loggingOut}>
      <div className="brand"><div className="brand-mark"><Icon name="spark" size={21} /></div><div><strong>灵感笔记</strong><span>INSPIRATION NOTES</span></div></div>
      <p className="nav-label">WORKSPACE <span>工作空间</span></p>
      <nav ref={nav} className="navigation" aria-label="主导航">{navigation.map((item) => <button key={item.id} className={page === item.id ? 'nav-item active' : 'nav-item'} aria-current={page === item.id ? 'page' : undefined} onClick={() => navigate(item.id)}><Icon name={item.icon} size={19} />{item.label}{page === item.id && <span className="active-dot" />}</button>)}</nav>
      <div className="sidebar-bottom"><div className="sidebar-note"><span>✳</span><p>为每个稍纵即逝的<br />想法，留一个位置。</p><small>CAPTURE THE MOMENT</small></div><div className="sidebar-footer"><span className="status-dot" /> 灵感笔记 <span>·</span> 本机存储</div></div>
    </aside>
    <main className="main">
      {!reading && <div className="topbar">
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
          batchUrls={batchUrls} onCourse={url => setView({ page: 'courses', videoUrl: url, courseId: url ? undefined : courseId })}
          onOpen={openNote} onHistory={() => setView({ page: 'notes', history: true })} onImport={() => setImportSource({})}
          onTemplates={(url, source) => setView({ page: 'templates', videoUrl: url, sourceNoteId: source })} />}
        {page === 'notes' && <NotesPage onBlockChange={onBlockChange} accountEmail={session.email}
          onAsk={next => setView({ page: 'knowledge', scope: next })}
          onStudy={(tab, studyNotes) => setView({ page: 'study', studyTab: tab, studyNotes })}
          opened={opened} setOpened={setOpened} initialNoteId={noteId} history={history} onGenerate={startVideo} />}
        {page === 'courses' && <Suspense fallback={<p role="status">正在打开课程…</p>}>
          {noteId && courseId ? <LessonReader key={lessonId ?? noteId} account={session.email}
            courseId={courseId} lessonId={lessonId} noteId={noteId} blocked={noteBlock.busy}
            onBlockChange={onBlockChange} onGenerate={startVideo} onStudy={studyNote} onBack={() => setView({ page, courseId })}
            onJump={next => {
              if (next.note_id && !noteBlock.busy && (!noteBlock.dirty || window.confirm('当前笔记有未保存的修改，确定放弃并切换课时吗？')))
                setView({ page, courseId, noteId: next.note_id, lessonId: next.id })
            }} /> : <CoursesPage account={session.email} initialCourseId={courseId} initialUrl={videoUrl}
            onBlockChange={onBlockChange} onOpen={(noteId, courseId, lessonId) => setView({ page, courseId, noteId, lessonId })}
            onGenerate={(batchUrls, courseId) => setView({ page: 'overview', courseId, batchUrls })}
            onStudy={(tab, id) => setView({ page: 'study', studyTab: tab, courseId: id })}
            onAsk={noteIds => setView({ page: 'knowledge', scope: { noteIds } })} />}
        </Suspense>}
        {page === 'knowledge' && <Suspense fallback={<p role="status">正在打开知识库…</p>}>
          <KnowledgePage account={session.email} initialScope={scope} hidden={!!opened}
            onBlockChange={onBlockChange} onOpen={setOpened} onLibrary={() => navigate('notes')} />
          {opened && <NoteWorkspace accountEmail={session.email} initial={opened} initialPassage={passage} backLabel="知识库"
            onStudy={studyNote}
            onBlockChange={onBlockChange} onClose={() => setOpened()} onDeleted={() => setOpened()}
            onSaved={setOpened} onGenerate={startVideo} />}
        </Suspense>}
        {page === 'study' && <Suspense fallback={<p role="status">正在打开学习中心…</p>}>
          <StudyCenter account={session.email} tab={studyTab ?? 'excerpts'} opened={opened}
            initialNoteIds={studyNotes} initialCourseId={courseId} onOpen={setOpened}
            onChange={tab => setView({ page: 'study', studyTab: tab, studyNotes, courseId })}
            onBlockChange={onBlockChange} onGenerate={startVideo} />
        </Suspense>}
        {page === 'models' && <ModelSettings accountEmail={session.email} isAdmin={session.is_admin} onBlockChange={onBlockChange} />}
        {page === 'templates' && <TemplatesPage accountEmail={session.email} onUse={openDraft} onGenerate={(id) => startVideo(videoUrl ?? '', id, sourceNoteId)} />}
        {!reading && page !== 'knowledge' && <footer className="footer"><span>灵感笔记 · 让知识慢慢生长</span><span>MADE FOR CURIOUS MINDS ✳</span></footer>}
      </div>
    </main>
    {importSource && <TranscriptImport
      accountEmail={session.email}
      isAdmin={session.is_admin}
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
