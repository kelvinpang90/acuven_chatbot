import { useEffect, useRef, useState, type MouseEvent, type RefObject } from 'react'
import { ApiError } from '../api'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT, type WorkbenchAssignText } from '../i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT } from '../i18n/workbenchInbox'
import {
  ANSWER_WAIT_MS,
  CSRF_FAILED,
  NO_ANSWER,
  PASSWORD_CHANGE_REQUIRED,
  markNoticeRead,
  momentIn,
  readNotices,
  type ChangesFeed,
  type WorkbenchNotice,
} from '../workbenchApi'
import type { SessionCheck } from './WorkbenchHome'

// The alerts in the header (CHAT-TASK-119), after the boards alerts-desktop,
// alerts-phone, alerts-phone-zh, alerts-empty and alerts-failed: a bell in both
// headers, numbers that assign chats or not. Its number is the changes'
// `unread_notices` (the feed's `notices`), none at 0 and 99+ past 99; a screen
// reader hears `alerts` or `alerts_n`. Narrow with a conversation open there is
// no header, and so no bell.
//
// Pressed, the alerts open: from the top right from 1000 pixels, against the
// bottom edge narrower, as the account menu; the browser's modal dialog, closed
// by a click outside, Esc or the close button, the focus back on the bell. Each
// opening reads the first page: a skeleton meanwhile, `alerts_bad` with
// `bad_sub` and a retry when it is not read, `no_alerts` when there is nothing
// to show. Show more reads the page before `next_before`, added after; one not
// read leaves the button, with `bad_sub` beside it. While open, a round whose
// count is not the one before reads the first page again, merged in by id; one
// this page is marking or has marked read stays read, and a read that fails
// leaves what is shown, nothing said. Opening is not reading.
//
// A notice says its kind's sentence, its time as one put in a sentence; a kind
// not known, or a name it needs not given, is not shown, but is unread all the
// same. Pressed, one unread is read on the page at once and marked read; one
// with a conversation closes the alerts and opens it as a row does, not waiting
// for the answer. A mark that fails is unread again, nothing said; a 404 is read.
//
// Mark all as read, while the count is above 0: the unread ones, the ones not
// shown included, marked newest first, one at a time, the older pages read as
// it goes, until none is left; the button off meanwhile, the notices still to be
// pressed one by one, none marked twice. One that fails, or a page not read,
// stops it, the rest unread, and it may be pressed again. Whatever marks, the
// count goes down at once, and back up for one that failed; until each mark has
// its answer, the rounds asked before it do not change it.
//
// 401 and 403 password_change_required are the page's (`lost`). 403 csrf_failed
// checks the session (`recheck`) as the row online or away does: the mark is
// one that failed, and when not checked the next mark checks first.

/** What the page gives the alerts, as it is when an answer comes. */
export interface NoticeHooks {
  csrfToken: () => string
  recheck: (conversation: number | null) => Promise<SessionCheck>
  /** The conversation to check the session by: the one open, else the list's first, else none. */
  checkBy: () => number | null
  lost: (failure: unknown) => boolean
  /** Open the conversation, as its row does. */
  openChat: (conversation: number) => void
}

type Shown =
  | { kind: 'loading' }
  | { kind: 'failed' }
  | {
      kind: 'ready'
      // Newest first, each id once, the ones not shown included.
      items: WorkbenchNotice[]
      next: number | null
      more: 'idle' | 'busy' | 'failed'
    }

/** How marking one went: `moved`, the page moving on. */
type Marked = 'done' | 'failed' | 'moved'

export interface Alerts {
  // As the rounds give it, less what this page is marking; null before the first.
  count: number | null
  open: boolean
  shown: Shown
  // Marked read here, or being marked.
  marked: ReadonlySet<number>
  allBusy: boolean
  bell: RefObject<HTMLButtonElement | null>
  show: () => void
  close: () => void
  retry: () => void
  more: () => Promise<boolean>
  pick: (notice: WorkbenchNotice) => void
  readAll: () => Promise<void>
}

/** Newest first, each id once, the later given kept. */
function ordered(items: WorkbenchNotice[]): WorkbenchNotice[] {
  const byId = new Map<number, WorkbenchNotice>()
  for (const item of items) byId.set(item.id, item)
  return [...byId.values()].sort((one, other) => other.id - one.id)
}

/** The kind's sentence, its names filled in; null for a kind not known or a name not given. */
function sentenceOf(notice: WorkbenchNotice, words: WorkbenchAssignText): string | null {
  const group = notice.group?.name || null
  const name = notice.subject?.name || null
  switch (notice.kind) {
    case 'queue_waiting':
      return group === null ? null : words.n_queue.replaceAll('{group}', group)
    case 'reply_timeout':
      return name === null ? null : words.n_timeout.replaceAll('{name}', name)
    case 'reclaimed_from_you':
      return words.n_you
    case 'account_changed':
      return name === null ? null : words.n_account.replaceAll('{name}', name)
    default:
      return null
  }
}

/** The alerts' state, for the page's life: the bell comes and goes with the header, this does not. */
export function useAlerts(feed: ChangesFeed, hooks: NoticeHooks): Alerts {
  const [count, setCount] = useState<number | null>(null)
  const [open, setOpen] = useState(false)
  const [shown, setShown] = useState<Shown>({ kind: 'loading' })
  const [marked, setMarked] = useState<ReadonlySet<number>>(() => new Set())
  const [allBusy, setAllBusy] = useState(false)
  const bell = useRef<HTMLButtonElement>(null)
  const given = useRef(hooks)
  // As drawn last, for the listener and the answers, which outlive a render.
  const now = useRef<{ count: number | null; open: boolean; shown: Shown; marked: ReadonlySet<number> }>({
    count: null,
    open: false,
    shown: { kind: 'loading' },
    marked: new Set(),
  })
  // One more at each opening, closing and retry: a read answered after is dropped.
  const turn = useRef(0)
  // Marks without an answer, and the feed's mark when the last had one: the rounds asked before say a moment old.
  const pending = useRef(0)
  const settled = useRef(0)
  // The count the last round gave.
  const heard = useRef<number | null>(null)
  // Refused as csrf_failed, the session not checked since: checked before the next.
  const owed = useRef(false)
  // Mark all as read: which run, and whether one is on.
  const run = useRef(0)
  const running = useRef(false)
  const moreOn = useRef<Promise<boolean> | null>(null)
  const refocus = useRef(false)

  useEffect(() => {
    given.current = hooks
  })

  function countTo(value: number | null) {
    now.current.count = value
    setCount(value)
  }

  function adjust(by: number) {
    const before = now.current.count
    if (before !== null) countTo(before + by)
  }

  function change(next: (shown: Shown) => Shown) {
    now.current.shown = next(now.current.shown)
    setShown(now.current.shown)
  }

  function markHere(id: number, on: boolean) {
    const ids = new Set(now.current.marked)
    if (on) ids.add(id)
    else ids.delete(id)
    now.current.marked = ids
    setMarked(ids)
  }

  useEffect(
    () =>
      feed.listen(({ notices, asked }) => {
        if (notices === undefined || asked === undefined) return
        const before = heard.current
        heard.current = notices
        if (pending.current === 0 && asked > settled.current) countTo(notices)
        if (before !== null && before !== notices && now.current.open && now.current.shown.kind === 'ready') reread()
      }),
    [feed],
  )

  // Closed, the focus goes back to the bell, when there is one.
  useEffect(() => {
    if (open || !refocus.current) return
    refocus.current = false
    bell.current?.focus()
  }, [open])

  function readFirst() {
    turn.current += 1
    const mine = turn.current
    moreOn.current = null
    change(() => ({ kind: 'loading' }))
    readNotices(null).then(
      (page) => {
        if (mine !== turn.current) return
        change(() => ({ kind: 'ready', items: ordered(page.notices), next: page.next_before, more: 'idle' }))
      },
      (failure: unknown) => {
        if (mine !== turn.current || given.current.lost(failure)) return
        change(() => ({ kind: 'failed' }))
      },
    )
  }

  // The first page again, merged in by id. Given before the oldest shown with
  // more to come, Show more goes on from where it ends.
  function reread() {
    const mine = turn.current
    readNotices(null, { wait: ANSWER_WAIT_MS }).then(
      (page) => {
        if (mine !== turn.current) return
        change((before) => {
          if (before.kind !== 'ready') return before
          const apart =
            page.next_before !== null && page.notices.every((one) => before.items.every((held) => one.id > held.id))
          return {
            ...before,
            items: ordered([...before.items, ...page.notices]),
            next: apart ? page.next_before : before.next,
          }
        })
      },
      (failure: unknown) => {
        if (mine === turn.current) given.current.lost(failure)
      },
    )
  }

  function show() {
    if (now.current.open) return
    now.current.open = true
    setOpen(true)
    readFirst()
  }

  function close() {
    if (!now.current.open) return
    turn.current += 1
    run.current += 1
    running.current = false
    moreOn.current = null
    setAllBusy(false)
    refocus.current = true
    now.current.open = false
    setOpen(false)
  }

  /** The page before the oldest read, added after; whether it was read. The one on its way, if any. */
  function more(): Promise<boolean> {
    if (moreOn.current !== null) return moreOn.current
    const before = now.current.shown
    if (before.kind !== 'ready' || before.next === null) return Promise.resolve(false)
    const mine = turn.current
    const from = before.next
    change((held) => (held.kind === 'ready' ? { ...held, more: 'busy' } : held))
    const going: Promise<boolean> = readNotices(from)
      .then(
        (page) => {
          if (mine !== turn.current) return false
          change((held) =>
            held.kind === 'ready'
              ? { ...held, items: ordered([...held.items, ...page.notices]), next: page.next_before, more: 'idle' }
              : held,
          )
          return true
        },
        (failure: unknown) => {
          if (mine !== turn.current || given.current.lost(failure)) return false
          change((held) => (held.kind === 'ready' ? { ...held, more: 'failed' } : held))
          return false
        },
      )
      .finally(() => {
        if (moreOn.current === going) moreOn.current = null
      })
    moreOn.current = going
    return going
  }

  async function send(id: number): Promise<Marked> {
    const page = given.current
    if (owed.current) {
      const checked = await page.recheck(page.checkBy())
      if (checked === 'moved') return 'moved'
      if (checked === 'unsure') return 'failed'
      owed.current = false
    }
    try {
      await markNoticeRead(given.current.csrfToken(), id)
      return 'done'
    } catch (failure) {
      const code = failure instanceof ApiError ? failure.message : ''
      const refused = failure instanceof ApiError ? failure.status : NO_ANSWER
      if (refused === 404) return 'done'
      const { lost, recheck, checkBy } = given.current
      if ((refused === 401 || (refused === 403 && code === PASSWORD_CHANGE_REQUIRED)) && lost(failure)) return 'moved'
      if (refused === 403 && code === CSRF_FAILED) {
        const checked = await recheck(checkBy())
        if (checked === 'moved') return 'moved'
        owed.current = checked === 'unsure'
      }
      return 'failed'
    }
  }

  async function markOne(id: number): Promise<Marked> {
    markHere(id, true)
    pending.current += 1
    adjust(-1)
    const outcome = await send(id)
    pending.current -= 1
    settled.current = feed.mark()
    if (outcome !== 'done') {
      markHere(id, false)
      adjust(1)
    }
    return outcome
  }

  function pick(notice: WorkbenchNotice) {
    if (notice.read_at === null && !now.current.marked.has(notice.id)) void markOne(notice.id)
    if (notice.conversation_id === null) return
    close()
    given.current.openChat(notice.conversation_id)
  }

  async function readAll() {
    if (running.current) return
    running.current = true
    setAllBusy(true)
    run.current += 1
    const mine = run.current
    for (;;) {
      const held = now.current.shown
      if (held.kind !== 'ready') break
      const next = held.items.find((item) => item.read_at === null && !now.current.marked.has(item.id))
      if (next !== undefined) {
        if ((await markOne(next.id)) !== 'done') break
      } else if (held.next === null || !(await more())) {
        break
      }
      if (mine !== run.current) return
    }
    if (mine !== run.current) return
    running.current = false
    setAllBusy(false)
  }

  return {
    count,
    open,
    shown,
    marked,
    allBusy,
    bell,
    show,
    close,
    retry: readFirst,
    more,
    pick,
    readAll,
  }
}

/** The bell, in either header: its number on its corner while some are unread. */
export function AlertsBell({ alerts, lang }: { alerts: Alerts; lang: WorkbenchLang }) {
  const words = WORKBENCH_ASSIGN_TEXT[lang]
  const count = Math.max(0, alerts.count ?? 0)
  return (
    <button
      ref={alerts.bell}
      type="button"
      className="wb-bell"
      aria-haspopup="dialog"
      aria-expanded={alerts.open}
      aria-label={count > 0 ? words.alerts_n.replaceAll('{n}', String(count)) : words.alerts}
      title={words.alerts}
      onClick={alerts.show}
    >
      <svg
        aria-hidden="true"
        width="21"
        height="21"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M6 9a6 6 0 0 1 12 0c0 6 2.5 7 2.5 7h-17S6 15 6 9M10 20a2.3 2.3 0 0 0 4 0" />
      </svg>
      {count > 0 && (
        <span className="wb-count" aria-hidden="true">
          {count > 99 ? '99+' : count}
        </span>
      )}
    </button>
  )
}

const BONES = [220, 180, 240]

/** The alerts open: the browser's modal dialog, which the box fills, so a click on the dialog itself is outside. */
export function AlertsPopup({
  alerts,
  lang,
  t,
  wide,
}: {
  alerts: Alerts
  lang: WorkbenchLang
  t: WorkbenchText
  wide: boolean
}) {
  const words = WORKBENCH_ASSIGN_TEXT[lang]
  const inbox = WORKBENCH_INBOX_TEXT[lang]
  const dialog = useRef<HTMLDialogElement>(null)
  const { shown, marked } = alerts
  const count = Math.max(0, alerts.count ?? 0)

  useEffect(() => {
    const opened = dialog.current
    if (opened && !opened.open) opened.showModal()
  }, [])

  function outside(event: MouseEvent<HTMLDialogElement>) {
    if (event.target === event.currentTarget) alerts.close()
  }

  const listed =
    shown.kind === 'ready'
      ? shown.items.flatMap((item) => {
          const said = sentenceOf(item, words)
          return said === null ? [] : [{ item, said }]
        })
      : []

  return (
    <dialog
      ref={dialog}
      className={wide ? 'wb-alerts wb-alerts-pop' : 'wb-alerts wb-alerts-sheet'}
      aria-label={words.alerts}
      onClose={alerts.close}
      onClick={outside}
    >
      <section className="wb-alerts-box">
        <div className="wb-alerts-head">
          <h2>{words.alerts}</h2>
          {shown.kind === 'ready' && count > 0 && (
            // Not `disabled`, which would take the focus from whoever pressed it.
            <button type="button" className="wb-link" aria-disabled={alerts.allBusy} onClick={() => void alerts.readAll()}>
              {words.read_all}
            </button>
          )}
          <button type="button" className="wb-close" aria-label={inbox.close} title={inbox.close} onClick={alerts.close}>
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
        {shown.kind === 'loading' && (
          <ul className="wb-alert-list" aria-busy="true">
            {BONES.map((width, index) => (
              <li key={index} className="wb-alert">
                <span className="wb-alert-words">
                  <span className="wb-bone" style={{ display: 'block', width, height: 16 }} />
                  <span className="wb-bone" style={{ display: 'block', width: 64, height: 12, marginTop: 8 }} />
                </span>
              </li>
            ))}
          </ul>
        )}
        {shown.kind === 'failed' && (
          <div className="wb-blank">
            <h2>{words.alerts_bad}</h2>
            <p>{inbox.bad_sub}</p>
            <button type="button" className="wb-secondary" onClick={alerts.retry}>
              {t.retry}
            </button>
          </div>
        )}
        {shown.kind === 'ready' && listed.length === 0 && shown.next === null && (
          <div className="wb-blank">
            <h2>{words.no_alerts}</h2>
            <p>{words.no_alerts_sub}</p>
          </div>
        )}
        {shown.kind === 'ready' && (listed.length > 0 || shown.next !== null) && (
          <div className="wb-alert-rows">
            <ul className="wb-alert-list">
              {listed.map(({ item, said }) => {
                const unread = item.read_at === null && !marked.has(item.id)
                return (
                  <li key={item.id}>
                    <button
                      type="button"
                      className={unread ? 'wb-alert wb-alert-new' : 'wb-alert'}
                      data-notice={item.id}
                      onClick={() => alerts.pick(item)}
                    >
                      {unread ? <i role="img" aria-label={words.unread} /> : <i aria-hidden="true" />}
                      <span className="wb-alert-words">
                        <span className="wb-alert-said">{said}</span>
                        <time dateTime={item.created_at}>{momentIn(new Date(item.created_at), lang)}</time>
                      </span>
                    </button>
                  </li>
                )
              })}
            </ul>
            {shown.next !== null && (
              <div className="wb-more">
                <button
                  type="button"
                  className="wb-secondary"
                  aria-disabled={shown.more === 'busy'}
                  onClick={() => void alerts.more()}
                >
                  {inbox.more}
                </button>
                {shown.more === 'failed' && <p>{inbox.bad_sub}</p>}
              </div>
            )}
          </div>
        )}
      </section>
    </dialog>
  )
}
