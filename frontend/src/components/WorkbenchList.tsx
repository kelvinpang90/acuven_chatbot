import { useEffect, useRef, useState } from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT, type WorkbenchInboxText } from '../i18n/workbenchInbox'
import {
  ANSWER_WAIT_MS,
  HELD_MOST,
  clockTime,
  dayOf,
  isToday,
  momentIn,
  phoneNumber,
  readChanges,
  readConversations,
  type ChangesFeed,
  type ConversationsQuery,
  type WorkbenchChannel,
  type WorkbenchChanges,
  type WorkbenchConversations,
  type WorkbenchNamed,
  type WorkbenchSummary,
  type WorkbenchView,
} from '../workbenchApi'
import WorkbenchPresence, { type PresenceHooks } from './WorkbenchPresence'

// The list of conversations (CHAT-TASK-106), after the boards inbox-none,
// inbox-empty, inbox-loading, inbox-failed, inbox-phone, inbox-phone-zh and
// inbox-filter-empty-phone, and the rules in docs/design/workbench/README.md.
// Since CHAT-TASK-107 a row is a button that opens its conversation (`onOpen`);
// the one open is marked aria-current, and one the page found gone (`gone`)
// is taken out of the rows shown.
//
// Four filters, each a `view` of GET /api/workbench/conversations, and, when
// the answer names more than one channel, the WhatsApp numbers in the
// browser's own drop-down. The number picked stays when the filter changes,
// and picking one is handled as changing the filter: the skeleton, then the
// first page, and an answer to an earlier pick is dropped when it comes. So is
// every answer once the page has gone. More pages are read on asking, their
// rows added after the ones shown, each id once; one that cannot be read
// leaves the rows and the button where they are.
//
// Since CHAT-TASK-108 the list follows the changes (D-11). Once it is first
// read, every 3 seconds after the last round ended it asks for what changed
// since the `read_at` given last, one request at a time, each given up on after
// 15 seconds; the answer goes to the chat open too (`feed`). Each summary given
// is merged into the rows: one changed earlier than the row shown is left; one
// as late or later replaces it where it now goes in the list's order, or leaves
// the list when it no longer fits the filter and the number, or when it goes
// past the last row read while there are pages to come (that row's place as it
// was read, which is where the next page starts). `too_many`, or five minutes
// since the list was last read whole, reads it whole again: as many pages as
// had been read, put in place of the rows, the scroll where it was and Show
// more disabled meanwhile; until that worked a `too_many` round does not move
// `since` on. One that failed is tried again the next round, unless another
// first page has been read since. A round fails when it gets no answer, one it
// cannot read or any refusal: two in a row put the "connection lost" band up
// (`onConnection`), one that works takes it down. A change of filter, number or
// group, or Try again, stops a reading whole on its way, its request with it,
// and drops a page of Show more on its way, neither counting as a failure; the
// round after comes 3 seconds later, as ever.
//
// Every row read gone from the list while there are pages to come is not
// "nothing": the skeleton, and the first page read again as Try again does,
// the filter, the number and the group as they were. A page of Show more on its
// way is not waited for, and its answer is dropped; a reading whole on its way
// is, and only if it too leaves no row with pages to come is the first page read
// again. Show more going from under the focus as a reading whole comes gives it
// to the last row, or, with no row shown, to the filter picked.
//
// Since CHAT-TASK-109 a summary given by the answer to a reply is merged too,
// as a round's is (the feed's `answered`).
//
// A request refused because the session ended or wants a new password is the
// page's to handle (`onLost`), and stops the rounds; anything else is "couldn't
// load".
//
// Since CHAT-TASK-113 the row online or away is at the top (WorkbenchPresence.tsx),
// told the team each round gives with the moment it was asked (the feed's
// `mark`), and whether a number the last answer that worked gave assigns chats
// by itself; with none, the list is as it was.
//
// Since CHAT-TASK-114 (assign-queue, assign-queue-empty-phone, and the rows of
// assign-desktop, assign-phone and assign-take) a row mine with a time to reply
// by says it where the group's name goes, in the warning's colour, and one
// nobody has in a queue says since when. While a number assigns chats by
// itself, Queue is the last filter: the view `queue`, the numbers' drop-down
// swapped for the groups' the answer gives, a group picked sent as `group` and
// no number sent; the number picked comes back with any other filter. A group
// picked that the latest answer no longer gives goes back to all of them, and
// the queue to All once no number given assigns any more. Its order is the
// backend's, the round begun earliest first, at one moment the smaller id
// first, and the changes are merged by it as by the list's own: a summary fits
// while it is queued, and in the group picked if one is.
//
// Since CHAT-TASK-117 the groups of the latest answer that worked are told to
// the page too (`onGroups`), for the chat's dialog to send one to a group.
//
// Since CHAT-TASK-119 each round tells how many notices are unread (the feed's
// `notices`), and the page is given what the session is checked by (`checkWith`),
// for the alerts in the header.
//
// Since CHAT-TASK-129 (DESIGN_CRM_LINK.md 6.3, and 15, 13 and 14) each round
// gives `held`: the chat open, unless the latest answer that worked names its
// number as one that assigns chats, or it is shown gone already (`lostOf`); and
// the rows on a number that does not. More than HELD_MOST, the chat open goes
// every time and the rows take turns: of those not given yet this lap, the
// first ones in the list's order now, and once all have been given the lap
// starts again; fewer left than there is room for, only those, and the next
// round starts a new lap. A round counts as given once its answer could be
// read, whatever came of a reading whole after it. The answer's `gone` is dealt
// with before the rest of it, a `too_many` round's too: those rows are taken
// out, and the chat open, when among them, shows it gone (WorkbenchChat.tsx).
// One given back later, its owner changed again, comes back as any change does.

type Filter = 'all' | 'waiting' | 'team' | 'mine' | 'queue'

const FILTERS: Filter[] = ['all', 'waiting', 'team', 'mine']

const VIEWS: Record<Filter, WorkbenchView> = {
  all: 'all',
  waiting: 'requested',
  team: 'human',
  mine: 'mine',
  queue: 'queue',
}

// D-11, and the list read whole again every five minutes for what the changes missed.
const ROUND_EVERY_MS = 3_000
const WHOLE_EVERY_MS = 5 * 60_000

interface Query {
  filter: Filter
  // The number picked, kept while the queue is shown, but not sent with it.
  channel: number | null
  // The queue's group picked; null for all of them.
  group: number | null
}

/**
 * Where a row stands in the list's order: its latest message, else its last
 * change, and its id. The queue's order, the round begun earliest first and the
 * smaller id first, is that one turned round, and its place has both negated.
 */
interface Place {
  at: number
  id: number
}

type Shown =
  | { kind: 'loading' }
  | { kind: 'failed' }
  | {
      kind: 'ready'
      rows: WorkbenchSummary[]
      next: string | null
      more: 'idle' | 'busy' | 'failed'
      // How many pages have been read, and the last row of the last one as it was read.
      pages: number
      last: Place | null
      // Read whole again just now.
      whole: boolean
    }

/** How a round went: `dropped` neither worked nor failed. */
type Outcome = 'done' | 'failed' | 'dropped' | 'lost'

type Tone = 'ai' | 'you' | 'waiting' | 'other'

const SKELETON = [150, 132, 160, 140, 150]

interface Tag {
  tone: Tone
  text: string
  // What goes where the group's name does; `due` in the warning's colour.
  meta: string | null
  due: boolean
}

// The tag: the first that fits, in the README's order, the assignment's two
// rows put in (CHAT-TASK-114). "Me" is a colleague named as the one signed in;
// another whose name is not given is the team.
function tagOf(row: WorkbenchSummary, username: string, lang: WorkbenchLang, words: WorkbenchInboxText): Tag {
  const group = row.group?.name || null
  const tag = (tone: Tone, text: string): Tag => ({ tone, text, meta: group, due: false })
  if (row.state === 'ai') return tag('ai', words.t_ai)
  const { assignee } = row
  const assign = WORKBENCH_ASSIGN_TEXT[lang]
  if (assignee !== null) {
    if (assignee.name === username && row.reply_due_at !== null) {
      const due = assign.due.replaceAll('{time}', momentIn(new Date(row.reply_due_at), lang))
      return { tone: 'you', text: words.t_you, meta: due, due: true }
    }
    if (assignee.name === username) return tag('you', words.t_you)
    if (assignee.name) return tag('other', words.t_who.replaceAll('{name}', assignee.name))
    return tag('other', words.t_team)
  }
  if (row.queued_at !== null) {
    const time = momentIn(new Date(row.queued_at), lang)
    // With no name, the half of `since` that has the time.
    const since = group === null ? assign.since.split(' · ').find((half) => half.includes('{time}'))! : assign.since
    const meta = since.replaceAll('{group}', group ?? '').replaceAll('{time}', time)
    return { ...tag('waiting', assign.t_queue), meta }
  }
  if (row.state === 'requested') return tag('waiting', words.waiting)
  if (row.phone_touched || row.via === 'phone_app') return tag('other', words.t_phone)
  return tag('other', words.t_team)
}

function unique(rows: WorkbenchSummary[]): WorkbenchSummary[] {
  const seen = new Set<number>()
  return rows.filter((row) => {
    if (seen.has(row.id)) return false
    seen.add(row.id)
    return true
  })
}

function placeOf(row: WorkbenchSummary, filter: Filter): Place {
  if (filter === 'queue') return { at: -Date.parse(row.since ?? row.queued_at ?? row.updated_at), id: -row.id }
  return { at: Date.parse(row.last_message_at ?? row.updated_at), id: row.id }
}

/** Whether `one` comes after `other` in the list: latest first, and at one moment the larger id first. */
function after(one: Place, other: Place): boolean {
  return one.at < other.at || (one.at === other.at && one.id < other.id)
}

/** The place of the last of `rows`, a page just read; `before` when it has none. */
function lastOf(rows: WorkbenchSummary[], before: Place | null, filter: Filter): Place | null {
  const row = rows[rows.length - 1]
  return row === undefined ? before : placeOf(row, filter)
}

// Whether a row belongs under the filter and the number, judged as the backend
// does: Waiting and With team by the state, Mine by the colleague's username,
// and the queue by its moment queued and the group picked, whatever the number.
function fits(row: WorkbenchSummary, { filter, channel, group }: Query, username: string): boolean {
  if (filter === 'queue') return row.queued_at !== null && (group === null || row.group?.id === group)
  if (channel !== null && row.channel_id !== channel) return false
  if (filter === 'waiting') return row.state === 'requested'
  if (filter === 'team') return row.state === 'human'
  if (filter === 'mine') return row.assignee !== null && row.assignee.name === username
  return true
}

/** What the list asks GET /conversations for: no number with the queue, which readConversations sees to. */
function requestOf(query: Query, cursor: string | null): ConversationsQuery {
  return { view: VIEWS[query.filter], channel: query.channel, group: query.group, cursor }
}

function same(one: WorkbenchSummary, other: WorkbenchSummary): boolean {
  return JSON.stringify(one) === JSON.stringify(other)
}

/** The summaries of a round merged one by one into the rows shown, as the comment at the top says. */
function merged(shown: Shown, given: WorkbenchSummary[], query: Query, username: string): Shown {
  if (shown.kind !== 'ready') return shown
  let { rows } = shown
  for (const row of given) {
    const held = rows.find((each) => each.id === row.id)
    if (held !== undefined && (Date.parse(row.updated_at) < Date.parse(held.updated_at) || same(row, held))) continue
    rows = rows.filter((each) => each.id !== row.id)
    if (!fits(row, query, username)) continue
    const place = placeOf(row, query.filter)
    if (shown.next !== null && shown.last !== null && after(place, shown.last)) continue
    const index = rows.findIndex((each) => after(placeOf(each, query.filter), place))
    rows = index === -1 ? [...rows, row] : [...rows.slice(0, index), row, ...rows.slice(index)]
  }
  return rows === shown.rows ? shown : { ...shown, rows }
}

/**
 * What a round gives as `held`, as the comment at the top says, and of it the
 * rows taking their turn, to count as given this `lap` once the answer is read.
 * `openChannel` undefined is a number not known, which goes as one not named.
 */
function holding(
  rows: WorkbenchSummary[],
  channels: WorkbenchChannel[],
  open: number | null,
  openChannel: number | undefined,
  lap: Set<number>,
): { held: number[]; turns: number[] } {
  const always =
    open !== null && !channels.some((each) => each.id === openChannel && each.assignment_enabled) ? [open] : []
  const unassigned = new Set(channels.filter((each) => !each.assignment_enabled).map((each) => each.id))
  const others = [...new Set(rows.filter((row) => unassigned.has(row.channel_id)).map((row) => row.id))].filter(
    (id) => id !== open,
  )
  if (always.length + others.length <= HELD_MOST) {
    lap.clear()
    return { held: [...always, ...others], turns: [] }
  }
  let left = others.filter((id) => !lap.has(id))
  if (left.length === 0) {
    lap.clear()
    left = others
  }
  const turns = left.slice(0, HELD_MOST - always.length)
  return { held: [...always, ...turns], turns }
}

export default function WorkbenchList({
  lang,
  t,
  username,
  selected,
  gone,
  feed,
  onOpen,
  onConnection,
  onLost,
  presence,
  onGroups,
  checkWith,
  lostOf,
}: {
  lang: WorkbenchLang
  t: WorkbenchText
  username: string
  /** The conversation open, if any. */
  selected: number | null
  /** The last conversation found gone: a new object each time, its row taken out of those shown. */
  gone: { id: number } | null
  /** Where each answer to the changes, and each list read whole again, is told. */
  feed: ChangesFeed
  onOpen: (id: number) => void
  /** True while the rounds keep failing, two in a row and more; false once one works. */
  onConnection: (lost: boolean) => void
  /** True when the page has taken the failure in hand and is moving on; the list then does nothing. */
  onLost: (failure: unknown) => boolean
  /** What the row online or away needs of the page. */
  presence: PresenceHooks
  /** The groups of the latest answer that worked, each time one comes. */
  onGroups?: (groups: WorkbenchNamed[]) => void
  /** Given, each render, what the session is checked by: the conversation open, else the first row, else none. */
  checkWith?: { current: () => number | null }
  /** Whether the conversation is shown no longer to be seen: the chat open then is not held. */
  lostOf?: (id: number) => boolean
}) {
  const words = WORKBENCH_INBOX_TEXT[lang]
  const assign = WORKBENCH_ASSIGN_TEXT[lang]
  // A new object for every pick and every retry, each read once.
  const [query, setQuery] = useState<Query>({ filter: 'all', channel: null, group: null })
  const [channels, setChannels] = useState<WorkbenchChannel[]>([])
  const [groups, setGroups] = useState<WorkbenchNamed[]>([])
  const [shown, setShown] = useState<Shown>({ kind: 'loading' })
  // The `read_at` of the first page first read: the rounds start from it.
  const [firstRead, setFirstRead] = useState<string | null>(null)
  const { filter, channel, group } = query
  const assigning = channels.some((each) => each.assignment_enabled)
  // Which first page the list is on: an answer to another one, or one that
  // comes after the page has gone, is dropped.
  const asked = useRef(0)
  // Which page of Show more is wanted: one on its way when the list is read whole is dropped.
  const askedMore = useRef(0)
  // When the list was last read whole, a first page included, by performance.now().
  const wholeAt = useRef(0)
  // The reading whole on its way: its requests stopped when another first page is asked for.
  const reading = useRef<AbortController | null>(null)
  // The requests and the conversations found gone, numbered as they come: an
  // answer asked for before a conversation was found gone may still give it.
  const turn = useRef(0)
  const goneAt = useRef(new Map<number, number>())
  // Show more, and the row, or the filter picked, to have its focus when it goes with the last page.
  const moreButton = useRef<HTMLButtonElement>(null)
  const nextFocus = useRef<number | 'filter' | null>(null)
  const list = useRef<HTMLElement>(null)
  // Read through refs, so that a new callback is not a new request, and the
  // rounds see the list as it is now.
  const lost = useRef(onLost)
  const connection = useRef(onConnection)
  const toldGroups = useRef(onGroups)
  const present = useRef({ shown, query, username, selected, gone, channels, lostOf })

  useEffect(() => {
    lost.current = onLost
    connection.current = onConnection
    toldGroups.current = onGroups
    present.current = { shown, query, username, selected, gone, channels, lostOf }
    if (checkWith) checkWith.current = checkBy
  })

  /**
   * The conversation open, else the first row shown, else none: what the
   * session is checked by. One open but found gone is as none (CHAT-TASK-128).
   */
  function checkBy(): number | null {
    const { shown: now, selected: open, gone: found } = present.current
    if (open !== null && open !== found?.id) return open
    return now.kind === 'ready' ? (now.rows[0]?.id ?? null) : null
  }

  /** The rows of an answer asked for at `began`, less those found gone since. */
  function stillThere(rows: WorkbenchSummary[], began: number): WorkbenchSummary[] {
    return rows.filter((row) => (goneAt.current.get(row.id) ?? 0) < began)
  }

  /** The numbers and the groups of the latest answer that worked. */
  function keepNamed(page: WorkbenchConversations) {
    setChannels(page.channels)
    setGroups(page.groups)
    toldGroups.current?.(page.groups)
  }

  useEffect(() => {
    asked.current += 1
    const mine = asked.current
    turn.current += 1
    const began = turn.current
    readConversations(requestOf(query, null)).then(
      (page) => {
        if (mine !== asked.current) return
        wholeAt.current = performance.now()
        feed.readAt = page.read_at
        keepNamed(page)
        setShown({
          kind: 'ready',
          rows: unique(stillThere(page.conversations, began)),
          next: page.next_page,
          more: 'idle',
          pages: 1,
          last: lastOf(page.conversations, null, query.filter),
          whole: false,
        })
        setFirstRead((first) => first ?? page.read_at)
      },
      (failure: unknown) => {
        if (mine !== asked.current || lost.current(failure)) return
        setShown({ kind: 'failed' })
      },
    )
    return () => {
      asked.current += 1
      reading.current?.abort()
    }
  }, [query, feed])

  // A summary an answer to a reply gave (CHAT-TASK-109) is merged as a round's is.
  useEffect(
    () =>
      feed.listen(({ summaries, answered }) => {
        if (!answered) return
        const { query: wanted, username: me } = present.current
        setShown((shown) => merged(shown, summaries, wanted, me))
      }),
    [feed],
  )

  useEffect(() => {
    if (gone === null) return
    turn.current += 1
    goneAt.current.set(gone.id, turn.current)
    setShown((now) => (now.kind === 'ready' ? { ...now, rows: now.rows.filter((row) => row.id !== gone.id) } : now))
  }, [gone])

  // The rounds, from the first page first read until the page goes: the timer
  // cleared and the request on its way dropped then, its answer with it.
  useEffect(() => {
    if (firstRead === null) return
    const controller = new AbortController()
    const waiting = { signal: controller.signal, wait: ANSWER_WAIT_MS }
    let since = firstRead
    let failures = 0
    // The first page a reading whole failed on (`asked`), to try again next round while it is still the one.
    let owed: number | null = null
    // The rows given as `held` this lap, past HELD_MOST (CHAT-TASK-129).
    const lap = new Set<number>()
    let timer = 0
    let stopped = false

    function refused(failure: unknown): Outcome {
      return lost.current(failure) ? 'lost' : 'failed'
    }

    // The list read whole again, page after page as far as it had been read.
    // Null when there was nothing to read again, the list not being shown.
    async function readWhole(): Promise<Outcome | null> {
      const { shown: before, query: wanted } = present.current
      if (before.kind !== 'ready') return null
      const mine = asked.current
      turn.current += 1
      const began = turn.current
      askedMore.current += 1
      const stop = new AbortController()
      reading.current = stop
      setShown((shown) =>
        shown.kind === 'ready' ? { ...shown, whole: true, more: shown.more === 'busy' ? 'idle' : shown.more } : shown,
      )
      const pages: WorkbenchConversations[] = []
      let cursor: string | null = null
      try {
        do {
          const page: WorkbenchConversations = await readConversations(requestOf(wanted, cursor), {
            signal: stop.signal,
            wait: ANSWER_WAIT_MS,
          })
          if (stopped || mine !== asked.current) return 'dropped'
          pages.push(page)
          cursor = page.next_page
        } while (cursor !== null && pages.length < before.pages)
      } catch (failure) {
        if (stopped || mine !== asked.current) return 'dropped'
        setShown((shown) => (shown.kind === 'ready' ? { ...shown, whole: false } : shown))
        return refused(failure)
      } finally {
        if (reading.current === stop) reading.current = null
      }
      const last = pages[pages.length - 1]
      const rows = unique(stillThere(pages.flatMap((page) => page.conversations), began))
      // Show more going from under the focus: to the last row, or with none shown, to the filter picked.
      if (moreButton.current !== null && document.activeElement === moreButton.current) {
        if (rows.length === 0) nextFocus.current = 'filter'
        else if (last.next_page === null) nextFocus.current = rows[rows.length - 1].id
      }
      wholeAt.current = performance.now()
      keepNamed(last)
      setShown({
        kind: 'ready',
        rows,
        next: last.next_page,
        more: 'idle',
        pages: pages.length,
        last: pages.reduce<Place | null>((place, page) => lastOf(page.conversations, place, wanted.filter), null),
        whole: false,
      })
      feed.tell({ summaries: rows, tooMany: false })
      return 'done'
    }

    async function round(): Promise<Outcome> {
      let changes: WorkbenchChanges
      turn.current += 1
      const began = turn.current
      const marked = feed.mark()
      const { shown: now, channels: named, selected: open, lostOf: shownLost } = present.current
      const rows = now.kind === 'ready' ? now.rows : []
      const chat = open !== null && shownLost?.(open) ? null : open
      const openChannel =
        chat === null ? undefined : (rows.find((row) => row.id === chat)?.channel_id ?? feed.channelOf.get(chat))
      const { held: holds, turns } = holding(rows, named, chat, openChannel, lap)
      try {
        changes = await readChanges(since, holds, waiting)
      } catch (failure) {
        return stopped ? 'dropped' : refused(failure)
      }
      if (stopped) return 'dropped'
      for (const id of turns) lap.add(id)
      const { read_at: readAt, conversations, too_many: tooMany, colleagues, unread_notices: notices, gone: out } = changes
      // Gone first: out of the rows, and from an answer asked for before it (CHAT-TASK-129).
      if (out.length > 0) {
        turn.current += 1
        for (const id of out) goneAt.current.set(id, turn.current)
        const leaving = new Set(out)
        setShown((shown) =>
          shown.kind === 'ready' && shown.rows.some((row) => leaving.has(row.id))
            ? { ...shown, rows: shown.rows.filter((row) => !leaving.has(row.id)) }
            : shown,
        )
      }
      feed.readAt = readAt
      feed.tell({ summaries: conversations, tooMany, colleagues, asked: marked, notices, gone: out })
      const { query: wanted, username: me } = present.current
      const given = stillThere(conversations, began)
      setShown((shown) => merged(shown, given, wanted, me))
      if (!tooMany) since = readAt
      if (!tooMany && owed !== asked.current && performance.now() - wholeAt.current < WHOLE_EVERY_MS) return 'done'
      const outcome = await readWhole()
      if (outcome === null) return 'done'
      if (outcome === 'done') {
        owed = null
        if (tooMany) since = readAt
      } else if (outcome === 'failed') {
        owed = asked.current
      }
      return outcome
    }

    async function loop() {
      const outcome = await round()
      if (stopped || outcome === 'lost') return
      if (outcome === 'failed') failures += 1
      else if (outcome === 'done') failures = 0
      connection.current(failures >= 2)
      timer = window.setTimeout(loop, ROUND_EVERY_MS)
    }

    timer = window.setTimeout(loop, ROUND_EVERY_MS)
    return () => {
      stopped = true
      window.clearTimeout(timer)
      controller.abort()
      reading.current?.abort()
    }
  }, [firstRead, feed])

  useEffect(() => {
    const next = nextFocus.current
    if (next === null) return
    nextFocus.current = null
    const target = next === 'filter' ? '.wb-tabs [aria-pressed="true"]' : `[data-conversation="${next}"]`
    list.current?.querySelector<HTMLElement>(target)?.focus({ preventScroll: true })
  }, [shown])

  function reload(changed: Partial<Query> = {}) {
    setShown({ kind: 'loading' })
    setQuery({ ...query, ...changed })
  }

  // Every row read gone with pages to come: the skeleton, and the first page
  // read again as Try again does, once a reading whole on its way has done.
  const emptied = shown.kind === 'ready' && shown.rows.length === 0 && shown.next !== null
  useEffect(() => {
    if (emptied && shown.kind === 'ready' && !shown.whole) reload()
  })

  // The queue goes with the last number that assigned chats, and a group picked
  // with the groups of the latest answer (CHAT-TASK-114).
  useEffect(() => {
    if (filter !== 'queue') return
    if (!assigning) reload({ filter: 'all' })
    else if (group !== null && !groups.some((each) => each.id === group)) reload({ group: null })
  })

  // The rows as they are when the answer comes, a row taken out meanwhile included.
  function showMore() {
    if (shown.kind !== 'ready' || shown.next === null || shown.more === 'busy' || shown.whole) return
    const mine = asked.current
    askedMore.current += 1
    const wanted = askedMore.current
    const cursor = shown.next
    turn.current += 1
    const began = turn.current
    setShown({ ...shown, more: 'busy' })
    readConversations(requestOf(query, cursor)).then(
      (page) => {
        if (mine !== asked.current || wanted !== askedMore.current) return
        const come = stillThere(page.conversations, began)
        if (page.next_page === null && document.activeElement === moreButton.current) {
          const { shown: before } = present.current
          const held = before.kind === 'ready' ? before.rows : []
          const first = come.find((row) => !held.some((each) => each.id === row.id)) ?? held[held.length - 1]
          nextFocus.current = first?.id ?? null
        }
        keepNamed(page)
        setShown((now) =>
          now.kind === 'ready'
            ? {
                ...now,
                rows: unique([...now.rows, ...come]),
                next: page.next_page,
                more: 'idle',
                pages: now.pages + 1,
                last: lastOf(page.conversations, now.last, filter),
              }
            : now,
        )
      },
      (failure: unknown) => {
        if (mine !== asked.current || wanted !== askedMore.current || lost.current(failure)) return
        setShown((now) => (now.kind === 'ready' ? { ...now, more: 'failed' } : now))
      },
    )
  }

  return (
    <main ref={list} className="wb-list">
      <WorkbenchPresence
        lang={lang}
        username={username}
        shown={assigning}
        feed={feed}
        hooks={presence}
        checkBy={checkBy}
        onLost={onLost}
      />
      <div className="wb-filters">
        <div className="wb-tabs" role="group" aria-label={t.inbox}>
          {(assigning ? [...FILTERS, 'queue' as const] : FILTERS).map((each) => (
            <button key={each} type="button" aria-pressed={each === filter} onClick={() => reload({ filter: each })}>
              {each === 'queue' ? assign.queue : words[each]}
            </button>
          ))}
        </div>
        {filter === 'queue' ? (
          <div className="wb-numbers">
            <select
              aria-label={assign.queues}
              value={group === null ? '' : String(group)}
              onChange={(event) => reload({ group: event.target.value === '' ? null : Number(event.target.value) })}
            >
              <option value="">{assign.queues}</option>
              {/* A group with no name given could not be told from another. */}
              {groups
                .filter((each) => each.name)
                .map((each) => (
                  <option key={each.id} value={String(each.id)}>
                    {each.name}
                  </option>
                ))}
            </select>
            <Chevron />
          </div>
        ) : (
          channels.length > 1 && (
            <div className="wb-numbers">
              <select
                aria-label={words.numbers}
                value={channel === null ? '' : String(channel)}
                onChange={(event) => reload({ channel: event.target.value === '' ? null : Number(event.target.value) })}
              >
                <option value="">{words.numbers}</option>
                {channels.map((each) => (
                  <option key={each.id} value={String(each.id)}>
                    {phoneNumber(each.display_number)}
                  </option>
                ))}
              </select>
              <Chevron />
            </div>
          )
        )}
      </div>
      {(shown.kind === 'loading' || emptied) && (
        <ul className="wb-rows" aria-busy="true">
          {SKELETON.map((width, index) => (
            <li key={index} className="wb-row">
              <span className="wb-row-line">
                <span className="wb-bone" style={{ width, height: 16 }} />
                <span className="wb-bone wb-bone-when" style={{ width: 48, height: 12 }} />
              </span>
              <span className="wb-bone" style={{ width: 96, height: 20 }} />
            </li>
          ))}
        </ul>
      )}
      {shown.kind === 'failed' && (
        <div className="wb-blank">
          <h2>{words.list_bad}</h2>
          <p>{words.bad_sub}</p>
          <button type="button" className="wb-secondary" onClick={() => reload()}>
            {t.retry}
          </button>
        </div>
      )}
      {shown.kind === 'ready' && shown.rows.length === 0 && !emptied && (
        <div className="wb-blank">
          {filter === 'queue' ? (
            <>
              <h2>{assign.empty_q}</h2>
              <p>{assign.empty_q_sub}</p>
            </>
          ) : (
            <>
              <h2>{filter === 'waiting' ? words.empty_f : words.empty_h}</h2>
              <p>{filter === 'waiting' ? words.empty_f_sub : words.empty_sub}</p>
            </>
          )}
        </div>
      )}
      {shown.kind === 'ready' && shown.rows.length > 0 && (
        <div className="wb-rows">
          <ul>
            {shown.rows.map((row) => (
              <Row
                key={row.id}
                row={row}
                lang={lang}
                username={username}
                words={words}
                open={row.id === selected}
                onOpen={onOpen}
              />
            ))}
          </ul>
          {shown.next !== null && (
            <div className="wb-more">
              {/* Not `disabled`, which would take the focus from whoever pressed it. */}
              <button
                ref={moreButton}
                type="button"
                className="wb-secondary"
                aria-disabled={shown.more === 'busy' || shown.whole}
                onClick={showMore}
              >
                {words.more}
              </button>
              {shown.more === 'failed' && <p>{words.bad_sub}</p>}
            </div>
          )}
        </div>
      )}
    </main>
  )
}

// The button carries the conversation's id, for the page to give the focus
// back to when the chat over the list is closed.
function Row({
  row,
  lang,
  username,
  words,
  open,
  onOpen,
}: {
  row: WorkbenchSummary
  lang: WorkbenchLang
  username: string
  words: WorkbenchInboxText
  open: boolean
  onOpen: (id: number) => void
}) {
  // The order the list comes in: the latest message, else the last change.
  const at = row.last_message_at ?? row.updated_at
  const moment = new Date(at)
  const tag = tagOf(row, username, lang, words)
  return (
    <li>
      <button
        type="button"
        className="wb-row"
        data-conversation={row.id}
        aria-current={open ? 'true' : undefined}
        onClick={() => onOpen(row.id)}
      >
        <span className="wb-row-line">
          <span className="wb-num">{phoneNumber(row.customer_ref)}</span>
          <time className="wb-when" dateTime={at}>
            {isToday(moment) ? clockTime(moment, lang) : dayOf(moment, lang)}
          </time>
        </span>
        <span className="wb-row-line">
          <span className={`wb-badge wb-badge-${tag.tone}`}>
            <span className="wb-badge-text">{tag.text}</span>
          </span>
          {tag.meta !== null && <span className={tag.due ? 'wb-meta wb-due' : 'wb-meta'}>{tag.meta}</span>}
        </span>
      </button>
    </li>
  )
}

/** The arrow of the account button and of the numbers' drop-down. */
export function Chevron() {
  return (
    <svg
      aria-hidden="true"
      width="18"
      height="18"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M6 9l6 6 6-6" />
    </svg>
  )
}
