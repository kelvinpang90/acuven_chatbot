import { Fragment, useEffect, useId, useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react'
import { ApiError } from '../api'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../i18n/workbenchAssign'
import { WORKBENCH_CRM_TEXT, withName } from '../i18n/workbenchCrm'
import { WORKBENCH_INBOX_TEXT, type WorkbenchInboxText } from '../i18n/workbenchInbox'
import {
  ANSWER_WAIT_MS,
  clockTime,
  dayOf,
  isToday,
  momentIn,
  phoneNumber,
  readConversation,
  sameDay,
  type ChangesFeed,
  type WorkbenchDetail,
  type WorkbenchEvent,
  type WorkbenchMessage,
  type WorkbenchNamed,
  type WorkbenchSummary,
} from '../workbenchApi'
import {
  KeptBox,
  ReplyBox,
  Unsent,
  canHandBack,
  canReply,
  isNotFound,
  takenBy,
  trimmed,
  windowOpen,
  type AssignSaid,
  type HandBackSaid,
  type Moved,
  type Pending,
  type ReplyDesk,
} from './WorkbenchReply'
import { AssignRecord, joinRecords, recordLines } from './WorkbenchEvents'
import WorkbenchMedia, { mediaOf, spokenOf } from './WorkbenchMedia'
import { stopPlaying } from './WorkbenchPlayer'
import WorkbenchTemplate from './WorkbenchTemplate'
import WorkbenchTransfer, { Dots, MoreActions, canMove, type Chosen } from './WorkbenchTransfer'

// One conversation, opened from the list (CHAT-TASK-107), after the boards
// inbox-desktop, inbox-loading, chat-phone, chat-ai, chat-waiting, chat-other,
// chat-phone-app, chat-failed and chat-gone, and the rules in
// docs/design/workbench/README.md: the header says whose number and who has it
// now, and the messages follow, oldest first. Replying is CHAT-TASK-109's, at
// the end of this comment, and handing back CHAT-TASK-111's after it; the
// assignment records CHAT-TASK-118's, at the very end.
//
// The page mounts one of these for each conversation opened, so an answer for
// the one before never lands here; nor does one that comes once this has gone.
// The person's own reads -- opening, trying again, paging back -- carry no
// `background` (D-32).
//
// It opens scrolled to the bottom. Earlier messages are read on asking, put
// before the ones shown, and the place being read stays where it is on the
// screen. A 404, on opening or paging back, is "no longer yours to see", and
// the page takes the row out of the list. A refusal because the session ended
// or wants a new password is the page's (`onLost`); anything else on opening is
// "couldn't open", with a retry, and on paging back leaves the button to try again.
//
// Since CHAT-TASK-108 it follows the changes the list hears (`feed`). Its
// summary is kept apart, and one given that changed no earlier replaces it,
// the header with it, whatever the list's filter. A change to it -- any field,
// one changed earlier not counted -- or an answer with `too_many`, which may
// hide one, reads the latest page again with `background` at once, and once
// more 10 seconds after the last of them, as a customer's message is written
// after the conversation's row. So a read that itself brings a change starts
// those 10 seconds anew, and a chat opened just after it changed, by the
// server's clock, is read once more 10 seconds later: the answers that follow
// give it as it is already kept. One read at a time, and one more after it when
// something changed meanwhile; one that fails leaves the chat as it is until
// the next answer, and a 404 is "no longer yours to see". The latest page is
// merged by id into the messages shown, earlier pages kept; when it has older
// ones and none of its messages is shown, it does not join on, and is shown
// alone, an earlier page on its way dropped. Messages that come follow to the
// bottom one who was there, within 80 pixels, and leave one reading further up
// where they were; the latest page shown alone is always at the bottom. Each
// new one is said politely to a screen reader, as it shows, but not a latest
// page shown alone, nor an earlier one.
//
// Since CHAT-TASK-109 the reply box is under the messages, and the replies the
// page holds on to among them, where their moment puts them (WorkbenchReply.tsx,
// whose `desk` keeps them while the chat comes and goes). Who may reply goes by
// the summary kept, and changes with it. The window is the one the latest page
// last read gave, a page further back counting for nothing: closed when there
// is none or its moment has come, which the chat sees by itself, then and
// after every answer to the changes, so that "today" and "tomorrow" follow
// midnight. Every read of the latest page is numbered, for the desk to know
// which began after a reply was answered.
//
// Since CHAT-TASK-110 each read of the latest page gives the desk the replies
// not sent with it, and the chat is read again after an answer to the changes
// that changed nothing too, while the desk follows a reply's result. Words
// shown read-only because someone else got there first go when the chat does.
//
// Since CHAT-TASK-111 (chat-handing-back, chat-handed-back,
// chat-handback-failed) the header has Hand back to AI when the summary kept
// is not with the AI and nobody is assigning, or it is the one signed in's, or
// they are a supervisor. Pressed, it hands back at once, without asking again;
// meanwhile it is off and says Handing back, whatever the changes say of who
// has it, and once answered goes by the summary kept. Given back, `given` is
// above the reply box; when the answer gave no summary the chat takes it as
// with the AI and nobody's, told as an answer's to the list too, until the
// changes give a later one. Not given back, `not_given`, and the button is
// there to press again. Either goes once a reply is sent, with the chat, or when
// the changes then say someone else has it, or nobody; the words in the box stay.
//
// Since CHAT-TASK-112 (template-desktop, template-phone, template-none) the
// reply box has Use a template, which opens the dialog to choose one
// (WorkbenchTemplate.tsx), there while the box is; closed, the focus goes back
// to what opened it, when it is still there. A reply not sent has Send again
// whenever the one signed in may reply, and what it does goes by what the page
// holds of it: one whose template was refused as chosen chooses one anew; one
// the page holds as a template sends the same template again; one in words, or
// one only the chat gave, the page opened again since, goes by D-31: its words
// while the window is open, and closed, a template chosen for it, under its key,
// once it is failed; with no answer, its words again, the key asking whether it
// went. Either way a template sent for it takes its place.
//
// Since CHAT-TASK-114 (assign-desktop, assign-chat-phone, assign-queue,
// assign-take) the header says by when a chat assigned to the one signed in is
// to be replied to, in the warning's colour, and since when one nobody has is
// in its group's queue.
//
// Since CHAT-TASK-115 (assign-take, assign-take-phone, assign-take-lost,
// assign-timed-out, assign-moved-off, and assign-chat-phone's reply box) a chat
// nobody has, assigning, can be taken without replying (WorkbenchReply.tsx's
// desk sends it). Taken, the chat goes by the answer's summary; when it gave
// none, it is taken as the one signed in's, told as an answer's to the list
// too, until the changes give a later one. The words in the box stay, and
// nothing is said of it. Lost to someone else, `claim_lost`; not taken,
// `not_taken`. The summary kept changing from the one signed in's, by the
// changes or a read of the chat but not by an answer to something done here:
//
// - To nobody's: once a read of the latest page begun after that has worked (a
//   failed one leaving it to the next), its records tell whether it was taken
//   back for want of a reply -- `reclaimed`, `reply_timeout`, from the one
//   signed in, no earlier than the `assigned_at` of the summary kept before.
//   Taken back so, and words in the box: `timed_out` when it is queued,
//   `timed_out_ai` when it is with the AI. Nothing else is said: the moments are
//   the server's, never this machine's clock.
// - To someone else's, and words in the box: `moved_off`, in place of `taken`
//   when the box is read-only; above it, the box as it is, for a supervisor.
//
// Whatever is said goes with the next reply sent or press of Take, with the
// chat, and once who has it changes again.
//
// Since CHAT-TASK-116 (transfer-*, assign-supervisor, assign-actions-phone) the
// header has Transfer beside Hand back to AI when the chat, assigning, is an
// agent's own, and Assign when the one signed in is a supervisor, whoever has
// it; neither when it is not assigning. Narrower than 1000 pixels, with either,
// the two go into More actions, one button in the header that opens them from
// the bottom edge (MoreActions); without, Hand back is as it was. Either opens
// the dialog to choose a colleague (WorkbenchTransfer.tsx), which stays while
// it is open whoever the summary kept says has it, the backend judging when it
// is sent; closed, the focus goes back to what opened it, More actions on a
// phone. Moved, the dialog closes, and someone else having it now, `moved` is
// said, green; the answer giving no summary, it is taken as the colleague
// chosen's, told as an answer's to the list too, until the changes give a later
// one. Not the one signed in's to reply to any more, the box is as when someone
// else took it, `moved` in place of `taken`, and nothing else is said of it. 409
// not_holder closes the dialog too, and its summary is told to the list and
// heard here as the changes' are, so that what the lines above say of a chat
// lost while writing is said; with no summary, `not_moved`. A 404 is "no longer
// yours to see", the dialog going with the chat.
//
// Since CHAT-TASK-117 (transfer-queue, transfer-done-queue) the dialog sends it
// to a group too, of those the list's latest answer gave (`groups`). Moved, the
// dialog closes, and the answer's summary says what is said, the group's name
// the one chosen: someone has it, free just then, `moved`, or nothing when it is
// the one signed in; nobody, and queued, `moved_q`, green; nobody and not
// queued, someone having replied from the phone, `to_queue_phone`, yellow. With
// no summary given, `moved_q`, and it is taken as nobody's in that queue, told
// as an answer's to the list too, until the changes give a later one. In the
// queue it is still the one signed in's to reply to, the words in the box with it.
//
// Since CHAT-TASK-118 the assignment records are among the messages, written as
// WorkbenchEvents.tsx says. Only the latest page gives them, at most 100,
// oldest first: each read of it merges them by id into those shown, the later
// given of one id kept, so none shown goes for being past the 100, and one the
// backend deleted stays until the chat is opened again; a page further back
// leaves them as they are. They go by their moment with the messages: at the
// same moment the messages first, then the records by id, then the replies not
// sent, and the days are headed with records counted. While there are earlier
// messages not shown, a record earlier than the first message shown is not
// shown either, until those come. A record is a note beside the messages: one
// that comes is not said to a screen reader, nor counted as a message, and
// follows to the bottom one who was there as messages do.
//
// Since CHAT-TASK-127 (crm-chat-phone, crm-chat-phone-zh, crm-chat-long-phone),
// narrow, for an account come from the CRM, the header says last who is signed
// in (`as_me`), as the line above it, cut short and whole in its title: reading,
// failed and gone too, the title `inbox` until the number is known.
//
// Since CHAT-TASK-128 (crm-taken, crm-taken-phone-zh) "no longer yours to see"
// is a 404 not_found alone (WorkbenchReply.tsx's isNotFound), whichever read or
// action it answered; another 404 is as any other failure. Gone, the desk lets
// go of what it holds of the chat, the dialogs and More actions close, even
// while sending, and nothing more is read of it. With words in the box, the
// box stays under gone_h, read-only, `kept_text` above it and Copy text
// (KeptBox), the words someone else's having made it read-only too; the focus
// in the box stays there, and a box that comes after does not take it. Shown
// gone, it is not the chat open: the session is checked by the list's first row.
//
// Since CHAT-TASK-129 a round of the changes whose `gone` has it is as a 404,
// and the first read still on its way is dropped; its channel, once read, is
// left on the feed for the list's `held`.
//
// Since CHAT-TASK-150 a message with an original (`media`) is drawn by
// WorkbenchMedia.tsx in place of its words, and said to a screen reader as it
// says, without the marker; one without is as it was. A read of the latest page
// that gives a message shown with its original changed, one come in from
// WhatsApp say, follows to the bottom one who was there, as a new message does;
// a photo open stays open. An earlier page is not read again, and what it shows
// stays until the chat is opened again.
//
// Since CHAT-TASK-151 a voice message or a video plays in place
// (WorkbenchPlayer.tsx), one at a time. What plays stops when the chat goes --
// another opened, back to the list, found no longer to be seen -- and when the
// page covers it (`covered`), with the settings or settings-not-lead. A read
// of the latest page leaves the one playing as it is: each message stays drawn
// by its id.

type Shown =
  | { kind: 'loading' }
  | { kind: 'failed' }
  | { kind: 'gone' }
  | {
      kind: 'ready'
      summary: WorkbenchSummary
      messages: WorkbenchMessage[]
      // The records every read of the latest page gave, by id.
      events: WorkbenchEvent[]
      hasOlder: boolean
      older: 'idle' | 'busy' | 'failed'
    }

type Side = 'in' | 'ai' | 'person'

const WEEKDAYS: Record<WorkbenchLang, string[]> = {
  en: ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'],
  zh: ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六'],
}

// A colleague's from the workbench, the director's or a phone's, and the CRM's.
const BY_PEOPLE = ['workbench', 'human', 'crm_agent']

// The latest page read once more after the last change heard, and how near the bottom counts as there.
const AGAIN_AFTER_MS = 10_000
const NEAR_BOTTOM_PX = 80

// The longest a browser timer waits.
const LONGEST_TIMER_MS = 2 ** 31 - 1

type Item =
  | { message: WorkbenchMessage; at: string }
  | { record: WorkbenchEvent; text: string; at: string }
  | { pending: Pending; at: string }

/** Each of `more`, in its order, put after the last item not later than it. */
function placed(items: Item[], more: Item[]) {
  for (const each of more) {
    let index = items.length
    while (index > 0 && Date.parse(items[index - 1].at) > Date.parse(each.at)) index -= 1
    items.splice(index, 0, each)
  }
}

/**
 * The messages, then each record written, by its moment and then its id, and
 * each reply held where its moment puts it: after the last message or record not later than it.
 */
function withPending(
  messages: WorkbenchMessage[],
  records: { record: WorkbenchEvent; text: string }[],
  pending: Pending[],
): Item[] {
  const items: Item[] = messages.map((message) => ({ message, at: message.created_at }))
  const notes = records
    .map(({ record, text }) => ({ record, text, at: record.created_at }))
    .sort((one, other) => Date.parse(one.at) - Date.parse(other.at) || one.record.id - other.record.id)
  placed(items, notes)
  placed(
    items,
    [...pending].sort((one, other) => Date.parse(one.at) - Date.parse(other.at)).map((each) => ({ pending: each, at: each.at })),
  )
  return items
}

/** The records written, but none earlier than the first message shown while there are earlier ones to come. */
function recordsShown(
  shown: { messages: WorkbenchMessage[]; events: WorkbenchEvent[]; hasOlder: boolean },
  username: string,
  lang: WorkbenchLang,
): { record: WorkbenchEvent; text: string }[] {
  const lines = recordLines(shown.events, username, lang)
  const first = shown.messages[0]
  const from = shown.hasOlder && first !== undefined ? Date.parse(first.created_at) : null
  return shown.events.flatMap((record) => {
    const text = lines.get(record.id)
    if (text === undefined || (from !== null && Date.parse(record.created_at) < from)) return []
    return [{ record, text }]
  })
}

/** Where a day's messages start: `Today`, `Wednesday, Dec 16`, `12月16日 星期三`. */
function dayHeading(moment: Date, lang: WorkbenchLang, words: WorkbenchInboxText): string {
  if (isToday(moment)) return words.today
  const weekday = WEEKDAYS[lang][moment.getDay()]
  return lang === 'zh' ? `${dayOf(moment, lang)} ${weekday}` : `${weekday}, ${dayOf(moment, lang)}`
}

// Who has it, by the README's tables: the first that fits, as the list's tag.
// Since CHAT-TASK-114 the two rows of the assignment's: mine with a time to
// reply by, in the warning's colour (`due`), and nobody's in a queue.
function handling(
  summary: WorkbenchSummary,
  username: string,
  lang: WorkbenchLang,
  words: WorkbenchInboxText,
): { text: string; due: boolean } {
  const said = (text: string) => ({ text, due: false })
  if (summary.state === 'ai') return said(words.s_ai)
  const { assignee } = summary
  const assign = WORKBENCH_ASSIGN_TEXT[lang]
  if (assignee !== null) {
    if (assignee.name === username && summary.reply_due_at !== null) {
      return { text: assign.s_due.replaceAll('{time}', momentIn(new Date(summary.reply_due_at), lang)), due: true }
    }
    if (assignee.name === username) return said(words.s_you)
    if (assignee.name) return said(words.s_who.replaceAll('{name}', assignee.name))
    return said(words.t_team)
  }
  const group = summary.group?.name
  if (summary.queued_at !== null && group) {
    const time = momentIn(new Date(summary.queued_at), lang)
    return said(assign.s_queue.replaceAll('{group}', group).replaceAll('{time}', time))
  }
  if (summary.state === 'requested' || summary.queued_at !== null) {
    return said(
      summary.since === null ? words.waiting : words.s_wait.replaceAll('{time}', momentIn(new Date(summary.since), lang)),
    )
  }
  if (summary.phone_touched || summary.via === 'phone_app') return said(words.t_phone)
  return said(words.t_team)
}

// The customer on the left; ours on the right, the AI's dark and a person's
// light, with who sent it: the colleague's username, "you" for the one signed
// in, "sent from phone" for a person with no colleague, nobody for the CRM's.
function authorOf(message: WorkbenchMessage, username: string, words: WorkbenchInboxText): { side: Side; who: string | null } {
  if (message.role === 'user') return { side: 'in', who: null }
  const { agent } = message
  if (agent !== null) return { side: 'person', who: agent.name === username ? words.by_you : agent.name }
  if (message.source === 'human') return { side: 'person', who: words.by_phone }
  if (BY_PEOPLE.includes(message.source)) return { side: 'person', who: null }
  return { side: 'ai', who: words.by_ai }
}

/** Each message once, smallest id first; of one given twice, the later. */
function inOrder(messages: WorkbenchMessage[]): WorkbenchMessage[] {
  return [...new Map(messages.map((message) => [message.id, message])).values()].sort((one, other) => one.id - other.id)
}

function isEarlier(one: WorkbenchSummary, other: WorkbenchSummary): boolean {
  return Date.parse(one.updated_at) < Date.parse(other.updated_at)
}

function sameSummary(one: WorkbenchSummary, other: WorkbenchSummary): boolean {
  return JSON.stringify(one) === JSON.stringify(other)
}

/** The colleague who has it, by id; null for nobody. */
function ownerOf(summary: WorkbenchSummary): number | null {
  return summary.assignee?.id ?? null
}

/** The colleague who has it, by name, as the one signed in is known; null for nobody. */
function holderOf(summary: WorkbenchSummary): string | null {
  const { assignee } = summary
  return assignee === null ? null : (assignee.name ?? `#${assignee.id}`)
}

// Taken with no summary given: the one signed in's, changed a millisecond after
// the one kept, as withTheAi is; their id is not known here, and is told apart by name.
function withMe(held: WorkbenchSummary, username: string): WorkbenchSummary {
  return withHolder(held, { id: 0, name: username })
}

// Moved with no summary given: the colleague chosen's, as withMe.
function withHolder(held: WorkbenchSummary, holder: WorkbenchNamed): WorkbenchSummary {
  const updated = new Date(Date.parse(held.updated_at) + 1).toISOString()
  return {
    ...held,
    state: held.state === 'ai' ? 'human' : held.state,
    assignee: holder,
    queued_at: null,
    waiting_for_group: false,
    updated_at: updated,
  }
}

// Sent to a group with no summary given: nobody's, in that group's queue, as
// withHolder; asked for by the customer once it was with the AI.
function inQueue(held: WorkbenchSummary, group: WorkbenchNamed): WorkbenchSummary {
  const updated = new Date(Date.parse(held.updated_at) + 1).toISOString()
  return {
    ...held,
    state: held.state === 'ai' ? 'requested' : held.state,
    assignee: null,
    assigned_at: null,
    reply_due_at: null,
    group,
    queued_at: updated,
    waiting_for_group: false,
    updated_at: updated,
  }
}

/** Whether the records say the one signed in was taken back for want of a reply, no earlier than `since`. */
function timedOut(detail: WorkbenchDetail, username: string, since: string): boolean {
  return (detail.events ?? []).some(
    (event) =>
      event.kind === 'reclaimed' &&
      event.reason === 'reply_timeout' &&
      event.from_account?.name === username &&
      Date.parse(event.created_at) >= Date.parse(since),
  )
}

// Handed back with no summary given: with the AI and nobody's, changed a
// millisecond after the one kept, so that this one, given again late, is earlier
// and dropped, and any the changes give after the handing back is not.
function withTheAi(held: WorkbenchSummary): WorkbenchSummary {
  const updated = new Date(Date.parse(held.updated_at) + 1).toISOString()
  return { ...held, state: 'ai', assignee: null, updated_at: updated }
}

/** Whether it changed so shortly before the last answer, or after it, that what it changed for may not be written yet. */
function justChanged(summary: WorkbenchSummary, readAt: string | null): boolean {
  return readAt !== null && Date.parse(readAt) - Date.parse(summary.updated_at) < AGAIN_AFTER_MS
}

/** Under a message: who sent it, if anyone is named, and when. */
function byLine(message: WorkbenchMessage, lang: WorkbenchLang, username: string, words: WorkbenchInboxText): string {
  const { who } = authorOf(message, username, words)
  const time = clockTime(new Date(message.created_at), lang)
  return who ? `${who} · ${time}` : time
}

export default function WorkbenchChat({
  id,
  lang,
  t,
  username,
  supervisor,
  feed,
  desk,
  groups = [],
  onBack,
  asMe,
  covered = false,
  onGone,
  onLost,
}: {
  id: number
  lang: WorkbenchLang
  t: WorkbenchText
  username: string
  /** The one signed in is a supervisor, who may reply to anyone's. */
  supervisor: boolean
  /** The changes the list hears, and the list read whole again. */
  feed: ChangesFeed
  /** The replies, and what is written, of every conversation. */
  desk: ReplyDesk
  /** The groups the list's latest answer gave, to send it to. */
  groups?: WorkbenchNamed[]
  /** Below 1000 pixels, where the chat covers the list: back to it. */
  onBack?: () => void
  /**
   * Narrow, an account come from the CRM: the username signed in, said last in
   * the header whatever the chat shows (CHAT-TASK-127), the title `inbox` while
   * the number is not known.
   */
  asMe?: string
  /** The page draws something over the chat, which stays mounted under it: nothing plays. */
  covered?: boolean
  /** The conversation answered 404: no longer the viewer's to see. */
  onGone: (id: number) => void
  /** True when the page has taken the failure in hand and is moving on; the chat then does nothing. */
  onLost: (failure: unknown) => boolean
}) {
  const words = WORKBENCH_INBOX_TEXT[lang]
  // One more for every retry, each read once.
  const [attempt, setAttempt] = useState(0)
  const [shown, setShown] = useState<Shown>({ kind: 'loading' })
  // The messages last come, for a screen reader to say.
  const [news, setNews] = useState<WorkbenchMessage[]>([])
  // Which read the chat is on: an answer to another one, or one that comes
  // after the chat has gone, is dropped.
  const asked = useRef(0)
  // Which earlier page is wanted: one on its way when the latest is shown alone is dropped.
  const askedOlder = useRef(0)
  // Read through refs, so that a new callback is not a new request, and what
  // follows the changes sees the chat as it is now.
  const lost = useRef(onLost)
  const gone = useRef(onGone)
  const present = useRef(shown)
  // The summary kept apart, while the chat is shown; null before and after.
  const kept = useRef<WorkbenchSummary | null>(null)
  // A change heard while the chat was opening, and what to do about it once open.
  const heard = useRef(false)
  const follow = useRef<() => void>(() => {})
  // The latest page to be read once more, 10 seconds from now.
  const later = useRef<() => void>(() => {})
  const thread = useRef<HTMLDivElement>(null)
  const back = useRef<HTMLButtonElement>(null)
  // How far from the bottom to scroll the messages once drawn: none on
  // opening, and after an earlier page as far as before it came.
  const fromBottom = useRef<number | null>(null)
  // The button for earlier messages, and whether it had the focus when the last of them came.
  const olderButton = useRef<HTMLButtonElement>(null)
  const toThread = useRef(false)
  const title = useId()
  const reply = useSyncExternalStore(desk.subscribe, () => desk.of(id))
  // One more when the window may have closed, or the day turned: after every answer to the changes, and at the moment.
  const [tick, setTick] = useState(0)
  // How many replies were held when last drawn: one more scrolls to the bottom.
  const counted = useRef(reply.pending.length)
  // The box shown read-only, someone else having got there first: its words go with the chat.
  const taken =
    shown.kind === 'ready' && takenBy(shown.summary, username, supervisor) !== null && trimmed(reply.draft) !== ''
  const showingTaken = useRef(taken)
  // What came of handing back, said above the box; and who had it then, which
  // the changes saying otherwise takes it away. Undefined when nothing is said.
  const [said, setSaid] = useState<HandBackSaid | null>(null)
  const saidOwner = useRef<number | null | undefined>(undefined)
  const mounted = useRef(true)
  // Choosing a template: for a new reply, or for the one not sent given; null when not.
  const [picking, setPicking] = useState<{ resend: number | null } | null>(null)
  const opener = useRef<HTMLElement | null>(null)
  // What is said of taking it, or of losing it while writing (CHAT-TASK-115).
  const [assigned, setAssigned] = useState<AssignSaid | null>(null)
  // Its reads of the latest page with `background`, numbered; and, lost to
  // nobody, the reads up to which tell nothing, and the `assigned_at` it had.
  const reading = useRef(0)
  const judging = useRef<{ after: number; since: string | null } | null>(null)
  const me = useRef(username)
  // Choosing a colleague to move it to, and More actions open (CHAT-TASK-116);
  // what the focus goes back to once both are closed; a summary told here to be
  // heard as the changes' are, not as an answer's.
  const [choosing, setChoosing] = useState(false)
  const [acting, setActing] = useState(false)
  const actsButton = useRef<HTMLButtonElement>(null)
  const backTo = useRef<HTMLElement | null>(null)
  const unasked = useRef(false)
  // The chat, and whether its reply box had the focus when it was found gone (CHAT-TASK-128).
  const section = useRef<HTMLElement>(null)
  const boxFocus = useRef(false)

  useEffect(() => {
    lost.current = onLost
    gone.current = onGone
    present.current = shown
    showingTaken.current = taken
    me.current = username
  })

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  // Covered, or gone: nothing plays.
  useEffect(() => {
    if (covered) stopPlaying()
  }, [covered])
  useEffect(() => () => stopPlaying(), [])

  // A reply sent, or sent again, takes away what was said of handing back, and of taking it.
  const sendingReply = reply.busy
  useEffect(() => {
    if (!sendingReply) return
    saidOwner.current = undefined
    setSaid(null)
    setAssigned(null)
  }, [sendingReply])

  useEffect(
    () => () => {
      if (showingTaken.current) desk.write(id, '')
    },
    [id, desk],
  )

  const closes = reply.window
  useEffect(() => {
    if (typeof closes !== 'string') return
    const left = Date.parse(closes) - Date.now()
    if (left <= 0) return
    const timer = window.setTimeout(() => setTick((count) => count + 1), Math.min(left, LONGEST_TIMER_MS))
    return () => window.clearTimeout(timer)
  }, [closes, tick])

  // The dialog closed: the focus back where it was, if that is still there.
  useEffect(() => {
    if (picking !== null) return
    const before = opener.current
    opener.current = null
    if (before?.isConnected) before.focus()
  }, [picking])

  // Moving it, or More actions, closed: the same.
  useEffect(() => {
    if (choosing || acting) return
    const before = backTo.current
    backTo.current = null
    if (before?.isConnected) before.focus()
  }, [choosing, acting])

  // Covering the list, the chat takes the focus from the row that opened it.
  useEffect(() => {
    back.current?.focus()
  }, [])

  useEffect(() => {
    asked.current += 1
    const mine = asked.current
    const ticket = desk.ticket()
    readConversation(id, null).then(
      (detail) => {
        if (mine !== asked.current) return
        desk.seen(id, ticket, detail.window_closes_at, detail.unsent)
        feed.channelOf.set(id, detail.summary.channel_id)
        fromBottom.current = 0
        kept.current = detail.summary
        setShown({
          kind: 'ready',
          summary: detail.summary,
          messages: inOrder(detail.messages),
          events: joinRecords([], detail.events),
          hasOlder: detail.has_older,
          older: 'idle',
        })
        if (heard.current) {
          heard.current = false
          follow.current()
        } else if (justChanged(detail.summary, feed.readAt)) {
          later.current()
        }
      },
      (failure: unknown) => {
        if (mine !== asked.current) return
        refused(failure, () => setShown({ kind: 'failed' }))
      },
    )
    return () => {
      asked.current += 1
    }
  }, [id, attempt, feed, desk])

  // Following the changes, while the chat is mounted: the timer cleared and
  // the read on its way dropped when it goes.
  useEffect(() => {
    const controller = new AbortController()
    let stopped = false
    let busy = false
    // Changed while a read was on its way; a read failed, to do again on the next answer.
    let again = false
    let failed = false
    let timer = 0

    function readAgain() {
      if (stopped || kept.current === null) return
      if (busy) {
        again = true
        return
      }
      busy = true
      again = false
      failed = false
      const ticket = desk.ticket()
      reading.current += 1
      const readNo = reading.current
      readConversation(id, null, { background: true, signal: controller.signal, wait: ANSWER_WAIT_MS }).then(
        (detail) => {
          busy = false
          if (stopped || kept.current === null) return
          desk.seen(id, ticket, detail.window_closes_at, detail.unsent)
          const before = kept.current
          joinLatest(detail, readNo)
          if (!sameSummary(kept.current, before)) readLater()
          if (again) readAgain()
        },
        (failure: unknown) => {
          busy = false
          if (stopped || kept.current === null) return
          again = false
          refused(failure, () => {
            failed = true
          })
        },
      )
    }

    function readLater() {
      window.clearTimeout(timer)
      timer = window.setTimeout(readAgain, AGAIN_AFTER_MS)
    }

    function changed() {
      readAgain()
      readLater()
    }

    follow.current = changed
    later.current = readLater
    const detach = desk.attach(id, {
      refresh() {
        if (kept.current === null) heard.current = true
        else changed()
      },
      // Before the chat is shown, its first read will tell.
      check: readAgain,
      gone() {
        refused(new ApiError(404, 'not_found'), () => {})
      },
    })
    const unlisten = feed.listen(({ summaries, tooMany, answered, gone: out }) => {
      setTick((count) => count + 1)
      // Said gone by the changes (CHAT-TASK-129), before anything else they say: as a 404, a first read on its way dropped.
      if (out?.includes(id) && desk.of(id).lost === null) {
        asked.current += 1
        refused(new ApiError(404, 'not_found'), () => {})
        return
      }
      const given = summaries.find((summary) => summary.id === id)
      const held = kept.current
      if (held === null) {
        if (given !== undefined || tooMany) heard.current = true
        return
      }
      let moved = tooMany
      if (given !== undefined && !isEarlier(given, held) && !sameSummary(given, held)) {
        moved = true
        kept.current = given
        holderChanged(held, given, answered === true && !unasked.current, reading.current)
        setShown((now) => (now.kind === 'ready' ? { ...now, summary: given } : now))
        if (saidOwner.current !== undefined && ownerOf(given) !== saidOwner.current) {
          saidOwner.current = undefined
          setSaid(null)
        }
      }
      if (moved) changed()
      else if (failed || desk.wants(id)) readAgain()
    })
    return () => {
      stopped = true
      unlisten()
      detach()
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [id, feed, desk])

  useLayoutEffect(() => {
    // Found gone with the focus in the box: in the box shown read-only, if there is one.
    if (shown.kind === 'gone' && boxFocus.current) {
      boxFocus.current = false
      section.current?.querySelector<HTMLTextAreaElement>('.wb-composer textarea')?.focus()
    }
    const area = thread.current
    if (toThread.current) {
      toThread.current = false
      area?.focus({ preventScroll: true })
    }
    const wanted = fromBottom.current
    if (area === null || wanted === null) return
    fromBottom.current = null
    area.scrollTop = area.scrollHeight - area.clientHeight - wanted
  }, [shown])

  // A reply just sent shows at the bottom.
  const holding = reply.pending.length
  useLayoutEffect(() => {
    const area = thread.current
    if (holding > counted.current && area !== null) area.scrollTop = area.scrollHeight
    counted.current = holding
  }, [holding])

  function refused(failure: unknown, otherwise: () => void) {
    if (lost.current(failure)) return
    if (isNotFound(failure)) {
      const box = section.current?.querySelector('.wb-composer textarea')
      boxFocus.current = document.activeElement !== null && box === document.activeElement
      kept.current = null
      desk.lose(id)
      setPicking(null)
      setChoosing(false)
      setActing(false)
      setShown({ kind: 'gone' })
      gone.current(id)
      return
    }
    otherwise()
  }

  // The summary kept changed from `before` to `after`, as the comment at the
  // top says: by an answer to something done here when `answered`; the reads
  // numbered up to `readsBefore` had begun before.
  function holderChanged(before: WorkbenchSummary, after: WorkbenchSummary, answered: boolean, readsBefore: number) {
    if (holderOf(before) === holderOf(after)) return
    judging.current = null
    setAssigned(null)
    if (answered || before.assignee?.name !== me.current) return
    const name = after.assignee?.name
    if (after.assignee === null) judging.current = { after: readsBefore, since: before.assigned_at }
    else if (name && trimmed(desk.of(id).draft) !== '') setAssigned({ kind: 'moved_off', name })
  }

  // Lost to nobody: whether the read numbered `readNo` tells it was for want of a reply.
  function judge(detail: WorkbenchDetail, readNo: number) {
    const waiting = judging.current
    const held = kept.current
    if (waiting === null || held === null || readNo <= waiting.after || detail.events === null) return
    judging.current = null
    if (waiting.since === null || !timedOut(detail, me.current, waiting.since)) return
    if (held.assignee !== null || trimmed(desk.of(id).draft) === '') return
    if (held.state === 'ai') setAssigned({ kind: 'timed_out_ai' })
    else if (held.queued_at !== null) setAssigned({ kind: 'timed_out' })
  }

  // The latest page read again, merged into what is shown, as the comment at the top says.
  function joinLatest(detail: WorkbenchDetail, readNo: number) {
    const showing = present.current
    const held = kept.current
    if (showing.kind !== 'ready' || held === null) return
    const summary = isEarlier(detail.summary, held) ? held : detail.summary
    kept.current = summary
    holderChanged(held, summary, false, readNo - 1)
    judge(detail, readNo)
    const known = new Set(showing.messages.map((message) => message.id))
    const fresh = detail.messages.filter((message) => !known.has(message.id))
    const originals = new Map(showing.messages.map((message) => [message.id, JSON.stringify(mediaOf(message))]))
    const swapped = detail.messages.some((message) => {
      const before = originals.get(message.id)
      return before !== undefined && before !== JSON.stringify(mediaOf(message))
    })
    const noted = new Set(showing.events.map((event) => event.id))
    const freshNotes = (detail.events ?? []).some((event) => !noted.has(event.id))
    const area = thread.current
    const near = area === null || area.scrollHeight - area.clientHeight - area.scrollTop < NEAR_BOTTOM_PX
    if (detail.has_older && !detail.messages.some((message) => known.has(message.id))) {
      askedOlder.current += 1
      fromBottom.current = 0
      setShown((now) =>
        now.kind === 'ready'
          ? {
              ...now,
              summary,
              messages: inOrder(detail.messages),
              events: joinRecords(now.events, detail.events),
              hasOlder: true,
              older: 'idle',
            }
          : now,
      )
      return
    }
    if ((fresh.length > 0 || freshNotes || swapped) && near) fromBottom.current = 0
    setShown((now) =>
      now.kind === 'ready'
        ? {
            ...now,
            summary,
            messages: inOrder([...now.messages, ...detail.messages]),
            events: joinRecords(now.events, detail.events),
            hasOlder: detail.has_older && now.hasOlder,
          }
        : now,
    )
    if (fresh.length > 0) setNews(inOrder(fresh))
  }

  // What is being read stays where it is, whatever comes above it.
  function keepPlace() {
    const area = thread.current
    if (area !== null) fromBottom.current = area.scrollHeight - area.clientHeight - area.scrollTop
  }

  // Handing back, as the comment at the top says: the desk sends it once.
  function handBack() {
    const asking = desk.handBack(id)
    if (asking === null) return
    saidOwner.current = undefined
    setSaid(null)
    asking.then((result) => {
      if (!mounted.current || result === null) return
      if (result.given && result.summary === null && kept.current !== null) {
        feed.tell({ summaries: [withTheAi(kept.current)], tooMany: false, answered: true })
      }
      const held = kept.current
      if (held === null) return
      saidOwner.current = ownerOf(held)
      setSaid(result.given ? 'given' : 'not_given')
    })
  }

  // Taking it, as the comment at the top says: the desk sends it once.
  function take() {
    const asking = desk.claim(id)
    if (asking === null) return
    setAssigned(null)
    asking.then((result) => {
      if (!mounted.current || result === null) return
      if (!result.taken) {
        setAssigned(result.by === null ? { kind: 'not_taken' } : { kind: 'claim_lost', name: result.by })
        return
      }
      if (result.summary === null && kept.current !== null) {
        feed.tell({ summaries: [withMe(kept.current, username)], tooMany: false, answered: true })
      }
    })
  }

  // Transferring or assigning, as the comment at the top says: the desk sends it
  // once, and the dialog says what this leaves to it.
  function moveTo(chosen: Chosen): Promise<Moved | null> | null {
    if ('group' in chosen) return queueTo(chosen.group)
    const { member } = chosen
    const asking = desk.move(id, { account: member.id })
    if (asking === null) return null
    return asking.then((result) => {
      if (!mounted.current || result === null) return result
      if (result.moved) {
        if (result.summary === null && kept.current !== null) {
          const holder = { id: member.id, name: member.username }
          feed.tell({ summaries: [withHolder(kept.current, holder)], tooMany: false, answered: true })
        }
        const name = kept.current?.assignee?.name
        setAssigned(name && name !== me.current ? { kind: 'moved', name } : null)
        setChoosing(false)
      } else {
        lostHold(result)
      }
      return result
    })
  }

  // To a group's queue, as the comment at the top says.
  function queueTo(group: WorkbenchNamed): Promise<Moved | null> | null {
    const asking = desk.move(id, { group: group.id })
    if (asking === null) return null
    const name = group.name ?? ''
    return asking.then((result) => {
      if (!mounted.current || result === null) return result
      if (result.moved) {
        const { summary } = result
        if (summary === null) {
          if (kept.current !== null) {
            feed.tell({ summaries: [inQueue(kept.current, group)], tooMany: false, answered: true })
          }
          setAssigned({ kind: 'moved_q', group: name })
        } else if (summary.assignee !== null) {
          const holder = summary.assignee.name
          setAssigned(holder && holder !== me.current ? { kind: 'moved', name: holder } : null)
        } else {
          setAssigned({ kind: summary.queued_at !== null ? 'moved_q' : 'to_queue_phone', group: name })
        }
        setChoosing(false)
      } else {
        lostHold(result)
      }
      return result
    })
  }

  // 409 not_holder: the dialog closes, and its summary is heard as the changes' are.
  function lostHold(result: Moved) {
    if (result.moved || result.why !== 'not_holder') return
    setChoosing(false)
    if (result.summary === null) {
      setAssigned({ kind: 'not_moved' })
    } else {
      unasked.current = true
      feed.tell({ summaries: [result.summary], tooMany: false, answered: true })
      unasked.current = false
    }
  }

  function openMove() {
    backTo.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setChoosing(true)
  }

  function openActs() {
    backTo.current = actsButton.current
    setActing(true)
  }

  function pick(resend: number | null) {
    opener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    setPicking({ resend })
  }

  // Send again, as the comment at the top says.
  function resendOf(pending: Pending, open: boolean) {
    const choose = pending.pick || (pending.template === null && !open && pending.state === 'failed')
    if (choose) pick(pending.id)
    else desk.resend(id, pending.id)
  }

  // The templates not read: true when that was the chat's or the page's to take in hand.
  function templatesRefused(failure: unknown): boolean {
    let handled = true
    refused(failure, () => {
      handled = false
    })
    return handled
  }

  function retry() {
    kept.current = null
    setShown({ kind: 'loading' })
    setAttempt((count) => count + 1)
  }

  function showOlder() {
    if (shown.kind !== 'ready' || !shown.hasOlder || shown.older === 'busy') return
    const first = shown.messages[0]
    if (first === undefined) return
    const mine = asked.current
    askedOlder.current += 1
    const wanted = askedOlder.current
    setShown({ ...shown, older: 'busy' })
    // Only the messages and whether there are more: the rest of a page further back is not the conversation's now.
    readConversation(id, first.id).then(
      (page) => {
        if (mine !== asked.current || wanted !== askedOlder.current) return
        keepPlace()
        toThread.current = !page.has_older && document.activeElement === olderButton.current
        setShown((now) =>
          now.kind === 'ready'
            ? { ...now, messages: inOrder([...page.messages, ...now.messages]), hasOlder: page.has_older, older: 'idle' }
            : now,
        )
      },
      (failure: unknown) => {
        if (mine !== asked.current || wanted !== askedOlder.current) return
        refused(failure, () => {
          keepPlace()
          setShown((now) => (now.kind === 'ready' ? { ...now, older: 'failed' } : now))
        })
      },
    )
  }

  const ready = shown.kind === 'ready' ? shown : null
  const able = ready !== null && canReply(ready.summary, username, supervisor)
  // No longer the one signed in's to reply: the dialog goes with the box, and does not come back with it.
  useEffect(() => {
    if (!able) setPicking(null)
  }, [able])
  const handable = ready !== null && (reply.handing || canHandBack(ready.summary, username, supervisor))
  const movable = ready !== null && canMove(ready.summary, username, supervisor)
  // Narrower than 1000 pixels, where the chat has Back: into More actions.
  const folded = onBack !== undefined && movable
  // More actions goes with its button, and does not come back by itself.
  useEffect(() => {
    if (!folded) setActing(false)
  }, [folded])
  const assignWords = WORKBENCH_ASSIGN_TEXT[lang]
  const open = windowOpen(reply, Date.now())
  const items = ready ? withPending(ready.messages, recordsShown(ready, username, lang), reply.pending) : []
  const head = ready ? handling(ready.summary, username, lang, words) : null
  // Gone with words in the box (crm-taken): the box stays, read-only.
  const keeping = shown.kind === 'gone' && trimmed(reply.draft) !== ''
  return (
    <section ref={section} className="wb-conversation">
      {(onBack || shown.kind === 'loading' || ready) && (
        <header className="wb-chat-head">
          {onBack && (
            <button
              ref={back}
              type="button"
              className="wb-back"
              aria-label={words.back}
              title={words.back}
              onClick={onBack}
            >
              <BackArrow />
            </button>
          )}
          {shown.kind === 'loading' && asMe === undefined && (
            <span className="wb-bone" style={{ width: 190, height: 20 }} />
          )}
          {(ready || asMe !== undefined) && (
            <div className="wb-chat-heads">
              <h1 id={title}>{ready ? phoneNumber(ready.summary.customer_ref) : t.inbox}</h1>
              {ready && <p className={head?.due ? 'wb-due' : undefined}>{head?.text}</p>}
              {asMe !== undefined && (
                <p className="wb-as-me" title={asMe}>
                  {withName(WORKBENCH_CRM_TEXT[lang].as_me, asMe)}
                </p>
              )}
            </div>
          )}
          {movable && !folded && (
            <button type="button" className="wb-secondary" aria-haspopup="dialog" onClick={openMove}>
              {supervisor ? assignWords.assign : assignWords.transfer}
            </button>
          )}
          {handable && !folded && (
            // Not `disabled`, which would take the focus from whoever pressed it.
            <button type="button" className="wb-secondary" aria-disabled={reply.handing} onClick={handBack}>
              {reply.handing ? words.handing : words.handback}
            </button>
          )}
          {folded && (
            <button
              ref={actsButton}
              type="button"
              className="wb-back"
              aria-haspopup="dialog"
              aria-expanded={acting}
              aria-label={assignWords.acts}
              title={assignWords.acts}
              onClick={openActs}
            >
              <Dots />
            </button>
          )}
        </header>
      )}
      {shown.kind === 'loading' && (
        <div className="wb-thread wb-grid" aria-busy="true">
          <span className="wb-bone" style={{ width: '46%', height: 46 }} />
          <span className="wb-bone wb-bone-ours" style={{ width: '54%', height: 66 }} />
          <span className="wb-bone" style={{ width: '38%', height: 46 }} />
        </div>
      )}
      {shown.kind === 'failed' && (
        <div className="wb-blank wb-grid">
          <h2>{words.chat_bad}</h2>
          <p>{words.bad_sub}</p>
          <button type="button" className="wb-secondary" onClick={retry}>
            {t.retry}
          </button>
        </div>
      )}
      {shown.kind === 'gone' && (
        <div className={keeping ? 'wb-blank' : 'wb-blank wb-grid'}>
          <h2>{words.gone_h}</h2>
          <p>{words.gone_sub}</p>
        </div>
      )}
      {keeping && <KeptBox text={reply.draft} lang={lang} words={words} />}
      {ready && (
        <div ref={thread} className="wb-thread wb-grid" tabIndex={0} role="region" aria-labelledby={title}>
          {ready.hasOlder && ready.messages.length > 0 && (
            <div className="wb-more">
              {/* Not `disabled`, which would take the focus from whoever pressed it. */}
              <button
                ref={olderButton}
                type="button"
                className="wb-secondary"
                aria-disabled={ready.older === 'busy'}
                onClick={showOlder}
              >
                {words.older}
              </button>
              {ready.older === 'failed' && <p>{words.bad_sub}</p>}
            </div>
          )}
          {items.map((item, index) => {
            const moment = new Date(item.at)
            const previous = items[index - 1]
            const newDay = previous === undefined || !sameDay(new Date(previous.at), moment)
            const day = newDay && <span className="wb-day">{dayHeading(moment, lang, words)}</span>
            if ('message' in item) {
              return (
                <Fragment key={item.message.id}>
                  {day}
                  <Message
                    chat={id}
                    message={item.message}
                    moment={moment}
                    lang={lang}
                    username={username}
                    words={words}
                    onLost={(failure) => lost.current(failure)}
                  />
                </Fragment>
              )
            }
            if ('record' in item) {
              return (
                <Fragment key={`record-${item.record.id}`}>
                  {day}
                  <AssignRecord text={item.text} at={item.at} lang={lang} />
                </Fragment>
              )
            }
            const { pending } = item
            return (
              <Fragment key={`reply-${pending.id}`}>
                {day}
                <Unsent
                  pending={pending}
                  lang={lang}
                  words={words}
                  busy={reply.busy || reply.claiming}
                  resend={able}
                  reuse={able}
                  onResend={() => {
                    if (!reply.busy && !reply.claiming) resendOf(pending, open)
                  }}
                  onReuse={() => desk.reuse(id, pending.id)}
                />
              </Fragment>
            )
          })}
        </div>
      )}
      {ready && (
        <ReplyBox
          id={id}
          desk={desk}
          reply={reply}
          summary={ready.summary}
          able={able}
          open={open}
          said={said}
          assigned={assigned}
          lang={lang}
          words={words}
          onTemplate={() => pick(null)}
          onTake={take}
        />
      )}
      {able && picking && (
        <WorkbenchTemplate
          id={id}
          desk={desk}
          busy={reply.busy || reply.claiming}
          resend={picking.resend}
          t={t}
          words={words}
          onClose={() => setPicking(null)}
          onRefused={templatesRefused}
        />
      )}
      {ready && folded && acting && (
        <MoreActions
          number={phoneNumber(ready.summary.customer_ref)}
          lang={lang}
          supervisor={supervisor}
          handable={handable}
          handing={reply.handing}
          onMove={() => {
            setActing(false)
            setChoosing(true)
          }}
          onHandBack={() => {
            setActing(false)
            handBack()
          }}
          onClose={() => setActing(false)}
        />
      )}
      {ready && choosing && (
        <WorkbenchTransfer
          summary={ready.summary}
          username={username}
          supervisor={supervisor}
          groups={groups}
          busy={reply.moving}
          lang={lang}
          t={t}
          onMove={moveTo}
          onClose={() => setChoosing(false)}
          onLost={(failure) => lost.current(failure)}
        />
      )}
      <div className="wb-live" aria-live="polite">
        {news.map((message) => (
          <p key={message.id}>{`${spokenOf(message, lang)} ${byLine(message, lang, username, words)}`}</p>
        ))}
      </div>
    </section>
  )
}

// The text as it was written: line breaks kept, and nothing in it read as
// markup, a link or a format. With an original, WorkbenchMedia.tsx's.
function Message({
  chat,
  message,
  moment,
  lang,
  username,
  words,
  onLost,
}: {
  chat: number
  message: WorkbenchMessage
  moment: Date
  lang: WorkbenchLang
  username: string
  words: WorkbenchInboxText
  onLost: (failure: unknown) => boolean
}) {
  const { side, who } = authorOf(message, username, words)
  const media = mediaOf(message)
  return (
    <div className={`wb-msg wb-msg-${side}`}>
      {media === null ? (
        <div className="wb-bubble">{message.body}</div>
      ) : (
        <WorkbenchMedia chat={chat} message={message} media={media} moment={moment} lang={lang} onLost={onLost} />
      )}
      <div className="wb-by">
        {who && `${who} · `}
        <time dateTime={message.created_at}>{clockTime(moment, lang)}</time>
      </div>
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
