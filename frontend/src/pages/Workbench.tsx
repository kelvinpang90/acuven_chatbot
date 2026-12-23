import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '../api'
import WorkbenchHome from '../components/WorkbenchHome'
import WorkbenchLogin from '../components/WorkbenchLogin'
import WorkbenchPassword from '../components/WorkbenchPassword'
import { StatePage, type Carried, type Look, type Notice, type WorkbenchTheme } from '../components/WorkbenchFrame'
import { WORKBENCH_LANGS, WORKBENCH_TEXT, type WorkbenchLang } from '../i18n/workbench'
import {
  CSRF_FAILED,
  PASSWORD_CHANGE_REQUIRED,
  logOut,
  readSession,
  type WorkbenchSession,
} from '../workbenchApi'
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
//
// A session with a temporary password, from the login or from reading it, goes
// to the forced change of password and never sees the shell (CHAT-TASK-104).
// After a password changed, or a request refused because the session changed
// in another tab, the session is read again and the same rules pick the page;
// the notice for it is carried there -- held through "can't connect" until a
// retry gets through, shown where `expired` is on the sign-in, and dropped on
// "switched off". The anti-forgery token is the session's, in this state only:
// going to the sign-in drops it, and the password fields with their pages.
//
// The inbox's reads, and the requests later tasks add to it (CHAT-TASK-106):
// a 401 goes to the sign-in with `expired`; a 403 password_change_required
// reads the session again and lets the same rules pick the page. Signing out
// keeps its own rules. An answer that comes after the page it was asked from
// has gone -- signed out, gone to change the password -- does nothing: the
// view a request was made from is compared with the one shown when it answers.
//
// Since CHAT-TASK-110 the inbox may find, after a 403 csrf_failed, that the
// same person signed in again elsewhere: its session is swapped for the one
// read, the inbox staying as it is and counting as the same view; or someone
// else did, and the page starts over as on opening.

type View =
  | { kind: 'loading' }
  | { kind: 'off' }
  | { kind: 'down'; carried: Carried | null }
  | { kind: 'login'; brought: Notice | null }
  // `visit`: one number for as long as the inbox stays up, its session swapped or not.
  | { kind: 'home'; session: WorkbenchSession; carried: Carried | null; visit: number }
  | { kind: 'password'; session: WorkbenchSession; forced: boolean; carried: Carried | null }

let visits = 0

function home(session: WorkbenchSession, carried: Carried | null): View {
  visits += 1
  return { kind: 'home', session, carried, visit: visits }
}

/** Whether `now` is the page `here` was, an inbox whose session was swapped since included. */
function samePage(now: View, here: View): boolean {
  return now === here || (now.kind === 'home' && here.kind === 'home' && now.visit === here.visit)
}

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

function arrived(session: WorkbenchSession, carried: Carried | null): View {
  if (session.must_change_password) return { kind: 'password', session, forced: true, carried }
  return home(session, carried)
}

function openingFailed(failure: unknown, carried: Carried | null): View {
  if (failure instanceof ApiError && failure.status === 401 && failure.message === 'not_authenticated') {
    return { kind: 'login', brought: carried }
  }
  if (failure instanceof ApiError && failure.status === 404) return { kind: 'off' }
  return { kind: 'down', carried }
}

export default function Workbench() {
  const [theme, setTheme] = useState<WorkbenchTheme>(storedTheme)
  const [lang, setLang] = useState<WorkbenchLang>(storedLang)
  const [view, setView] = useState<View>({ kind: 'loading' })
  // The view last asked for, at once, before React draws it.
  const current = useRef<View>(view)

  const go = useCallback((next: View) => {
    current.current = next
    setView(next)
  }, [])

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

  const open = useCallback(
    (carried: Carried | null) => {
      readSession().then(
        (session) => go(arrived(session, carried)),
        (failure: unknown) => go(openingFailed(failure, carried)),
      )
    },
    [go],
  )

  useEffect(() => open(null), [open])

  function reopen(carried: Carried | null) {
    go({ kind: 'loading' })
    open(carried)
  }

  function toLogin(brought: Notice | null) {
    go({ kind: 'login', brought })
  }

  // A read from the inbox refused (`here` is the view it was asked from):
  // true when it is this page's to handle, and handled.
  function lost(failure: unknown, here: View): boolean {
    if (!samePage(current.current, here)) return true
    if (!(failure instanceof ApiError)) return false
    if (failure.status === 401) {
      toLogin('expired')
      return true
    }
    if (failure.status === 403 && failure.message === PASSWORD_CHANGE_REQUIRED) {
      reopen(null)
      return true
    }
    return false
  }

  // True once the page has moved on; false leaves the person where they are,
  // told they may still be signed in.
  async function signOut(session: WorkbenchSession): Promise<boolean> {
    const here = current.current
    try {
      await logOut(session.csrf_token)
    } catch (failure) {
      // Moved on meanwhile, by an answer to another request.
      if (!samePage(current.current, here)) return true
      if (failure instanceof ApiError && failure.status === 401) {
        toLogin(null)
        return true
      }
      if (failure instanceof ApiError && failure.status === 403 && failure.message === CSRF_FAILED) {
        reopen('out_tab')
        return true
      }
      return false
    }
    if (samePage(current.current, here)) toLogin(null)
    return true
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
    case 'home': {
      const here = view
      const { session } = here
      return (
        <WorkbenchHome
          look={look}
          session={session}
          brought={here.carried}
          onPassword={() => go({ kind: 'password', session, forced: false, carried: null })}
          onSignOut={() => signOut(session)}
          onLost={(failure) => lost(failure, here)}
          onRestart={() => {
            if (samePage(current.current, here)) reopen(null)
          }}
          onSession={(fresh) => {
            const now = current.current
            if (now.kind === 'home' && samePage(now, here)) go({ ...now, session: fresh })
          }}
        />
      )
    }
    case 'password': {
      const { session } = view
      return (
        <WorkbenchPassword
          look={look}
          session={session}
          forced={view.forced}
          brought={view.carried}
          onChanged={() => reopen('changed')}
          onExpired={() => toLogin('expired')}
          onSessionChanged={() => reopen('other_tab')}
          onCancel={() => go(home(session, null))}
          onSignOut={() => signOut(session)}
        />
      )
    }
    case 'login':
      return (
        <WorkbenchLogin
          look={look}
          brought={view.brought}
          onSignedIn={(session) => go(arrived(session, null))}
        />
      )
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
          <button type="button" className="wb-primary" onClick={() => reopen(view.carried)}>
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
