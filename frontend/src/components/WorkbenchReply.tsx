import { useRef, type ReactNode } from 'react'
import { ApiError } from '../api'
import type { WorkbenchLang } from '../i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../i18n/workbenchAssign'
import { WORKBENCH_CRM_TEXT } from '../i18n/workbenchCrm'
import type { WorkbenchInboxText } from '../i18n/workbenchInbox'
import {
  ALREADY_ASSIGNED,
  CSRF_FAILED,
  GROUP_NOT_FOUND,
  NOT_FOUND,
  NOT_HOLDER,
  NO_ANSWER,
  NO_ROUND,
  PASSWORD_CHANGE_REQUIRED,
  Refusal,
  TARGET_DISABLED,
  TARGET_EXPIRED,
  TARGET_IS_ASSIGNEE,
  TARGET_NOT_FOUND,
  TEMPLATE_NOT_AVAILABLE,
  TEMPLATE_PARAMS_INVALID,
  UNREADABLE,
  assign,
  claim,
  clockTime,
  dayOf,
  handBack,
  isToday,
  sameDay,
  sendReply,
  sendTemplate,
  transfer,
  transferToGroup,
  type ChangesFeed,
  type WorkbenchSummary,
  type WorkbenchUnsent,
} from '../workbenchApi'
import type { SessionCheck } from './WorkbenchHome'

/** A 404 not_found: the conversation no longer the one signed in's to see (CHAT-TASK-128). */
export function isNotFound(failure: unknown): boolean {
  return failure instanceof ApiError && failure.status === 404 && failure.message === NOT_FOUND
}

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
//   password_change_required are the page's (`lost`). Anything else: Not sent,
//   and the chat read again.
//
// Words going back in the box go before what was written meanwhile, on a line
// of their own. A summary any answer gives is told as the changes' are, to the
// list and the chat's header.
//
// Since CHAT-TASK-110 (D-28, D-31, sections 5.11 and 8):
//
// - The replies not sent the chat gives -- the one signed in's of the last 24
//   hours -- join the page's own, by key, one of each: `pending` as Sending,
//   `failed` as Not sent, `unknown` as can't tell, the backend's moment theirs.
//   The chat's word goes, save for one on its way again, which stays Sending.
//   One only the page holds stays as it was.
// - Following the result: after no answer, 409 reply_pending (Sending) and 409
//   reply_unknown, the chat is read again at once, with `background`, and after
//   every answer to the changes, until the chat gives the key, for a minute at
//   most: on a chat already the person's, the backend writes none of this on
//   the conversation's row, and the changes do not tell it. While the chat
//   gives one `pending`, it is read after every answer to the changes too, its
//   turning `unknown` not being told either. Once the backend has said it has
//   the key -- reply_pending, or the chat giving it -- a read begun after that
//   which works and does not give it lets go of it: within 24 hours it went,
//   past them it is no longer given. One the backend never said it had is held
//   on to until Send again gets `sent`. One still Sending when the minute is up
//   is no_answer, with Send again.
// - Taken first: 409 not_holder, or another 409 whose summary says the person
//   may not reply, with a summary naming who has it: the box is read-only, the
//   words in it (with what was written meanwhile, after them), `taken` above
//   and Copy text; the reply goes, and the words with the chat when it closes.
//   Sent before under its key, it stays, Not sent, and its words do not go
//   back. No one named: Not sent, and the chat read again.
// - 403 csrf_failed: the page checks the session (`recheck`, WorkbenchHome's).
//   The same person: Not sent, with Send again, under the new token. Not
//   checked: Not sent, and Send again checks first. Someone else: the page
//   starts over, and nothing here is left.
//
// Since CHAT-TASK-111 the desk hands a conversation back to the AI too, one
// request at a time for each conversation (`handing`), so that a double click,
// or the chat closed and opened again meanwhile, sends it once. A 200, and 409
// no_round (with the AI already), are given back, with the answer's summary;
// a summary any answer gives is told as a reply's is. 404, 401 and 403
// password_change_required are as a reply's. 403 csrf_failed checks the
// session as a reply's does: the same person, or not checked, is not given
// back. Anything else, no answer included, is not given back. Nothing is sent
// again unasked, and the words in the box are left as they are.
//
// Since CHAT-TASK-112 (D-29, D-31) a reply may be a template, chosen and filled
// in (WorkbenchTemplate.tsx), the window open or not. It is held as a reply is,
// its words the template filled in, and keeps the template and the blanks with
// its key, so that Send again sends the same three again, whatever the chat
// later gives for it; the replies the chat gives, the page opened again, have
// no template, and go by D-31's rule (WorkbenchChat.tsx). Its answers are a
// reply's, but for these: 409 template_not_available and
// template_params_invalid, and a 422, would come again as it is, and it is Not
// sent, Send again choosing the template anew (`pick`), under the same key;
// nothing goes back in the box, the template being no words written there, and
// taken first it stays Not sent, never sent or not. A reply not sent in words
// may go again as a template too, under its own key (D-31): it is then the
// template, in its place.
//
// Since CHAT-TASK-115 (assign-take, assign-take-phone, assign-take-lost) the
// desk takes a conversation too, without replying, one request at a time for
// each conversation (`claiming`), as handing back is; meanwhile nothing is sent
// in it, and while a reply is on its way it is not taken. The words in the box
// are left as they are. A 200 is taken, with the answer's summary; 409
// already_assigned is taken too when its summary names the one signed in, and
// lost to whoever else it names. Anything else, a 409 naming no one, a 5xx, no
// answer within 15 seconds or one not understood included, is not taken, and
// the chat is read again, with `background`. 404, 401 and 403
// password_change_required are as a reply's; 403 csrf_failed checks the session
// as going online or away does (WorkbenchPresence.tsx): the same person is not
// taken, and nothing pressed again for them; not checked is not taken too, and
// the next press checks first.
//
// Since CHAT-TASK-116 the desk transfers a conversation to a colleague too, and
// a supervisor assigns one (`move`), one request at a time for each
// conversation (`moving`), as taking it is: an agent's goes to `transfer`, a
// supervisor's always to `assign`, the body the colleague's account_id alone,
// and no answer within 15 seconds is none. A 200 is moved, with the answer's
// summary; so is 409 target_is_assignee whose summary names the one signed in.
// 409 target_is_assignee naming someone else is lost to them (move_lost); 409
// target_disabled, target_expired and 404 target_not_found are the colleague
// gone (target_gone); 409 not_holder is no longer the one signed in's, its
// summary not told here but by the chat, which judges from it as from the
// changes; with none, the chat is read again. 404, 401 and 403
// password_change_required are as a reply's; 403 csrf_failed checks the session
// as taking it does. Anything else, 403 supervisor_only, a 5xx, no answer or one
// not understood included, is not moved, and the chat is read again, with
// `background`. Nothing is sent again unasked, and the words in the box stay.
//
// Since CHAT-TASK-117 the desk sends one to a group too (`move` with a group),
// to `transfer` whoever is signed in, `assign` taking no group, the body the
// group's group_id alone; answered as to a colleague, but for 404
// group_not_found, the group gone (group_gone), the chat not read again. 409
// already_in_group is as anything else: not moved, and the chat read again.
//
// Since CHAT-TASK-128 (crm-taken, crm-taken-phone-zh) a 404 is "no longer to
// be seen" only with not_found (`isNotFound`), whatever asked: reading, a reply,
// a template, handing back, taking, moving; target_not_found and
// group_not_found are as they were. Found so (`lose`), the replies the page
// holds, keys and all, are let go of, and the chat opened again shows only those
// it gives; the words in the box stay while the chat shows it gone, and go once
// another is opened or the list is gone back to (`leave`). Whatever was on its
// way is not called back. A reply on its way is answered as it would have been
// only for 401 and 403 password_change_required; 403 csrf_failed checks the
// session first, someone else starting over and a check not done making the
// next of them check first; a 200 `sent` is nothing; anything else puts its
// words back in the box, before what is there, on a line of their own, read-only,
// a template's excepted. Words never taken -- every answer to the key 404
// not_found or 403 csrf_failed (`virgin`) -- are as never sent; the others may
// have gone, and are taken out of the box when the chat is opened again
// (`reopen`), lest they go twice. An answer that comes once the chat was left,
// or opened again, does nothing, but for words never taken coming after it was
// opened again, which go in the box. Handing back, taking or moving answered
// once the chat was found gone does nothing either, but for 401 and 403
// password_change_required.

/** The most a reply takes once trimmed, in code points, as the backend counts them; a template filled in too. */
export const REPLY_MAX = 4096

// What the backend's strip() takes off: trim()'s, and these five besides.
const EDGES = /^[\s\u001c-\u001f\u0085]+|[\s\u001c-\u001f\u0085]+$/g
const RUNS = /[\s\u001c-\u001f\u0085]+/g

/** The words as they are sent: without the white space around them. */
export function trimmed(text: string): string {
  return text.replace(EDGES, '')
}

/** A template's blank as it is sent: trimmed, and each run of white space inside one space. */
export function squeezed(text: string): string {
  return trimmed(text).replace(RUNS, ' ')
}

/** Longer than a reply takes, in code points. */
export function tooLong(text: string): boolean {
  return [...text].length > REPLY_MAX
}

/** How long the result of a reply not answered is followed (CHAT-TASK-110). */
export const FOLLOW_MS = 60_000

export type PendingState = 'sending' | 'sent' | 'failed' | 'maybe' | 'no_answer'

/** A reply the page holds on to: on its way, sent and not yet in the chat, or not sent. */
export interface Pending {
  // The page's own number for it: the key may be replaced.
  id: number
  key: string
  // Trimmed.
  text: string
  // When it was first sent: by this machine's clock, or the backend's once the chat gives it.
  at: string
  state: PendingState
  // Sent at least once under this key.
  tried: boolean
  // key_taken: sent again, it takes a new key.
  renew: boolean
  // The reads numbered up to this one had begun before its latest answer.
  readsBefore: number
  // On its way now, or the session being checked for it.
  flying: boolean
  // The backend has said it has the key: reads numbered after this one tell
  // what came of it. Null when it never has.
  known: number | null
  // What the chat last gave for it; null before it gave anything.
  listed: WorkbenchUnsent['status'] | null
  // Read for after each answer to the changes, until the chat gives it.
  chasing: boolean
  // The minute it is followed for, by number; 0 for none.
  following: number
  // That minute is up: a `pending` given is no_answer.
  overdue: boolean
  // Refused as csrf_failed, the session not checked since: checked before it goes again.
  recheck: boolean
  // The template it is, and its blanks as sent; null for one in words, or one only the chat gave.
  template: TemplateChoice | null
  // Its template refused as chosen: Send again chooses one anew.
  pick: boolean
  // Never taken by the backend under its key: every answer so far 404 not_found or 403 csrf_failed.
  virgin: boolean
}

/** A template and its blanks, in order, as they are sent. */
export interface TemplateChoice {
  id: number
  params: string[]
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
  // Being handed back to the AI.
  handing: boolean
  // Being taken (CHAT-TASK-115).
  claiming: boolean
  // A claim refused as csrf_failed, the session not checked since: checked before the next.
  claimCheck: boolean
  // Being transferred or assigned (CHAT-TASK-116), and, refused as csrf_failed, checked before the next.
  moving: boolean
  moveCheck: boolean
  // A reply let go of refused as csrf_failed, the session not checked since: the next reply checks first.
  sendCheck: boolean
  // Found no longer to be seen (CHAT-TASK-128): so shown, the chat open; left since; null when not, or opened again.
  lost: 'shown' | 'left' | null
  // Words put back that may have gone: the box as it is without them, once opened again; null when there are none.
  kept: string | null
}

const EMPTY: Desk = {
  draft: '',
  pending: [],
  busy: false,
  window: undefined,
  shut: null,
  refusedLong: false,
  handing: false,
  claiming: false,
  claimCheck: false,
  moving: false,
  moveCheck: false,
  sendCheck: false,
  lost: null,
  kept: null,
}

/** A reply on its way when its chat was found gone, let go of by the desk, until its answer comes. */
interface Adrift {
  id: number
  text: string
  template: boolean
  virgin: boolean
  // The conversation's era when it was let go of: opened again since, it is another.
  era: number
}

/**
 * What came of taking a chat: taken, with the answer's summary, null when it
 * gave none; or not, lost to `by` when someone else has it, else null.
 */
export type Claimed = { taken: true; summary: WorkbenchSummary | null } | { taken: false; by: string | null }

/** What came of handing back: given back, with the answer's summary, null when it gave none; or not. */
export type HandedBack = { given: true; summary: WorkbenchSummary | null } | { given: false }

/**
 * What came of transferring or assigning: moved, with the answer's summary,
 * null when it gave none; or not, and why: the colleague gone, someone else
 * having it (`name`), no longer the one signed in's (with the refusal's
 * summary, not told yet), the group gone, or anything else.
 */
export type Moved =
  | { moved: true; summary: WorkbenchSummary | null }
  | { moved: false; why: 'target_gone' | 'group_gone' | 'not_moved' }
  | { moved: false; why: 'move_lost'; name: string }
  | { moved: false; why: 'not_holder'; summary: WorkbenchSummary | null }

/** Whom it is moved to: a colleague's account, or a group's queue. */
export type MoveTarget = { account: number } | { group: number }

/** What the desk needs of the page, read each time it is needed. */
export interface DeskHooks {
  csrfToken: string
  feed: ChangesFeed
  /** True when the page has taken the failure in hand, the session having ended or wanting a new password. */
  lost: (failure: unknown) => boolean
  /** The conversation answered 404, and no chat of it is open. */
  gone: (id: number) => void
  username: string
  supervisor: boolean
  /** The session read again and the person checked by the conversation given: WorkbenchHome's. */
  recheck: (conversation: number) => Promise<SessionCheck>
}

/** The chat open, while it is. */
export interface DeskChat {
  /** Read the latest page again, with `background`, and once more 10 seconds later. */
  refresh: () => void
  /** Read the latest page again, with `background`, once. */
  check: () => void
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
  /**
   * Send a template filled in as `text`: a new reply, or, given `pendingId`,
   * that one not sent, under its key. False when nothing went, one being on its
   * way or that one no longer to be sent again.
   */
  sendTemplate: (id: number, template: TemplateChoice, text: string, pendingId: number | null) => boolean
  /** The reply's words into the box, before what is there. */
  reuse: (id: number, pendingId: number) => void
  /** A number for a read of the latest page about to begin. */
  ticket: () => number
  /** That read worked: the window it gave, its replies not sent, and so the replies sent that it shows. */
  seen: (id: number, ticket: number, window: string | null, unsent: WorkbenchUnsent[] | null) => void
  /** Whether the chat is to be read after every answer to the changes, a reply's result being followed. */
  wants: (id: number) => boolean
  /**
   * Hand the conversation back, unless it is being handed back already (then
   * null). Resolves to what came of it once `handing` is off again; to null
   * when the page or the chat has taken the failure in hand.
   */
  handBack: (id: number) => Promise<HandedBack | null> | null
  /**
   * Take the conversation, unless it is being taken already or a reply is on
   * its way (then null). Resolves to what came of it once `claiming` is off
   * again; to null when the page or the chat has taken the failure in hand.
   */
  claim: (id: number) => Promise<Claimed | null> | null
  /**
   * Transfer the conversation to the colleague given, or assign it to them as a
   * supervisor, or transfer it to the group given, unless that is on its way
   * already (then null). Resolves to what came of it once `moving` is off
   * again; to null when the page or the chat has taken the failure in hand.
   */
  move: (id: number, target: MoveTarget) => Promise<Moved | null> | null
  attach: (id: number, chat: DeskChat) => () => void
  /** No longer to be seen: the replies held let go of, the words in the box kept while its chat is open. */
  lose: (id: number) => void
  /** Another chat opened, or the list gone back to: the words of one shown gone go. */
  leave: (id: number) => void
  /** Opened: one found gone is as any other again, the words that may have gone out of the box. */
  reopen: (id: number) => void
}

function joined(given: string, draft: string): string {
  return draft === '' ? given : `${given}\n${draft}`
}

function later(window: string, after: string | null): boolean {
  return after === null || Date.parse(window) > Date.parse(after)
}

// What the chat's word for a reply is shown as.
function stateOf(status: WorkbenchUnsent['status'], overdue: boolean): PendingState {
  if (status === 'failed') return 'failed'
  if (status === 'unknown') return 'maybe'
  return overdue ? 'no_answer' : 'sending'
}

function sameFields(pending: Pending, fields: Partial<Pending>): boolean {
  return Object.entries(fields).every(([name, value]) => pending[name as keyof Pending] === value)
}

function sameList(one: Pending[], other: Pending[]): boolean {
  return one.length === other.length && one.every((each, index) => each === other[index])
}

/** Who has it, when the summary says the person may not reply to it; null when it does not, or names no one. */
export function takenBy(summary: WorkbenchSummary, username: string, supervisor: boolean): string | null {
  if (canReply(summary, username, supervisor)) return null
  return summary.assignee?.name || null
}

export function replyDesk(hooks: () => DeskHooks): ReplyDesk {
  const desks = new Map<number, Desk>()
  const listeners = new Set<() => void>()
  const chats = new Map<number, DeskChat>()
  // The replies let go of, by the page's number; and each conversation's era, one more when found gone and when opened again.
  const drifting = new Map<number, Adrift>()
  const eras = new Map<number, number>()
  let reads = 0
  let made = 0
  let minutes = 0

  const of = (id: number) => desks.get(id) ?? EMPTY

  const eraOf = (id: number) => eras.get(id) ?? 0

  const find = (id: number, pendingId: number) => of(id).pending.find((each) => each.id === pendingId)

  function held(fields: Pick<Pending, 'key' | 'text' | 'at' | 'state'> & Partial<Pending>): Pending {
    made += 1
    return {
      id: made,
      tried: false,
      renew: false,
      readsBefore: 0,
      flying: false,
      known: null,
      listed: null,
      chasing: false,
      following: 0,
      overdue: false,
      recheck: false,
      template: null,
      pick: false,
      virgin: true,
      ...fields,
    }
  }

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

  // Its answer came: no longer on its way, and the reads begun so far told nothing of it.
  function answered(id: number, pendingId: number, fields: Partial<Pending>, more: Partial<Desk> = {}) {
    edit(id, pendingId, { flying: false, readsBefore: reads, ...fields }, { busy: false, ...more })
  }

  function submit(id: number, pendingId: number) {
    const given = find(id, pendingId)
    if (given === undefined) return
    const first = !given.tried
    const fresh = { chasing: false, following: 0, overdue: false }
    edit(id, pendingId, { state: 'sending', tried: true, flying: true, ...fresh }, { busy: true })
    const { csrfToken } = hooks()
    const { template } = given
    const sending =
      template === null
        ? sendReply(csrfToken, id, given.text, given.key)
        : sendTemplate(csrfToken, id, template.id, template.params, given.key)
    sending.then(
      ({ status, summary }) => {
        if (find(id, pendingId) === undefined) {
          drift(pendingId, status === 'sent')
          return
        }
        const state = status === 'sent' ? 'sent' : status === 'failed' ? 'failed' : 'maybe'
        answered(id, pendingId, { state, virgin: false })
        tell(summary)
        if (status === 'sent') chats.get(id)?.refresh()
      },
      (failure: unknown) => {
        if (find(id, pendingId) === undefined) {
          drift(pendingId, false, failure)
          return
        }
        refused(id, pendingId, first, failure, template !== null)
        if (failure instanceof Refusal && of(id).lost === null) tell(failure.summary)
      },
    )
  }

  // Found no longer to be seen, as the comment at the top says: what is on its
  // way let go of, and the rest of what is held with it, but what is still on
  // its way and the checks owed; the words in the box only while its chat is open.
  function lose(id: number) {
    const before = of(id)
    if (before.lost !== null) return
    eras.set(id, eraOf(id) + 1)
    for (const each of before.pending) {
      if (!each.flying) continue
      const { text, virgin } = each
      drifting.set(each.id, { id, text, virgin, template: each.template !== null, era: eraOf(id) })
    }
    const shown = chats.has(id)
    change(id, (desk) => ({
      ...EMPTY,
      draft: shown ? desk.draft : '',
      busy: desk.busy,
      handing: desk.handing,
      claiming: desk.claiming,
      moving: desk.moving,
      claimCheck: desk.claimCheck,
      moveCheck: desk.moveCheck,
      sendCheck: desk.sendCheck,
      lost: shown ? 'shown' : 'left',
    }))
  }

  // Found gone by an answer here: the chat open shows it, else the page takes the row out.
  function goneNow(id: number) {
    lose(id)
    const chat = chats.get(id)
    if (chat) chat.gone()
    else hooks().gone(id)
  }

  // Answered once its conversation was found gone, or gone since: only the session's, as the comment at the top says.
  function away(failure: unknown): null {
    const status = failure instanceof ApiError ? failure.status : NO_ANSWER
    const code = failure instanceof ApiError ? failure.message : ''
    if (status === 401 || (status === 403 && code === PASSWORD_CHANGE_REQUIRED)) hooks().lost(failure)
    return null
  }

  // Words back in the box of a chat found gone or opened again: before what is
  // there; kept apart from it when they may have gone.
  function putIn(id: number, text: string, unseen: boolean) {
    change(id, (desk) => {
      let { kept } = desk
      if (!unseen) kept = kept ?? desk.draft
      else if (kept !== null) kept = joined(text, kept)
      return { ...desk, draft: joined(text, desk.draft), kept, refusedLong: false }
    })
  }

  // The answer to a reply let go of, as the comment at the top says: `sent` for
  // a 200 sent, else the refusal, if any; `checked` once a csrf_failed has had the session checked.
  function drift(pendingId: number, sent: boolean, failure: unknown = null, checked: SessionCheck | null = null) {
    const lone = drifting.get(pendingId)
    if (lone === undefined) return
    const { id } = lone
    const status = failure instanceof ApiError ? failure.status : NO_ANSWER
    const code = failure instanceof ApiError ? failure.message : ''
    const csrf = status === 403 && code === CSRF_FAILED
    const still = () => eraOf(id) === lone.era && of(id).lost === 'shown'
    if (!sent && csrf && checked === null && still()) {
      hooks()
        .recheck(id)
        .then((result) => drift(pendingId, false, failure, result))
      return
    }
    drifting.delete(pendingId)
    change(id, (desk) => (desk.busy ? { ...desk, busy: false } : desk))
    if (sent || checked === 'moved') return
    if ((status === 401 || (status === 403 && code === PASSWORD_CHANGE_REQUIRED)) && hooks().lost(failure)) return
    if (checked === 'unsure') change(id, (desk) => ({ ...desk, sendCheck: true, claimCheck: true, moveCheck: true }))
    if (lone.template) return
    const unseen = lone.virgin && (isNotFound(failure) || csrf)
    if (still()) putIn(id, lone.text, unseen)
    else if (eraOf(id) !== lone.era && unseen && of(id).lost !== 'left') putIn(id, lone.text, true)
  }

  // Its result followed for a minute: the chat read at once, then after every answer to the changes.
  function follow(id: number, pendingId: number) {
    minutes += 1
    const minute = minutes
    edit(id, pendingId, { chasing: true, following: minute, overdue: false })
    window.setTimeout(() => {
      const given = find(id, pendingId)
      if (given === undefined || given.following !== minute) return
      const still = given.state === 'sending' && !given.flying
      edit(id, pendingId, { chasing: false, overdue: true, ...(still ? { state: 'no_answer' as const } : {}) })
    }, FOLLOW_MS)
    chats.get(id)?.check()
  }

  // The session checked, after a csrf_failed: sent again under the new token
  // when `then` says so, the same person found; else Not sent, with Send again.
  function confirm(id: number, pendingId: number, then: boolean) {
    edit(id, pendingId, { state: 'sending', flying: true }, { busy: true })
    hooks()
      .recheck(id)
      .then((result) => {
        // The page has started over, or moved on.
        if (result === 'moved') return
        // Let go of meanwhile, its chat found gone.
        if (find(id, pendingId) === undefined) {
          drift(pendingId, false, new ApiError(403, CSRF_FAILED), result)
          return
        }
        if (result === 'same' && then) {
          edit(id, pendingId, { recheck: false })
          submit(id, pendingId)
          return
        }
        answered(id, pendingId, { state: 'failed', recheck: result === 'unsure' })
      })
  }

  function refused(id: number, pendingId: number, first: boolean, failure: unknown, template: boolean) {
    const status = failure instanceof ApiError ? failure.status : NO_ANSWER
    const code = failure instanceof ApiError ? failure.message : ''
    const summary = failure instanceof Refusal ? failure.summary : null
    const failed = (fields: Partial<Pending> = {}, more: Partial<Desk> = {}) =>
      answered(id, pendingId, { state: 'failed', ...fields }, more)
    if (!isNotFound(failure) && !(status === 403 && code === CSRF_FAILED)) edit(id, pendingId, { virgin: false })
    if (status === NO_ANSWER || status >= 500 || code === UNREADABLE) {
      answered(id, pendingId, { state: 'no_answer' })
      follow(id, pendingId)
      return
    }
    if (status === 409 && code === 'reply_pending') {
      answered(id, pendingId, { state: 'sending', known: reads })
      follow(id, pendingId)
      return
    }
    if (status === 409 && code === 'reply_unknown') {
      answered(id, pendingId, { state: 'maybe' })
      follow(id, pendingId)
      return
    }
    const unfit = code === TEMPLATE_NOT_AVAILABLE || code === TEMPLATE_PARAMS_INVALID
    if (template && (status === 422 || (status === 409 && unfit))) {
      failed({ pick: true })
      return
    }
    if (!template && status === 409 && code === 'window_closed') {
      const shut = { after: of(id).window ?? null }
      if (first) putBack(id, pendingId, { busy: false, shut })
      else failed({}, { shut })
      return
    }
    if (status === 409 && code === 'key_taken') {
      failed({ renew: true })
      return
    }
    if (!template && status === 422 && (code === 'text_too_long' || code === 'text_empty')) {
      putBack(id, pendingId, { busy: false, refusedLong: code === 'text_too_long' })
      return
    }
    if (status === 409 && summary !== null) {
      const { username, supervisor } = hooks()
      const who = code === 'not_holder' ? (summary.assignee?.name ?? null) : takenBy(summary, username, supervisor)
      if (who) {
        // Never sent under its key: nothing was kept, and its words go back; a template has none in the box.
        if (first && !template) putBack(id, pendingId, { busy: false })
        else failed()
        return
      }
    }
    if (status === 403 && code === CSRF_FAILED) {
      confirm(id, pendingId, false)
      return
    }
    if (isNotFound(failure)) {
      lose(id)
      drift(pendingId, false, failure)
      goneNow(id)
      return
    }
    if (status === 401 || (status === 403 && code === PASSWORD_CHANGE_REQUIRED)) {
      answered(id, pendingId, { state: 'no_answer' })
      if (hooks().lost(failure)) return
    }
    failed()
    chats.get(id)?.refresh()
  }

  // A reply not sent, sent again under its key as `fields` make it: a new key
  // once its own was taken, and the session checked first when it is to be.
  function again(id: number, given: Pending, fields: Partial<Pending>) {
    const renewed: Partial<Pending> = given.renew
      ? { key: crypto.randomUUID(), renew: false, tried: false, known: null, listed: null, virgin: true }
      : {}
    const changed = { ...fields, ...renewed }
    if (Object.keys(changed).length > 0) edit(id, given.id, changed)
    if (given.recheck) confirm(id, given.id, true)
    else submit(id, given.id)
  }

  // Handing back, as the comment at the top says; never rejects.
  async function handOver(id: number): Promise<HandedBack | null> {
    const era = eraOf(id)
    try {
      const summary = await handBack(hooks().csrfToken, id)
      if (eraOf(id) !== era) return null
      tell(summary)
      return { given: true, summary }
    } catch (failure) {
      if (eraOf(id) !== era) return away(failure)
      const status = failure instanceof ApiError ? failure.status : NO_ANSWER
      const code = failure instanceof ApiError ? failure.message : ''
      const summary = failure instanceof Refusal ? failure.summary : null
      tell(summary)
      if (status === 409 && code === NO_ROUND) return { given: true, summary }
      if (status === 403 && code === CSRF_FAILED) {
        return (await hooks().recheck(id)) === 'moved' || eraOf(id) !== era ? null : { given: false }
      }
      if (isNotFound(failure)) {
        goneNow(id)
        return null
      }
      if ((status === 401 || (status === 403 && code === PASSWORD_CHANGE_REQUIRED)) && hooks().lost(failure)) return null
      return { given: false }
    }
  }

  // Taking the chat, as the comment at the top says; never rejects.
  async function takeOver(id: number): Promise<Claimed | null> {
    const era = eraOf(id)
    if (of(id).claimCheck) {
      const checked = await hooks().recheck(id)
      if (checked === 'moved' || eraOf(id) !== era) return null
      if (checked === 'unsure') return { taken: false, by: null }
      change(id, (desk) => ({ ...desk, claimCheck: false }))
    }
    try {
      const summary = await claim(hooks().csrfToken, id)
      if (eraOf(id) !== era) return null
      tell(summary)
      return { taken: true, summary }
    } catch (failure) {
      if (eraOf(id) !== era) return away(failure)
      const status = failure instanceof ApiError ? failure.status : NO_ANSWER
      const code = failure instanceof ApiError ? failure.message : ''
      const summary = failure instanceof Refusal ? failure.summary : null
      tell(summary)
      const holder = summary?.assignee?.name
      if (status === 409 && code === ALREADY_ASSIGNED && holder) {
        if (holder === hooks().username) return { taken: true, summary }
        return { taken: false, by: holder }
      }
      if (status === 403 && code === CSRF_FAILED) {
        const checked = await hooks().recheck(id)
        if (checked === 'moved') return null
        if (checked === 'unsure') change(id, (desk) => ({ ...desk, claimCheck: true }))
        return eraOf(id) !== era ? null : { taken: false, by: null }
      }
      if (isNotFound(failure)) {
        goneNow(id)
        return null
      }
      if ((status === 401 || (status === 403 && code === PASSWORD_CHANGE_REQUIRED)) && hooks().lost(failure)) return null
      chats.get(id)?.check()
      return { taken: false, by: null }
    }
  }

  // Transferring or assigning, as the comment at the top says; never rejects.
  async function moveTo(id: number, target: MoveTarget): Promise<Moved | null> {
    const era = eraOf(id)
    if (of(id).moveCheck) {
      const checked = await hooks().recheck(id)
      if (checked === 'moved' || eraOf(id) !== era) return null
      if (checked === 'unsure') return { moved: false, why: 'not_moved' }
      change(id, (desk) => ({ ...desk, moveCheck: false }))
    }
    const { csrfToken, supervisor } = hooks()
    try {
      const summary =
        'group' in target
          ? await transferToGroup(csrfToken, id, target.group)
          : await (supervisor ? assign : transfer)(csrfToken, id, target.account)
      if (eraOf(id) !== era) return null
      tell(summary)
      return { moved: true, summary }
    } catch (failure) {
      if (eraOf(id) !== era) return away(failure)
      const status = failure instanceof ApiError ? failure.status : NO_ANSWER
      const code = failure instanceof ApiError ? failure.message : ''
      const summary = failure instanceof Refusal ? failure.summary : null
      if (status === 409 && code === NOT_HOLDER) {
        if (summary === null) chats.get(id)?.check()
        return { moved: false, why: 'not_holder', summary }
      }
      tell(summary)
      const holder = summary?.assignee?.name
      if (status === 409 && code === TARGET_IS_ASSIGNEE && holder) {
        if (holder === hooks().username) return { moved: true, summary }
        return { moved: false, why: 'move_lost', name: holder }
      }
      const disabled = status === 409 && (code === TARGET_DISABLED || code === TARGET_EXPIRED)
      if (disabled || (status === 404 && code === TARGET_NOT_FOUND)) return { moved: false, why: 'target_gone' }
      if (status === 404 && code === GROUP_NOT_FOUND) return { moved: false, why: 'group_gone' }
      if (status === 403 && code === CSRF_FAILED) {
        const checked = await hooks().recheck(id)
        if (checked === 'moved') return null
        if (checked === 'unsure') change(id, (desk) => ({ ...desk, moveCheck: true }))
        return eraOf(id) !== era ? null : { moved: false, why: 'not_moved' }
      }
      if (isNotFound(failure)) {
        goneNow(id)
        return null
      }
      if ((status === 401 || (status === 403 && code === PASSWORD_CHANGE_REQUIRED)) && hooks().lost(failure)) return null
      chats.get(id)?.check()
      return { moved: false, why: 'not_moved' }
    }
  }

  // The chat's replies not sent, by a read numbered `ticket`, joined to the page's own.
  function joinUnsent(pending: Pending[], unsent: WorkbenchUnsent[], ticket: number): Pending[] {
    const given = new Map(unsent.map((reply) => [reply.idempotency_key, reply]))
    const kept: Pending[] = []
    for (const each of pending) {
      const reply = given.get(each.key)
      given.delete(each.key)
      // Told nothing new by a read begun before its latest answer, on its way again, or sent.
      const stale = each.flying || each.state === 'sent' || ticket <= each.readsBefore
      if (reply === undefined) {
        const settled = each.known !== null && ticket > each.known
        if (!stale && settled) continue
        kept.push(each)
        continue
      }
      const known = each.known ?? ticket
      const fields: Partial<Pending> = stale
        ? { known, virgin: false }
        : {
            known,
            virgin: false,
            state: stateOf(reply.status, each.overdue),
            text: reply.body ?? each.text,
            at: reply.created_at,
            listed: reply.status,
            chasing: false,
            tried: true,
          }
      kept.push(sameFields(each, fields) ? each : { ...each, ...fields })
    }
    for (const reply of given.values()) {
      kept.push(
        held({
          key: reply.idempotency_key,
          text: reply.body ?? '',
          at: reply.created_at,
          state: stateOf(reply.status, false),
          tried: true,
          known: ticket,
          listed: reply.status,
          virgin: false,
        }),
      )
    }
    return kept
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
      if (desk.busy || desk.claiming || desk.lost !== null || text === '' || tooLong(text)) return
      const at = new Date().toISOString()
      const pending = held({ key: crypto.randomUUID(), text, at, state: 'sending', recheck: desk.sendCheck })
      change(id, (now) => ({ ...now, draft: '', refusedLong: false, sendCheck: false, pending: [...now.pending, pending] }))
      if (pending.recheck) confirm(id, pending.id, true)
      else submit(id, pending.id)
    },
    resend(id, pendingId) {
      const desk = of(id)
      const given = desk.pending.find((each) => each.id === pendingId)
      if (desk.busy || desk.claiming || given === undefined) return
      if (given.state !== 'failed' && given.state !== 'no_answer') return
      // Its template to be chosen anew, which the chat does.
      if (given.pick) return
      again(id, given, {})
    },
    sendTemplate(id, template, text, pendingId) {
      const desk = of(id)
      if (desk.busy || desk.claiming || desk.lost !== null) return false
      if (pendingId === null) {
        const at = new Date().toISOString()
        const pending = held({ key: crypto.randomUUID(), text, at, state: 'sending', template, recheck: desk.sendCheck })
        change(id, (now) => ({ ...now, sendCheck: false, pending: [...now.pending, pending] }))
        if (pending.recheck) confirm(id, pending.id, true)
        else submit(id, pending.id)
        return true
      }
      const given = desk.pending.find((each) => each.id === pendingId)
      if (given === undefined || (given.state !== 'failed' && given.state !== 'no_answer')) return false
      again(id, given, { text, template, pick: false })
      return true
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
    seen(id, ticket, window, unsent) {
      change(id, (desk) => {
        const open = desk.shut !== null && window !== null && later(window, desk.shut.after)
        const joinedUp = unsent === null ? desk.pending : joinUnsent(desk.pending, unsent, ticket)
        const pending = joinedUp.filter((each) => each.state !== 'sent' || ticket <= each.readsBefore)
        if (window === desk.window && !open && sameList(pending, desk.pending)) return desk
        return { ...desk, window, shut: open ? null : desk.shut, pending }
      })
    },
    wants(id) {
      return of(id).pending.some((each) => each.chasing || each.listed === 'pending')
    },
    handBack(id) {
      if (of(id).handing) return null
      change(id, (desk) => ({ ...desk, handing: true }))
      return handOver(id).then((result) => {
        change(id, (desk) => ({ ...desk, handing: false }))
        return result
      })
    },
    claim(id) {
      const desk = of(id)
      if (desk.claiming || desk.busy) return null
      change(id, (now) => ({ ...now, claiming: true }))
      return takeOver(id).then((result) => {
        change(id, (now) => ({ ...now, claiming: false }))
        return result
      })
    },
    move(id, target) {
      if (of(id).moving) return null
      change(id, (desk) => ({ ...desk, moving: true }))
      return moveTo(id, target).then((result) => {
        change(id, (desk) => ({ ...desk, moving: false }))
        return result
      })
    },
    attach(id, chat) {
      chats.set(id, chat)
      return () => {
        if (chats.get(id) === chat) chats.delete(id)
      }
    },
    lose,
    leave(id) {
      if (of(id).lost !== 'shown') return
      change(id, (desk) => ({ ...desk, lost: 'left', draft: '', kept: null }))
    },
    reopen(id) {
      if (of(id).lost === null) return
      eras.set(id, eraOf(id) + 1)
      change(id, (desk) => ({ ...desk, lost: null, draft: desk.kept ?? desk.draft, kept: null }))
    },
  }
}

/** Whether the one signed in may reply: any of the four. */
export function canReply(summary: WorkbenchSummary, username: string, supervisor: boolean): boolean {
  const { assignee } = summary
  return !summary.assigning || assignee === null || assignee.name === username || supervisor
}

/** Whether the one signed in may hand it back: not with the AI, and nobody assigning, or theirs, or a supervisor. */
export function canHandBack(summary: WorkbenchSummary, username: string, supervisor: boolean): boolean {
  if (summary.state === 'ai') return false
  return !summary.assigning || summary.assignee?.name === username || supervisor
}

/** What came of handing back, said above the reply box. */
export type HandBackSaid = 'given' | 'not_given'

/**
 * What is said above the reply box of taking it, or of it no longer being the
 * one signed in's while they wrote (CHAT-TASK-115): claim_lost and not_taken
 * red, the rest yellow. Since CHAT-TASK-116 of transferring or assigning it
 * too: `moved` green, and `not_moved` red, for a refusal once the dialog has closed.
 * Since CHAT-TASK-117 of sending it to a group: `moved_q` green, and
 * `to_queue_phone` yellow, the group's name in each.
 */
export type AssignSaid =
  | { kind: 'claim_lost' | 'moved_off' | 'moved'; name: string }
  | { kind: 'moved_q' | 'to_queue_phone'; group: string }
  | { kind: 'not_taken' | 'timed_out' | 'timed_out_ai' | 'not_moved' }

const RED: AssignSaid['kind'][] = ['claim_lost', 'not_taken', 'not_moved']

function AssignNotice({ said, lang }: { said: AssignSaid; lang: WorkbenchLang }) {
  const words = WORKBENCH_ASSIGN_TEXT[lang]
  let text = words[said.kind]
  if ('name' in said) text = text.replaceAll('{name}', said.name)
  if ('group' in said) text = text.replaceAll('{group}', said.group)
  if (said.kind === 'moved' || said.kind === 'moved_q') {
    return (
      <div className="wb-notice wb-notice-ok" role="status">
        {text}
      </div>
    )
  }
  return (
    <div className={RED.includes(said.kind) ? 'wb-notice wb-notice-err' : 'wb-notice wb-notice-warn'} role="alert">
      {text}
    </div>
  )
}

/** Whether the window is open now: a moment given, not reached, and not refused as closed since. */
export function windowOpen(desk: Desk, now: number): boolean {
  return desk.shut === null && typeof desk.window === 'string' && now < Date.parse(desk.window)
}

/**
 * The reply box: above it what replying does, or why it is closed; under it
 * until when, and Send. With the window closed the box is there but off, its
 * words kept. Not the one signed in's to reply: only `others`, or, with words
 * in the box and someone named, the box read-only under `taken` (chat-taken).
 * Above all of it what came of handing back, when it is to be said
 * (chat-handed-back, chat-handback-failed); given back, it stands for take_ai.
 * With the box, Use a template (CHAT-TASK-112): beside Send while the window is
 * open, and in its place, the main button, once closed (chat-closed).
 *
 * Since CHAT-TASK-115 (assign-take, assign-take-phone): nobody's and assigning,
 * Take this chat beside what is said above the box, `take_queue` for one
 * queued; with the window closed that line stays, and `shut_sub` goes under
 * it. Off while it is being taken or a reply is on its way, as Send is while
 * it is being taken. Above all of it what `assigned` says (AssignSaid); read-only
 * under `claim_lost` or `moved_off` in place of `taken`, and since CHAT-TASK-116
 * under `moved` too (transfer-done).
 */
export function ReplyBox({
  id,
  desk,
  reply,
  summary,
  able,
  open,
  said = null,
  assigned = null,
  lang,
  words,
  onTemplate,
  onTake,
}: {
  id: number
  desk: ReplyDesk
  reply: Desk
  summary: WorkbenchSummary
  able: boolean
  open: boolean
  said?: HandBackSaid | null
  assigned?: AssignSaid | null
  lang: WorkbenchLang
  words: WorkbenchInboxText
  /** Choose a template to send. */
  onTemplate?: () => void
  /** Take the chat. */
  onTake?: () => void
}) {
  const handed = said && (
    <div className={said === 'given' ? 'wb-notice wb-notice-ok' : 'wb-notice wb-notice-err'} role="alert">
      {said === 'given' ? words.given : words.not_given}
    </div>
  )
  const told = assigned && <AssignNotice said={assigned} lang={lang} />
  if (!able) {
    const name = summary.assignee?.name
    if (name && trimmed(reply.draft) !== '') {
      // Lost while taking it, no longer one's own, or given to someone else from here: that, in place of `taken`.
      const kind = assigned?.kind
      const instead = kind === 'claim_lost' || kind === 'moved_off' || kind === 'moved' ? told : null
      return <Taken name={name} text={reply.draft} words={words} above={handed} instead={instead} />
    }
    return (
      <footer className="wb-composer">
        {handed}
        {told}
        <p className="wb-compose-note">{words.others.replaceAll('{name}', summary.assignee?.name ?? '')}</p>
      </footer>
    )
  }
  const text = trimmed(reply.draft)
  const long = tooLong(text) || reply.refusedLong
  const ready = open && !reply.busy && !reply.claiming && text !== '' && !long
  const offer = summary.assigning && summary.assignee === null && onTake !== undefined
  let note: string | null = null
  if (said === 'given') note = null
  else if (offer && summary.queued_at !== null) note = WORKBENCH_ASSIGN_TEXT[lang].take_queue
  else if (summary.state === 'ai') note = words.take_ai
  else if (summary.state === 'requested' && summary.assignee === null) note = words.take_wait
  // Closed, what closed means; and what replying does only beside Take this chat.
  if (!open && !offer) note = null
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
      {handed}
      {told}
      {long && (
        <div className="wb-notice wb-notice-err" role="alert">
          {words.too_long}
        </div>
      )}
      {offer ? (
        <div className="wb-offer">
          {note && <p className="wb-compose-note">{note}</p>}
          {/* Not `disabled`, which would take the focus from whoever pressed it. */}
          <button type="button" className="wb-secondary" aria-disabled={reply.claiming || reply.busy} onClick={onTake}>
            {WORKBENCH_ASSIGN_TEXT[lang].take}
          </button>
        </div>
      ) : (
        note && <p className="wb-compose-note">{note}</p>
      )}
      {!open && <p className="wb-compose-note">{words.shut_sub}</p>}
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
          {onTemplate && (
            <button type="button" className="wb-secondary" aria-haspopup="dialog" onClick={onTemplate}>
              {words.use_tpl}
            </button>
          )}
          {/* Not `disabled`, which would take the focus from whoever pressed it. */}
          <button type="button" className="wb-send" aria-disabled={!ready} onClick={send}>
            {words.send}
          </button>
        </div>
      )}
      {!open && onTemplate && (
        <div className="wb-compose-acts">
          <button type="button" className="wb-send" aria-haspopup="dialog" onClick={onTemplate}>
            {words.use_tpl}
          </button>
        </div>
      )}
    </footer>
  )
}

/** Someone else got there first (chat-taken): what was written, under `taken` or what is said in its place. */
function Taken({
  name,
  text,
  words,
  above,
  instead,
}: {
  name: string
  text: string
  words: WorkbenchInboxText
  above: ReactNode
  /** Said in place of `taken`. */
  instead: ReactNode
}) {
  return (
    <Copyable text={text} words={words}>
      {above}
      {instead ?? (
        <div className="wb-notice wb-notice-err" role="alert">
          {words.taken.replaceAll('{name}', name)}
        </div>
      )}
    </Copyable>
  )
}

/** The chat no longer to be seen, words in the box (crm-taken, CHAT-TASK-128): what was written, under `kept_text`. */
export function KeptBox({ text, lang, words }: { text: string; lang: WorkbenchLang; words: WorkbenchInboxText }) {
  return (
    <Copyable text={text} words={words}>
      <p className="wb-compose-note">{WORKBENCH_CRM_TEXT[lang].kept_text}</p>
    </Copyable>
  )
}

/**
 * What was written, read-only, under what is said of it, and a button that
 * copies all of it. The clipboard wants a secure page; elsewhere the words are
 * selected and copied as the browser always could.
 */
function Copyable({ text, words, children }: { text: string; words: WorkbenchInboxText; children: ReactNode }) {
  const box = useRef<HTMLTextAreaElement>(null)

  function copy() {
    const byHand = () => {
      const area = box.current
      if (area === null) return
      area.select()
      document.execCommand('copy')
    }
    if (!window.isSecureContext || navigator.clipboard === undefined) byHand()
    else navigator.clipboard.writeText(text).catch(byHand)
  }

  return (
    <footer className="wb-composer">
      {children}
      <textarea
        ref={box}
        className="wb-compose-box"
        aria-label={words.write}
        placeholder={words.write}
        value={text}
        readOnly
      />
      <div className="wb-compose-acts">
        <button type="button" className="wb-secondary" onClick={copy}>
          {words.copy}
        </button>
      </div>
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
