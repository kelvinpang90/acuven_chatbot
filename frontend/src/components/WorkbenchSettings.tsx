import { createContext, useContext, useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { ApiError } from '../api'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_INBOX_TEXT } from '../i18n/workbenchInbox'
import { WORKBENCH_SETTINGS_TEXT } from '../i18n/workbenchSettings'
import { CSRF_FAILED, NO_ANSWER, PASSWORD_CHANGE_REQUIRED, SUPERVISOR_ONLY } from '../workbenchApi'
import WorkbenchGroups from './WorkbenchGroups'
import type { SessionCheck } from './WorkbenchHome'
import WorkbenchRules from './WorkbenchRules'
import WorkbenchTopics from './WorkbenchTopics'

// The supervisor's settings (CHAT-TASK-120), after the boards groups-desktop,
// groups-desktop-zh, groups-phone, settings-menu-phone, settings-loading and
// settings-load-failed, and the README's rules for the settings.
//
// Drawn by the page over the inbox, which stays where it was underneath
// (WorkbenchHome.tsx). From 1000 pixels, under the page's own header, a column
// on the left picks the part and the part's own column, at most 760 pixels,
// scrolls on the right. Narrower, the whole page: a header of its own with the
// back button and `set`, the parts in a row under it, and the part under them;
// the back button goes back to the chats and has the focus on opening. The part
// is in the same place in both, so a window widened or narrowed keeps what is
// being changed in it.
//
// The parts: assignment (CHAT-TASK-121), the one shown on opening; the groups,
// created, renamed and deleted since CHAT-TASK-122, their members chosen since
// CHAT-TASK-123; and the topics (CHAT-TASK-124, WorkbenchTopics.tsx), which a
// group that topics go to leads to. A part is drawn afresh each time it is
// picked, and so read again; what it read for the one before is dropped.
//
// Since CHAT-TASK-121 the way every change of the settings goes, written here
// once for the parts that change something (`useSettingsChange`): one at a time,
// a second press doing nothing while one is on its way, and meanwhile neither
// the other parts nor the way back to the chats can be pressed (`busy`); signing
// out, changing the password and an alert with a conversation are not held up,
// and an answer that comes once the part has gone does nothing. A 401 or 403
// password_change_required is the page's (`lost`). A 403 csrf_failed checks the
// session (`recheck`): the same person's new token is taken, and the change is
// one not done, not sent again behind the person's back. A 403 supervisor_only
// reads the session again (`demoted`): no longer a supervisor, or the session not
// read, the page says so (settings-not-lead) and the part goes; still one, the
// change is one not done. A change done is an operation, which the backend counts
// itself.
//
// A part with changes not saved says so (`onChanged`): going to another part,
// back to the chats, changing the password, signing out or opening an alert's
// conversation then first ask `leave_h` (`LeaveAsk`, held by the page).

/** The parts of the settings, in order; the first is shown on opening. */
type Part = 'p_rules' | 'p_groups' | 'p_topics'

const PARTS: Part[] = ['p_rules', 'p_groups', 'p_topics']

/** What the page gives the settings' changes, as it is when an answer comes. */
export interface SettingsHooks {
  csrfToken: () => string
  recheck: (conversation: number | null) => Promise<SessionCheck>
  /** The conversation to check the session by: the one open, else the list's first, else none. */
  checkBy: () => number | null
  /** Refused as supervisor_only: the session read again; `lead` while still a supervisor, else the page has moved on. */
  demoted: () => Promise<'lead' | 'moved'>
}

/** How a change went: done, with the answer; not done, with the status and code; or the page has moved on. */
export type Changed<T> = { kind: 'done'; value: T } | { kind: 'failed'; status: number; code: string } | { kind: 'moved' }

interface Place {
  hooks: SettingsHooks
  lost: (failure: unknown) => boolean
  onBusy: (busy: boolean) => void
  onChanged: (changed: boolean) => void
}

const SettingsPlace = createContext<Place | null>(null)

export default function WorkbenchSettings({
  lang,
  t,
  wide,
  busy,
  hooks,
  onBack,
  onLost,
  onBusy,
  onChanged,
  ask,
}: {
  lang: WorkbenchLang
  t: WorkbenchText
  wide: boolean
  /** A change on its way: the parts and the way back are off meanwhile. */
  busy: boolean
  hooks: SettingsHooks
  /** Back to the chats, as they were. */
  onBack: () => void
  /** True when the page has taken the failure to read in hand. */
  onLost: (failure: unknown) => boolean
  onBusy: (busy: boolean) => void
  /** Whether the part shown has changes not saved. */
  onChanged: (changed: boolean) => void
  /** Go, or first ask leave_h when there are changes not saved. */
  ask: (go: () => void) => void
}) {
  const words = WORKBENCH_SETTINGS_TEXT[lang]
  const inbox = WORKBENCH_INBOX_TEXT[lang]
  const [part, setPart] = useState<Part>(PARTS[0])
  const back = useRef<HTMLButtonElement>(null)
  // The parts' buttons, on the left or in the row, whichever is drawn.
  const partButtons = useRef(new Map<Part, HTMLButtonElement>())
  const place: Place = { hooks, lost: onLost, onBusy, onChanged }

  // Narrow, the menu that opened this is gone: the focus goes to the back
  // button. On opening only; a window narrowed later keeps the focus where it is.
  const opening = useRef(wide)
  useEffect(() => {
    if (!opening.current) back.current?.focus()
  }, [])

  function pick(next: Part) {
    if (next === part || busy) return
    ask(() => setPart(next))
  }

  function holdPart(each: Part) {
    return (element: HTMLButtonElement | null) => {
      if (element) partButtons.current.set(each, element)
      else partButtons.current.delete(each)
    }
  }

  const body =
    part === 'p_rules' ? (
      <WorkbenchRules key={part} lang={lang} t={t} wide={wide} />
    ) : part === 'p_groups' ? (
      <SettingsPane>
        <WorkbenchGroups
          key={part}
          lang={lang}
          t={t}
          onLost={onLost}
          onRules={() => pick('p_rules')}
          onTopics={() => pick('p_topics')}
        />
      </SettingsPane>
    ) : (
      <SettingsPane>
        <WorkbenchTopics
          key={part}
          lang={lang}
          t={t}
          onLost={onLost}
          onFocusPart={() => partButtons.current.get('p_topics')?.focus()}
        />
      </SettingsPane>
    )

  // Each slot keeps its place whatever the width, the part's above all.
  return (
    <SettingsPlace.Provider value={place}>
      <div className={wide ? 'wb-settings' : 'wb-settings wb-settings-phone'}>
        {wide && (
          <nav className="wb-set-side" aria-label={words.set}>
            <h1>{words.set}</h1>
            {PARTS.map((each) => (
              <button
                key={each}
                ref={holdPart(each)}
                type="button"
                aria-current={each === part ? 'true' : undefined}
                disabled={busy && each !== part}
                onClick={() => pick(each)}
              >
                {words[each]}
              </button>
            ))}
          </nav>
        )}
        {!wide && (
          <header className="wb-chat-head">
            <button
              ref={back}
              type="button"
              className="wb-back"
              aria-label={inbox.back}
              title={inbox.back}
              disabled={busy}
              onClick={onBack}
            >
              <BackArrow />
            </button>
            <div className="wb-chat-heads">
              <h1>{words.set}</h1>
            </div>
          </header>
        )}
        {!wide && (
          <div className="wb-set-parts">
            <div className="wb-tabs" role="group" aria-label={words.set}>
              {PARTS.map((each) => (
                <button
                  key={each}
                  ref={holdPart(each)}
                  type="button"
                  aria-pressed={each === part}
                  disabled={busy && each !== part}
                  onClick={() => pick(each)}
                >
                  {words[each]}
                </button>
              ))}
            </div>
          </div>
        )}
        {body}
      </div>
    </SettingsPlace.Provider>
  )
}

/** A part's column, the one that scrolls; `after`, what sits under it, against the bottom edge. */
export function SettingsPane({ children, after }: { children: ReactNode; after?: ReactNode }) {
  return (
    <main className="wb-set-right">
      <div className="wb-set-pane">
        <div className="wb-set-inner">{children}</div>
      </div>
      {after}
    </main>
  )
}

/** A part's changes, as the comment at the top says. */
export function useSettingsChange() {
  const given = useContext(SettingsPlace)!
  const place = useRef(given)
  const [busy, setBusy] = useState(false)
  const sending = useRef(false)
  const mounted = useRef(false)

  useEffect(() => {
    place.current = given
  })

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      place.current.onBusy(false)
      place.current.onChanged(false)
    }
  }, [])

  useEffect(() => {
    place.current.onBusy(busy)
  }, [busy])

  /** Run `work`, the request and what follows it, unless one is on its way already: whether it was run. */
  function run(work: () => Promise<void>): boolean {
    if (sending.current) return false
    sending.current = true
    setBusy(true)
    void work().finally(() => {
      sending.current = false
      if (mounted.current) setBusy(false)
    })
    return true
  }

  /** Send the change, given the token to send, and take the answers every change takes alike. */
  async function send<T>(request: (csrfToken: string) => Promise<T>): Promise<Changed<T>> {
    let failure: unknown
    try {
      const value = await request(place.current.hooks.csrfToken())
      return mounted.current ? { kind: 'done', value } : { kind: 'moved' }
    } catch (caught) {
      failure = caught
    }
    if (!mounted.current) return { kind: 'moved' }
    const status = failure instanceof ApiError ? failure.status : NO_ANSWER
    const code = failure instanceof ApiError ? failure.message : ''
    const { hooks, lost } = place.current
    if ((status === 401 || (status === 403 && code === PASSWORD_CHANGE_REQUIRED)) && lost(failure)) return { kind: 'moved' }
    if (status === 403 && (code === CSRF_FAILED || code === SUPERVISOR_ONLY)) {
      const now = code === CSRF_FAILED ? await hooks.recheck(hooks.checkBy()) : await hooks.demoted()
      if (now === 'moved' || !mounted.current) return { kind: 'moved' }
      return { kind: 'failed', status: NO_ANSWER, code: '' }
    }
    return { kind: 'failed', status, code }
  }

  return {
    busy,
    run,
    send,
    /** Whether the part is still drawn: an answer that comes after does nothing. */
    here: () => mounted.current,
    lost: (failure: unknown) => place.current.lost(failure),
    changed: (on: boolean) => place.current.onChanged(on),
  }
}

/** A part's changes, handed to a dialog of its own that changes something for it. */
export type SettingsChange = ReturnType<typeof useSettingsChange>

/**
 * Leave without saving? (settings-leave-phone): the browser's own modal dialog,
 * in the middle from 1000 pixels and against the bottom edge narrower. Keep
 * editing, Esc, the close button and a click outside all stay.
 */
export function LeaveAsk({ lang, onStay, onLeave }: { lang: WorkbenchLang; onStay: () => void; onLeave: () => void }) {
  const words = WORKBENCH_SETTINGS_TEXT[lang]
  const inbox = WORKBENCH_INBOX_TEXT[lang]
  const dialog = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const shown = dialog.current
    if (shown && !shown.open) shown.showModal()
  }, [])

  function stay() {
    dialog.current?.close()
  }

  function outside(event: MouseEvent<HTMLDialogElement>) {
    if (event.target === event.currentTarget) stay()
  }

  return (
    <dialog ref={dialog} className="wb-menu wb-leave" aria-label={words.leave_h} onClose={onStay} onClick={outside}>
      <div className="wb-sheet">
        <div className="wb-sheet-head">
          <h2 className="wb-sheet-title">{words.leave_h}</h2>
          <button type="button" className="wb-close" aria-label={inbox.close} title={inbox.close} onClick={stay}>
            <svg
              aria-hidden="true"
              width="22"
              height="22"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </div>
        <p className="wb-leave-sub">{words.leave_sub}</p>
        <div className="wb-ends">
          <button type="button" className="wb-secondary" onClick={stay}>
            {words.stay}
          </button>
          <button type="button" className="wb-danger" onClick={onLeave}>
            {words.leave}
          </button>
        </div>
      </div>
    </dialog>
  )
}

/** No longer a supervisor (settings-not-lead): what was being changed was not saved; back goes to the chats. */
export function NotLead({ lang, onBack }: { lang: WorkbenchLang; onBack: () => void }) {
  const words = WORKBENCH_SETTINGS_TEXT[lang]
  return (
    <div className="wb-settings wb-set-lost">
      <div className="wb-blank">
        <h2>{words.not_lead}</h2>
        <p>{words.not_lead_sub}</p>
        <button type="button" className="wb-secondary" onClick={onBack}>
          {WORKBENCH_INBOX_TEXT[lang].back}
        </button>
      </div>
    </div>
  )
}

/** A part being read (settings-loading): the same bones for every part. */
export function SettingsBones() {
  const line = (index: number) => (
    <div key={index} className="wb-set-row">
      <div>
        <span className="wb-bone" style={{ display: 'block', width: 150, height: 16 }} />
        <span className="wb-bone" style={{ display: 'block', width: '78%', height: 12, marginTop: 9 }} />
      </div>
      <span className="wb-bone" style={{ width: 84, height: 40 }} />
    </div>
  )
  return (
    <div className="wb-set-bones" aria-busy="true">
      <span className="wb-bone" style={{ width: 'min(420px, 100%)', height: 18 }} />
      {[3, 2, 2].map((rows, card) => (
        <section key={card} className="wb-set-card">
          {Array.from({ length: rows }, (_, index) => line(index))}
        </section>
      ))}
    </div>
  )
}

/** A part not read (settings-load-failed): set_bad, bad_sub and Try again. */
export function SettingsBad({ lang, t, onRetry }: { lang: WorkbenchLang; t: WorkbenchText; onRetry: () => void }) {
  return (
    <div className="wb-blank">
      <h2>{WORKBENCH_SETTINGS_TEXT[lang].set_bad}</h2>
      <p>{WORKBENCH_INBOX_TEXT[lang].bad_sub}</p>
      <button type="button" className="wb-secondary" onClick={onRetry}>
        {t.retry}
      </button>
    </div>
  )
}

function BackArrow() {
  return (
    <svg
      aria-hidden="true"
      width="24"
      height="24"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M15 5l-7 7 7 7" />
    </svg>
  )
}
