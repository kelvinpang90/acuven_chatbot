import { ApiError } from '../api'
import type { WorkbenchLang } from '../i18n/workbench'
import type { WorkbenchInboxText } from '../i18n/workbenchInbox'
import {
  NO_ANSWER,
  PASSWORD_CHANGE_REQUIRED,
  Refusal,
  UNREADABLE,
  clockTime,
  dayOf,
  isToday,
  sameDay,
  sendReply,
  type ChangesFeed,
  type WorkbenchSummary,
} from '../workbenchApi'

// Replying to the customer (CHAT-TASK-109), after the boards inbox-desktop,
// chat-phone, chat-ai, chat-waiting, chat-waiting-phone, chat-other,
// chat-closed, chat-closed-phone and chat-unsent, the rules in
// docs/design/workbench/README.md and DESIGN_WORKBENCH.md's D-18, D-28, D-30
// and D-31.
//
// What has been written and what has been sent are the page's, in memory and
// nowhere else, kept for each conversation apart (`replyDesk`, one for the
// inbox's life): a chat closed and opened again finds its half-written words,
// and the replies not sent, as they were; an answer that comes meanwhile lands
// there too. Each reply gets an idempotency key of its own, the browser's
// randomUUID, and keeps it every time it is sent again, so that one that may
// have gone is never sent twice. One reply at a time is on its way in a
// conversation: Send and every Send again are off meanwhile. Nothing is sent
// again unasked.
//
// What an answer leads to, by backend/app/routers/workbench_actions.py:
//
// - 200 `sent`: shown as sent, and the chat read again (with `background`);
//   once a read begun after that answer has worked, the page lets go of it, the
//   message being in the conversation by then. `failed`: Not sent, with Send
//   again. `unknown`: can't tell, with Copy to reply box.
// - No answer within 30 seconds, none at all, a 5xx, one not understood, and
//   409 reply_pending: no_answer, with Send again, under the same key.
//   409 reply_unknown is as `unknown`.
// - 409 window_closed: the window is taken as closed until the chat gives a
//   later moment for it. The first time the key was sent, nothing was kept: the
//   words go back in the box and the reply goes. Sent before, it stays, as Not
//   sent, and its words do not go back, lest they go out twice.
// - 409 key_taken: Not sent, and Send again takes a new key.
// - 422 text_too_long, text_empty: the words go back in the box, the first
//   with too_long.
// - 404: the chat is no longer to be seen, as on reading it. 401 and 403
//   password_change_required are the page's (`lost`). Anything else, not_holder
//   and csrf_failed among them: Not sent, and the chat read again.
//
// Words going back in the box go before what was written meanwhile, on a line
// of their own. A summary any answer gives is told as the changes' are, to the
// list and the chat's header.

/** The most a reply takes once trimmed, in code points, as the backend counts them. */
export const REPLY_MAX = 4096

// What the backend's strip() takes off: trim()'s, and these five besides.
const EDGES = /^[\s\u001c-\u001f\u0085]+|[\s\u001c-\u001f\u0085]+$/g

/** The words as they are sent: without the white space around them. */
export function trimmed(text: string): string {
  return text.replace(EDGES, '')
}

function tooLong(text: string): boolean {
  return [...text].length > REPLY_MAX
}

export type PendingState = 'sending' | 'sent' | 'failed' | 'maybe' | 'no_answer'

/** A reply the page holds on to: on its way, sent and not yet in the chat, or not sent. */
export interface Pending {
  // The page's own number for it: the key may be replaced.
  id: number
  key: string
  // Trimmed.
  text: string
  // When it was first sent, by this machine's clock.
  at: string
  state: PendingState
  // Sent at least once under this key.
  tried: boolean
  // key_taken: sent again, it takes a new key.
  renew: boolean
  // Sent: the reads numbered up to this one had begun before the answer.
  readsBefore: number
}

/** One conversation's reply box and replies, as the page holds them. */
export interface Desk {
  draft: string
  pending: Pending[]
  // A reply on its way.
  busy: boolean
  // When the window closes, as the latest page last read gave it; undefined before.
  window: string | null | undefined
  // Refused as closed: closed until the chat gives a window later than `after`.
  shut: { after: string | null } | null
  // Refused as too long, until the words are changed.
  refusedLong: boolean
}

const EMPTY: Desk = { draft: '', pending: [], busy: false, window: undefined, shut: null, refusedLong: false }

/** What the desk needs of the page, read each time it is needed. */
export interface DeskHooks {
  csrfToken: string
  feed: ChangesFeed
  /** True when the page has taken the failure in hand, the session having ended or wanting a new password. */
  lost: (failure: unknown) => boolean
  /** The conversation answered 404, and no chat of it is open. */
  gone: (id: number) => void
}

/** The chat open, while it is. */
export interface DeskChat {
  /** Read the latest page again, with `background`. */
  refresh: () => void
  /** No longer to be seen. */
  gone: () => void
}

export interface ReplyDesk {
  subscribe: (listener: () => void) => () => void
  /** The conversation's, the same object until something changes in it. */
  of: (id: number) => Desk
  write: (id: number, text: string) => void
  /** Send what is in the box, when there is something to send and nothing on its way. */
  send: (id: number) => void
  resend: (id: number, pendingId: number) => void
  /** The reply's words into the box, before what is there. */
  reuse: (id: number, pendingId: number) => void
  /** A number for a read of the latest page about to begin. */
  ticket: () => number
  /** That read worked: the window it gave, and the replies sent that it shows. */
  seen: (id: number, ticket: number, window: string | null) => void
  attach: (id: number, chat: DeskChat) => () => void
}

function joined(given: string, draft: string): string {
  return draft === '' ? given : `${given}\n${draft}`
}

function later(window: string, after: string | null): boolean {
  return after === null || Date.parse(window) > Date.parse(after)
}

export function replyDesk(hooks: () => DeskHooks): ReplyDesk {
  const desks = new Map<number, Desk>()
  const listeners = new Set<() => void>()
  const chats = new Map<number, DeskChat>()
  let reads = 0
  let made = 0

  const of = (id: number) => desks.get(id) ?? EMPTY

  function change(id: number, edit: (desk: Desk) => Desk) {
    const before = of(id)
    const after = edit(before)
    if (after === before) return
    desks.set(id, after)
    for (const listener of [...listeners]) listener()
  }

  function edit(id: number, pendingId: number, fields: Partial<Pending>, more: Partial<Desk> = {}) {
    change(id, (desk) => ({
      ...desk,
      ...more,
      pending: desk.pending.map((each) => (each.id === pendingId ? { ...each, ...fields } : each)),
    }))
  }

  // Its words back in the box, and the reply gone.
  function putBack(id: number, pendingId: number, more: Partial<Desk> = {}) {
    change(id, (desk) => {
      const given = desk.pending.find((each) => each.id === pendingId)
      if (given === undefined) return { ...desk, ...more }
      return {
        ...desk,
        ...more,
        draft: joined(given.text, desk.draft),
        pending: desk.pending.filter((each) => each.id !== pendingId),
      }
    })
  }

  function tell(summary: WorkbenchSummary | null) {
    if (summary !== null) hooks().feed.tell({ summaries: [summary], tooMany: false, answered: true })
  }

  function submit(id: number, pendingId: number) {
    const given = of(id).pending.find((each) => each.id === pendingId)
    if (given === undefined) return
    const first = !given.tried
    edit(id, pendingId, { state: 'sending', tried: true }, { busy: true })
    sendReply(hooks().csrfToken, id, given.text, given.key).then(
      ({ status, summary }) => {
        if (status === 'sent') edit(id, pendingId, { state: 'sent', readsBefore: reads }, { busy: false })
        else edit(id, pendingId, { state: status === 'failed' ? 'failed' : 'maybe' }, { busy: false })
        tell(summary)
        if (status === 'sent') chats.get(id)?.refresh()
      },
      (failure: unknown) => {
        refused(id, pendingId, first, failure)
        if (failure instanceof Refusal) tell(failure.summary)
      },
    )
  }

  function refused(id: number, pendingId: number, first: boolean, failure: unknown) {
    const status = failure instanceof ApiError ? failure.status : NO_ANSWER
    const code = failure instanceof ApiError ? failure.message : ''
    const idle = { busy: false }
    const failed = (more: Partial<Pending> = {}) => edit(id, pendingId, { state: 'failed', ...more }, idle)
    if (status === NO_ANSWER || status >= 500 || code === UNREADABLE || (status === 409 && code === 'reply_pending')) {
      edit(id, pendingId, { state: 'no_answer' }, idle)
      return
    }
    if (status === 409 && code === 'reply_unknown') {
      edit(id, pendingId, { state: 'maybe' }, idle)
      return
    }
    if (status === 409 && code === 'window_closed') {
      const shut = { after: of(id).window ?? null }
      if (first) putBack(id, pendingId, { ...idle, shut })
      else edit(id, pendingId, { state: 'failed' }, { ...idle, shut })
      return
    }
    if (status === 409 && code === 'key_taken') {
      failed({ renew: true })
      return
    }
    if (status === 422 && (code === 'text_too_long' || code === 'text_empty')) {
      putBack(id, pendingId, { ...idle, refusedLong: code === 'text_too_long' })
      return
    }
    if (status === 404) {
      failed()
      const chat = chats.get(id)
      if (chat) chat.gone()
      else hooks().gone(id)
      return
    }
    if (status === 401 || (status === 403 && code === PASSWORD_CHANGE_REQUIRED)) {
      edit(id, pendingId, { state: 'no_answer' }, idle)
      if (hooks().lost(failure)) return
    }
    failed()
    chats.get(id)?.refresh()
  }

  return {
    subscribe(listener) {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
    of,
    write(id, text) {
      change(id, (desk) => ({ ...desk, draft: text, refusedLong: false }))
    },
    send(id) {
      const desk = of(id)
      const text = trimmed(desk.draft)
      if (desk.busy || text === '' || tooLong(text)) return
      made += 1
      const pending: Pending = {
        id: made,
        key: crypto.randomUUID(),
        text,
        at: new Date().toISOString(),
        state: 'sending',
        tried: false,
        renew: false,
        readsBefore: 0,
      }
      change(id, (now) => ({ ...now, draft: '', refusedLong: false, pending: [...now.pending, pending] }))
      submit(id, pending.id)
    },
    resend(id, pendingId) {
      const desk = of(id)
      const given = desk.pending.find((each) => each.id === pendingId)
      if (desk.busy || given === undefined || (given.state !== 'failed' && given.state !== 'no_answer')) return
      if (given.renew) edit(id, pendingId, { key: crypto.randomUUID(), renew: false, tried: false })
      submit(id, pendingId)
    },
    reuse(id, pendingId) {
      const given = of(id).pending.find((each) => each.id === pendingId)
      if (given === undefined) return
      change(id, (desk) => ({ ...desk, draft: joined(given.text, desk.draft), refusedLong: false }))
    },
    ticket() {
      reads += 1
      return reads
    },
    seen(id, ticket, window) {
      change(id, (desk) => {
        const open = desk.shut !== null && window !== null && later(window, desk.shut.after)
        const pending = desk.pending.filter((each) => each.state !== 'sent' || ticket <= each.readsBefore)
        if (window === desk.window && !open && pending.length === desk.pending.length) return desk
        return { ...desk, window, shut: open ? null : desk.shut, pending }
      })
    },
    attach(id, chat) {
      chats.set(id, chat)
      return () => {
        if (chats.get(id) === chat) chats.delete(id)
      }
    },
  }
}

/** Whether the one signed in may reply: any of the four. */
export function canReply(summary: WorkbenchSummary, username: string, supervisor: boolean): boolean {
  const { assignee } = summary
  return !summary.assigning || assignee === null || assignee.name === username || supervisor
}

/** Whether the window is open now: a moment given, not reached, and not refused as closed since. */
export function windowOpen(desk: Desk, now: number): boolean {
  return desk.shut === null && typeof desk.window === 'string' && now < Date.parse(desk.window)
}

/**
 * The reply box: above it what replying does, or why it is closed; under it
 * until when, and Send. With the window closed the box is there but off, its
 * words kept. Not the one signed in's to reply: only `others`.
 */
export function ReplyBox({
  id,
  desk,
  reply,
  summary,
  able,
  open,
  lang,
  words,
}: {
  id: number
  desk: ReplyDesk
  reply: Desk
  summary: WorkbenchSummary
  able: boolean
  open: boolean
  lang: WorkbenchLang
  words: WorkbenchInboxText
}) {
  if (!able) {
    return (
      <footer className="wb-composer">
        <p className="wb-compose-note">{words.others.replaceAll('{name}', summary.assignee?.name ?? '')}</p>
      </footer>
    )
  }
  const text = trimmed(reply.draft)
  const long = tooLong(text) || reply.refusedLong
  const ready = open && !reply.busy && text !== '' && !long
  let note: string | null = null
  if (!open) note = words.shut_sub
  else if (summary.state === 'ai') note = words.take_ai
  else if (summary.state === 'requested' && summary.assignee === null) note = words.take_wait
  let until = ''
  if (open && typeof reply.window === 'string') {
    const closes = new Date(reply.window)
    const today = sameDay(closes, new Date())
    until = (today ? words.until_today : words.until).replaceAll('{time}', clockTime(closes, lang))
  }

  function send() {
    if (ready) desk.send(id)
  }

  return (
    <footer className="wb-composer">
      {long && (
        <div className="wb-notice wb-notice-err" role="alert">
          {words.too_long}
        </div>
      )}
      {note && <p className="wb-compose-note">{note}</p>}
      <textarea
        className="wb-compose-box"
        aria-label={words.write}
        placeholder={open ? words.write : words.shut}
        value={reply.draft}
        disabled={!open}
        onChange={(event) => desk.write(id, event.target.value)}
        onKeyDown={(event) => {
          // Enter alone is a new line.
          if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey)) return
          event.preventDefault()
          send()
        }}
      />
      {open && (
        <div className="wb-compose-acts">
          <p className="wb-compose-until">{until}</p>
          {/* Not `disabled`, which would take the focus from whoever pressed it. */}
          <button type="button" className="wb-send" aria-disabled={!ready} onClick={send}>
            {words.send}
          </button>
        </div>
      )}
    </footer>
  )
}

/**
 * A reply the page holds on to, where it goes among the messages: on its way;
 * sent, as a message of the one signed in; not sent, in a dashed box, the
 * moment it was sent before what came of it, and what can be done.
 */
export function Unsent({
  pending,
  lang,
  words,
  busy,
  resend,
  reuse,
  onResend,
  onReuse,
}: {
  pending: Pending
  lang: WorkbenchLang
  words: WorkbenchInboxText
  busy: boolean
  resend: boolean
  reuse: boolean
  onResend: () => void
  onReuse: () => void
}) {
  const moment = new Date(pending.at)
  const { state } = pending
  if (state === 'sent') {
    return (
      <div className="wb-msg wb-msg-person">
        <div className="wb-bubble">{pending.text}</div>
        <div className="wb-by">
          {`${words.by_you} · `}
          <time dateTime={pending.at}>{clockTime(moment, lang)}</time>
        </div>
      </div>
    )
  }
  if (state === 'sending') {
    return (
      <div className="wb-msg wb-msg-person wb-unsent">
        <div className="wb-bubble">{pending.text}</div>
        <div className="wb-said">{words.sending}</div>
      </div>
    )
  }
  const said = state === 'failed' ? words.failed : state === 'maybe' ? words.maybe : words.no_answer
  // Held since another day, the page open past midnight: the day before the time.
  let time = clockTime(moment, lang)
  if (!isToday(moment)) time = lang === 'zh' ? `${dayOf(moment, lang)} ${time}` : `${dayOf(moment, lang)}, ${time}`
  return (
    <div className={state === 'failed' ? 'wb-msg wb-msg-person wb-unsent wb-unsent-failed' : 'wb-msg wb-msg-person wb-unsent'}>
      <div className="wb-bubble">{pending.text}</div>
      <div className={state === 'failed' ? 'wb-said wb-said-bad' : 'wb-said wb-said-unsure'}>
        <span>
          <time dateTime={pending.at}>{time}</time>
          {` · ${said}`}
        </span>
        {resend && (state === 'failed' || state === 'no_answer') && (
          <button type="button" className="wb-link" aria-disabled={busy} onClick={onResend}>
            {words.resend}
          </button>
        )}
        {reuse && state === 'maybe' && (
          <button type="button" className="wb-link" onClick={onReuse}>
            {words.reuse}
          </button>
        )}
      </div>
    </div>
  )
}
