import { useCallback, useEffect, useLayoutEffect, useState } from 'react'
import { ApiError } from '../api'
import WorkbenchHome from '../components/WorkbenchHome'
import WorkbenchLogin from '../components/WorkbenchLogin'
import { StatePage, type Look, type WorkbenchTheme } from '../components/WorkbenchFrame'
import { WORKBENCH_LANGS, WORKBENCH_TEXT, type WorkbenchLang } from '../i18n/workbench'
import { readSession, type WorkbenchSession } from '../workbenchApi'
import './Workbench.css'

// The workbench (CHAT-TASK-092): where agents and supervisors sign in. One
// address, /workbench, for every state of it; it renders from main.tsx beside
// the console rather than inside `App`, because `App` asks for the director's
// token and this page neither asks for it nor sends it.
//
// Opening it reads the session first, and shows nothing to type into until the
// answer is in: 200 is the shell, 401 not_authenticated the sign-in, 404 means
// the workbench is not switched on here. Anything else -- another status, no
// network, an answer that is not a session -- is "can't connect", with a button
// to try again, and is never taken for being signed out.
//
// The theme is white the first time, whatever the device prefers (Kelvin,
// 2026-12-18), and is put on <html> as data-wb-theme: the stylesheet is shared
// by every page, so the workbench's colours hang on that attribute alone.

type View =
  | { kind: 'loading' }
  | { kind: 'off' }
  | { kind: 'down' }
  | { kind: 'login' }
  | { kind: 'home'; session: WorkbenchSession }

// Not the back office's keys: a language picked there is not one picked here.
const THEME_STORAGE_KEY = 'workbench_theme'
const LANG_STORAGE_KEY = 'workbench_lang'

function stored(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function store(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // A browser refusing storage still switches, for this visit.
  }
}

function storedTheme(): WorkbenchTheme {
  return stored(THEME_STORAGE_KEY) === 'dark' ? 'dark' : 'light'
}

function storedLang(): WorkbenchLang {
  return stored(LANG_STORAGE_KEY) === 'zh' ? 'zh' : 'en'
}

function openingFailed(failure: unknown): View {
  if (failure instanceof ApiError && failure.status === 401 && failure.message === 'not_authenticated') {
    return { kind: 'login' }
  }
  if (failure instanceof ApiError && failure.status === 404) return { kind: 'off' }
  return { kind: 'down' }
}

export default function Workbench() {
  const [theme, setTheme] = useState<WorkbenchTheme>(storedTheme)
  const [lang, setLang] = useState<WorkbenchLang>(storedLang)
  const [view, setView] = useState<View>({ kind: 'loading' })

  // Before the first paint, so the page never shows in index.css's colours.
  useLayoutEffect(() => {
    const root = document.documentElement
    root.dataset.wbTheme = theme
    return () => {
      delete root.dataset.wbTheme
    }
  }, [theme])

  useLayoutEffect(() => {
    document.documentElement.lang = WORKBENCH_LANGS.find((entry) => entry.code === lang)?.htmlLang ?? 'en'
  }, [lang])

  useEffect(() => {
    document.title = 'AI Chatbot'
  }, [])

  const open = useCallback(() => {
    readSession().then(
      (session) => setView({ kind: 'home', session }),
      (failure: unknown) => setView(openingFailed(failure)),
    )
  }, [])

  useEffect(open, [open])

  function retry() {
    setView({ kind: 'loading' })
    open()
  }

  const look: Look = {
    lang,
    theme,
    t: WORKBENCH_TEXT[lang],
    onLang: (next) => {
      setLang(next)
      store(LANG_STORAGE_KEY, next)
    },
    onTheme: () => {
      const next = theme === 'light' ? 'dark' : 'light'
      setTheme(next)
      store(THEME_STORAGE_KEY, next)
    },
  }
  const { t } = look

  switch (view.kind) {
    case 'home':
      // A temporary password is taken to the change of password in CHAT-TASK-104;
      // until then the workbench stays switched off everywhere.
      return <WorkbenchHome look={look} session={view.session} />
    case 'login':
      return <WorkbenchLogin look={look} onSignedIn={(session) => setView({ kind: 'home', session })} />
    case 'off':
      return (
        <StatePage look={look}>
          <div className="wb-heads">
            <h1 className="wb-title">{t.off_h}</h1>
            <p className="wb-sub">{t.off_sub}</p>
          </div>
        </StatePage>
      )
    case 'down':
      return (
        <StatePage look={look}>
          <div className="wb-heads">
            <h1 className="wb-title">{t.down_h}</h1>
            <p className="wb-sub">{t.down_sub}</p>
          </div>
          <button type="button" className="wb-primary" onClick={retry}>
            {t.retry}
          </button>
        </StatePage>
      )
    case 'loading':
      return (
        <StatePage look={look}>
          <div className="wb-heads" aria-live="polite">
            <h1 className="wb-title">{t.load_h}</h1>
          </div>
        </StatePage>
      )
  }
}
