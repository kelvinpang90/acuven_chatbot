import { useEffect, useRef, useState } from 'react'
import { ApiError } from '../api'
import type { WorkbenchLang } from '../i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../i18n/workbenchAssign'
import {
  CSRF_FAILED,
  NO_ANSWER,
  PASSWORD_CHANGE_REQUIRED,
  UNREADABLE,
  setPresence,
  type ChangesFeed,
  type WorkbenchPresence as Presence,
} from '../workbenchApi'
import type { SessionCheck } from './WorkbenchHome'

// Online or away (CHAT-TASK-113), after the boards assign-desktop,
// assign-desktop-zh, assign-phone, assign-phone-zh, assign-auto-away-phone and
// assign-status-failed-phone: the row at the top of the list, drawn only when
// the list's last answer that worked has a number that assigns chats by itself
// (`shown`), and only once the changes have named the one signed in among the
// colleagues, by username. Online: `on`, `on_sub` and Set as away; away:
// `off`, `off_sub` and Go online, the main button.
//
// Pressed, the button is disabled until the answer, so a double click sends
// once; a 200 is the presence from then on. The changes asked before the
// answer, or the failure, or the 15 seconds without one -- asked before the
// press or while it was on its way alike -- do not count for the one signed in:
// what they say of them is a moment old. Away pressed and no answer had (none,
// 502, 504, or a 200 not read) may still have landed: an away the changes give
// later is this page's, until the page sees them online again. Any failure is
// `not_set`, red, under the row, the button ready again; it goes with the next
// press, or once the presence is the one asked for.
//
// 401 and 403 password_change_required are the page's (`onLost`). 403
// csrf_failed checks the session (`recheck`, WorkbenchHome's) by the
// conversation open, else the list's first, else none and the page starts
// over: the same person, the new token in use, is `not_set`, and nothing is
// pressed again for them; not checked is `not_set` too, and the next press
// checks first, nothing sent under the token until then.
//
// Set to away and not by this page, once this page has seen them online (the
// changes said so, or a 200): `auto_off`, the row yellow, until online again.
// In memory only: the page opened again does not know it any more.

/** What the page gives the row, as it is when an answer comes. */
export interface PresenceHooks {
  csrfToken: () => string
  recheck: (conversation: number | null) => Promise<SessionCheck>
}

interface Status {
  // As last heard; null, and no row, until the changes name the one signed in.
  own: Presence | null
  auto: boolean
  busy: boolean
  // The presence asked for and not set.
  failed: Presence | null
}

/** A failure after which the presence asked for may have been set all the same. */
function unanswered(failure: unknown): boolean {
  if (!(failure instanceof ApiError)) return true
  const { status } = failure
  if (status === NO_ANSWER || status === 502 || status === 504) return true
  return status >= 200 && status < 300 && failure.message === UNREADABLE
}

export default function WorkbenchPresence({
  lang,
  username,
  shown,
  feed,
  hooks,
  checkBy,
  onLost,
}: {
  lang: WorkbenchLang
  username: string
  /** Whether a number the list last gave assigns chats by itself. */
  shown: boolean
  feed: ChangesFeed
  hooks: PresenceHooks
  /** The conversation to check the session by: the one open, else the list's first, else none. */
  checkBy: () => number | null
  onLost: (failure: unknown) => boolean
}) {
  const words = WORKBENCH_ASSIGN_TEXT[lang]
  const [status, setStatus] = useState<Status>({ own: null, auto: false, busy: false, failed: null })
  // The status as drawn last, for the listener and the press, which outlive a render.
  const now = useRef(status)
  // Set at once, before the disabled button is drawn: a double click sends once.
  const sending = useRef(false)
  // While a press has no result, and the feed's mark when it had one: the rounds
  // asked before that say nothing of the one signed in.
  const pending = useRef(false)
  const settled = useRef(0)
  const seenOnline = useRef(false)
  // Away was pressed here, and what the changes say of away since is this page's.
  const pressedAway = useRef(false)
  // Refused as csrf_failed, the session not checked since: checked before the next.
  const owed = useRef(false)
  const given = useRef({ username, hooks, checkBy, onLost })

  useEffect(() => {
    given.current = { username, hooks, checkBy, onLost }
  })

  function update(changed: Partial<Status>) {
    now.current = { ...now.current, ...changed }
    setStatus(now.current)
  }

  useEffect(
    () =>
      feed.listen(({ colleagues, asked }) => {
        if (colleagues === undefined || asked === undefined) return
        if (pending.current || asked < settled.current) return
        const presence = colleagues.find((colleague) => colleague.username === given.current.username)?.presence
        const heard: Presence | null = presence === 'online' || presence === 'away' ? presence : null
        if (heard === 'online') {
          seenOnline.current = true
          pressedAway.current = false
        }
        const { failed } = now.current
        update({
          own: heard,
          auto: heard === 'away' && seenOnline.current && !pressedAway.current,
          failed: failed !== null && failed === heard ? null : failed,
        })
      }),
    [feed],
  )

  function settle() {
    pending.current = false
    settled.current = feed.mark()
  }

  function done(failed: Presence | null) {
    sending.current = false
    update({ busy: false, failed })
  }

  async function press() {
    const { own } = now.current
    if (sending.current || own === null) return
    const wanted: Presence = own === 'online' ? 'away' : 'online'
    sending.current = true
    pending.current = true
    update({ busy: true, failed: null })
    const { hooks: page, checkBy: by, onLost: lost } = given.current
    if (owed.current) {
      const checked = await page.recheck(by())
      if (checked === 'moved') return
      if (checked === 'unsure') {
        settle()
        done(wanted)
        return
      }
      owed.current = false
    }
    let set: Presence
    try {
      set = await setPresence(page.csrfToken(), wanted)
    } catch (failure) {
      settle()
      const code = failure instanceof ApiError ? failure.message : ''
      const refused = failure instanceof ApiError ? failure.status : NO_ANSWER
      if ((refused === 401 || (refused === 403 && code === PASSWORD_CHANGE_REQUIRED)) && lost(failure)) return
      if (refused === 403 && code === CSRF_FAILED) {
        const checked = await page.recheck(by())
        if (checked === 'moved') return
        owed.current = checked === 'unsure'
      } else if (wanted === 'away' && unanswered(failure)) {
        pressedAway.current = true
      }
      done(wanted)
      return
    }
    settle()
    if (set === 'online') {
      seenOnline.current = true
      pressedAway.current = false
    } else if (wanted === 'away') {
      pressedAway.current = true
    }
    update({ own: set, auto: false })
    done(null)
  }

  if (!shown || status.own === null) return null
  const online = status.own === 'online'
  return (
    <>
      <div className={status.auto ? 'wb-status wb-status-auto' : 'wb-status'} role="status">
        <div>
          <b>
            <span className={online ? 'wb-presence-dot wb-presence-dot-on' : 'wb-presence-dot'} aria-hidden="true" />
            {online ? words.on : words.off}
          </b>
          <p>{online ? words.on_sub : status.auto ? words.auto_off : words.off_sub}</p>
        </div>
        <button type="button" className={online ? 'wb-secondary' : 'wb-primary'} disabled={status.busy} onClick={press}>
          {online ? words.go_off : words.go_on}
        </button>
      </div>
      {status.failed !== null && (
        <div className="wb-notice wb-notice-err wb-status-bad" role="alert">
          {words.not_set}
        </div>
      )}
    </>
  )
}
