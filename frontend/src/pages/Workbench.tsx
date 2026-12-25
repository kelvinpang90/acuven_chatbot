import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '../api'
import {
  CrmOpening,
  CrmRefused,
  CrmSwitch,
  arrivalOnOpening,
  forgetOpening,
  sameCrmUser,
  takeArrival,
  type Arrival,
} from '../components/WorkbenchCrm'
import WorkbenchHome from '../components/WorkbenchHome'
import WorkbenchLogin from '../components/WorkbenchLogin'
import WorkbenchPassword from '../components/WorkbenchPassword'
import { StatePage, type Carried, type Look, type Notice, type WorkbenchTheme } from '../components/WorkbenchFrame'
import { WORKBENCH_LANGS, WORKBENCH_TEXT, type WorkbenchLang } from '../i18n/workbench'
import { WORKBENCH_CRM_TEXT } from '../i18n/workbenchCrm'
import {
  CSRF_FAILED,
  PASSWORD_CHANGE_REQUIRED,
  logInFromCrm,
  logOut,
  readSession,
  type CrmLogin,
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
// keeps its own rules; while its answer has not come, a 401 goes to the
// sign-in with nothing said, the server having maybe ended the session for it
// (CHAT-TASK-138), and once it was not confirmed, with `expired` again. An answer that comes after the page it was asked from
// has gone -- signed out, gone to change the password -- does nothing: the
// view a request was made from is compared with the one shown when it answers.
//
// Since CHAT-TASK-110 the inbox may find, after a 403 csrf_failed, that the
// same person signed in again elsewhere: its session is swapped for the one
// read, the inbox staying as it is and counting as the same view; or someone
// else did, and the page starts over as on opening.
//
// Since CHAT-TASK-127 the page may come from the CRM, with a one-time token
// after `#crm=` (WorkbenchCrm.tsx), taken out of the address before anything is
// asked, and again whenever the fragment becomes one while the page is open,
// which starts it over, words half written included. Until the inbox or another
// card is up, `crm_open`. The session is read first: nobody signed in, or the
// same CRM user, sends the token; anyone else is asked whether to switch, and
// staying drops it. A token empty or too long is never sent, and is refused as
// a 401 is. Sent, a 200 opens the inbox and the conversation it gives, or with
// none writes `not_opened` when the token named one; 401 and 422 are the link
// that did not work, 429 sign-in paused, each with one button, by whether
// someone was signed in before; 404 the workbench off. Anything else, an answer
// not read or none within 15 seconds is "can't connect", and the retry reads
// the session again and sends nothing by itself: the server may have used the
// token already, so when it is that person signed in, the inbox opens on the
// token's conversation without sending it twice. One sent at a time; a token
// come meanwhile waits for the answer, and then the last one starts over.
//
// An account bound to a CRM user signed out by the server goes to the sign-in
// with `crm_out` where `expired` is; one signing out themselves as before, a
// 401 while that is on its way included.

type View =
  | { kind: 'loading' }
  | { kind: 'off' }
  | { kind: 'down'; carried: Carried | null }
  | { kind: 'login'; brought: Notice | null }
  // `visit`: one number for as long as the inbox stays up, its session swapped or not.
  // `start`: the conversation to open first; `notOpened`: the one come for could not be.
  | {
      kind: 'home'
      session: WorkbenchSession
      carried: Carried | null
      visit: number
      start: number | null
      notOpened: boolean
    }
  | { kind: 'password'; session: WorkbenchSession; forced: boolean; carried: Carried | null }
  // From the CRM: opening; someone else signed in, asked whether to switch; the link refused.
  | { kind: 'crm_open' }
  | { kind: 'crm_switch'; session: WorkbenchSession; busy: boolean }
  | { kind: 'crm_refused'; paused: boolean; signedIn: boolean }

let visits = 0

function home(session: WorkbenchSession, carried: Carried | null, start: number | null = null, notOpened = false): View {
  visits += 1
  return { kind: 'home', session, carried, visit: visits, start, notOpened }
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

function arrived(session: WorkbenchSession, carried: Carried | null, start: number | null = null, notOpened = false): View {
  if (session.must_change_password) return { kind: 'password', session, forced: true, carried }
  return home(session, carried, start, notOpened)
}

/** The sign-in's notice for a session the server ended: `crm_out` for an account come from the CRM. */
function signedOut(session: WorkbenchSession | null): Notice {
  return session !== null && session.crm_user_ref !== null ? 'crm_out' : 'expired'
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
  // Read before anything is asked, and the same however often React draws this first.
  const [brought] = useState(arrivalOnOpening)
  const [view, setView] = useState<View>(brought === null ? { kind: 'loading' } : { kind: 'crm_open' })
  // The view last asked for, at once, before React draws it.
  const current = useRef<View>(view)
  // The token from the CRM the page is on, in memory only; null once used or dropped.
  const crm = useRef<Arrival | null>(brought)
  // One more for each read of the session on opening: only the latest one's answer counts.
  const readings = useRef(0)
  // A token on its way to the server, and the last one come meanwhile.
  const submitting = useRef(false)
  const waiting = useRef<Arrival | null>(null)
  // The page a sign-out is on its way from, until its answer comes.
  const signingOut = useRef<View | null>(null)

  const go = useCallback((next: View) => {
    current.current = next
    setView(next)
  }, [])

  // The page holds the token from here on.
  useEffect(() => forgetOpening(), [])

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

  // Everything below reads refs, `go` and setters only, so any render's copy does the same.
  function open(carried: Carried | null) {
    readings.current += 1
    const mine = readings.current
    readSession().then(
      (session) => {
        if (mine === readings.current) sessionRead(session, carried)
      },
      (failure: unknown) => {
        if (mine === readings.current) sessionNotRead(failure, carried)
      },
    )
  }

  function sessionRead(session: WorkbenchSession, carried: Carried | null) {
    const arrival = crm.current
    if (arrival === null) {
      go(arrived(session, carried))
      return
    }
    if (!arrival.usable) {
      refused(false, true)
      return
    }
    if (!sameCrmUser(arrival, session.crm_user_ref)) {
      go({ kind: 'crm_switch', session, busy: false })
      return
    }
    if (!arrival.sent) {
      submit(arrival, true)
      return
    }
    // Sent before without an answer, and that person is signed in: it was used.
    crm.current = null
    go(arrived(session, null, arrival.conv))
  }

  function sessionNotRead(failure: unknown, carried: Carried | null) {
    const arrival = crm.current
    if (arrival !== null && failure instanceof ApiError && failure.status === 401 && failure.message === 'not_authenticated') {
      if (arrival.usable) submit(arrival, false)
      else refused(false, false)
      return
    }
    if (failure instanceof ApiError && failure.status === 404) crm.current = null
    go(openingFailed(failure, carried))
  }

  // The token sent, once: `signedIn` is whether someone was signed in before it.
  function submit(arrival: Arrival, signedIn: boolean) {
    if (submitting.current) return
    submitting.current = true
    arrival.sent = true
    // A read of the session still to come is not the page's any longer.
    readings.current += 1
    logInFromCrm(arrival.token).then(
      (login) => answered(() => loggedIn(arrival, login)),
      (failure: unknown) => answered(() => notLoggedIn(failure, signedIn)),
    )
  }

  // The answer to the token sent: the last token come meanwhile, if any, starts over instead.
  function answered(then: () => void) {
    submitting.current = false
    const next = waiting.current
    if (next !== null) {
      waiting.current = null
      startOver(next)
      return
    }
    then()
  }

  function loggedIn(arrival: Arrival, { session, open_conversation }: CrmLogin) {
    crm.current = null
    go(arrived(session, null, open_conversation, open_conversation === null && arrival.conv !== null))
  }

  function notLoggedIn(failure: unknown, signedIn: boolean) {
    const status = failure instanceof ApiError ? failure.status : null
    if (status === 401 || status === 422 || status === 429) {
      refused(status === 429, signedIn)
      return
    }
    if (status === 404) {
      crm.current = null
      go({ kind: 'off' })
      return
    }
    // Kept, as sent: the retry reads the session again and sends nothing by itself.
    go({ kind: 'down', carried: null })
  }

  function refused(paused: boolean, signedIn: boolean) {
    crm.current = null
    go({ kind: 'crm_refused', paused, signedIn })
  }

  // As on opening, with this token, or none.
  function startOver(arrival: Arrival | null) {
    crm.current = arrival
    reopen(null)
  }

  // The latest copy, for what outlives a render: the first read and the address changing.
  const flow = useRef({ open, startOver })
  useEffect(() => {
    flow.current = { open, startOver }
  })

  useEffect(() => flow.current.open(null), [])

  // A token pasted into the address of this tab: as on opening, once the token on its way is answered.
  useEffect(() => {
    function changed() {
      const arrival = takeArrival()
      if (arrival === null) return
      if (submitting.current) waiting.current = arrival
      else flow.current.startOver(arrival)
    }
    window.addEventListener('hashchange', changed)
    return () => window.removeEventListener('hashchange', changed)
  }, [])

  function reopen(carried: Carried | null) {
    go(crm.current === null ? { kind: 'loading' } : { kind: 'crm_open' })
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
      // The server may have ended the session for the sign-out on its way: nothing to tell.
      const out = signingOut.current !== null && samePage(signingOut.current, here)
      toLogin(out ? null : signedOut(here.kind === 'home' || here.kind === 'password' ? here.session : null))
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
    signingOut.current = here
    try {
      await logOut(session.csrf_token)
    } catch (failure) {
      if (signingOut.current === here) signingOut.current = null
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
    if (signingOut.current === here) signingOut.current = null
    if (samePage(current.current, here)) toLogin(null)
    return true
  }

  const look: Look = {
    lang,
    theme,
    t: { ...WORKBENCH_TEXT[lang], crm_out: WORKBENCH_CRM_TEXT[lang].crm_out },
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
          key={here.visit}
          look={look}
          session={session}
          brought={here.carried}
          start={here.start}
          notOpened={here.notOpened}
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
          onExpired={() => toLogin(signedOut(session))}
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
    case 'crm_open':
      return <CrmOpening look={look} />
    case 'crm_switch': {
      const asked = view
      return (
        <CrmSwitch
          look={look}
          username={asked.session.username}
          busy={asked.busy}
          onSwitch={() => {
            const arrival = crm.current
            if (arrival === null || submitting.current || current.current !== asked) return
            go({ ...asked, busy: true })
            submit(arrival, true)
          }}
          onStay={() => {
            if (current.current === asked) startOver(null)
          }}
        />
      )
    }
    case 'crm_refused':
      return (
        <CrmRefused
          look={look}
          paused={view.paused}
          signedIn={view.signedIn}
          onInbox={() => startOver(null)}
          onSignIn={() => toLogin(null)}
        />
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
