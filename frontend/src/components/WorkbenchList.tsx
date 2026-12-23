import { useEffect, useRef, useState } from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_INBOX_TEXT, type WorkbenchInboxText } from '../i18n/workbenchInbox'
import {
  ANSWER_WAIT_MS,
  clockTime,
  dayOf,
  isToday,
  phoneNumber,
  readChanges,
  readConversations,
  type ChangesFeed,
  type WorkbenchChannel,
  type WorkbenchChanges,
  type WorkbenchConversations,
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
// `since` on. A round fails when it gets no answer, one it cannot read or any
// refusal: two in a row put the "connection lost" band up (`onConnection`),
// one that works takes it down. A change of filter or number drops a reading
// whole and a page of Show more on their way, without counting as a failure.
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

type Filter = 'all' | 'waiting' | 'team' | 'mine'

const FILTERS: Filter[] = ['all', 'waiting', 'team', 'mine']

const VIEWS: Record<Filter, WorkbenchView> = { all: 'all', waiting: 'requested', team: 'human', mine: 'mine' }

// D-11, and the list read whole again every five minutes for what the changes missed.
const ROUND_EVERY_MS = 3_000
const WHOLE_EVERY_MS = 5 * 60_000

interface Query {
  filter: Filter
  channel: number | null
}

/** Where a row stands in the list's order: its latest message, else its last change, and its id. */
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

// The tag: the first that fits, in the README's order. "Me" is a colleague
// named as the one signed in; another whose name is not given is the team.
function tagOf(row: WorkbenchSummary, username: string, words: WorkbenchInboxText): { tone: Tone; text: string } {
  if (row.state === 'ai') return { tone: 'ai', text: words.t_ai }
  const { assignee } = row
  if (assignee !== null) {
    if (assignee.name === username) return { tone: 'you', text: words.t_you }
    if (assignee.name) return { tone: 'other', text: words.t_who.replaceAll('{name}', assignee.name) }
    return { tone: 'other', text: words.t_team }
  }
  if (row.state === 'requested') return { tone: 'waiting', text: words.waiting }
  if (row.phone_touched || row.via === 'phone_app') return { tone: 'other', text: words.t_phone }
  return { tone: 'other', text: words.t_team }
}

function unique(rows: WorkbenchSummary[]): WorkbenchSummary[] {
  const seen = new Set<number>()
  return rows.filter((row) => {
    if (seen.has(row.id)) return false
    seen.add(row.id)
    return true
  })
}

function placeOf(row: WorkbenchSummary): Place {
  return { at: Date.parse(row.last_message_at ?? row.updated_at), id: row.id }
}

/** Whether `one` comes after `other` in the list: latest first, and at one moment the larger id first. */
function after(one: Place, other: Place): boolean {
  return one.at < other.at || (one.at === other.at && one.id < other.id)
}

/** The place of the last of `rows`, a page just read; `before` when it has none. */
function lastOf(rows: WorkbenchSummary[], before: Place | null): Place | null {
  const row = rows[rows.length - 1]
  return row === undefined ? before : placeOf(row)
}

// Whether a row belongs under the filter and the number, judged as the backend
// does: Waiting and With team by the state, Mine by the colleague's username.
function fits(row: WorkbenchSummary, { filter, channel }: Query, username: string): boolean {
  if (channel !== null && row.channel_id !== channel) return false
  if (filter === 'waiting') return row.state === 'requested'
  if (filter === 'team') return row.state === 'human'
  if (filter === 'mine') return row.assignee !== null && row.assignee.name === username
  return true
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
    const place = placeOf(row)
    if (shown.next !== null && shown.last !== null && after(place, shown.last)) continue
    const index = rows.findIndex((each) => after(placeOf(each), place))
    rows = index === -1 ? [...rows, row] : [...rows.slice(0, index), row, ...rows.slice(index)]
  }
  return rows === shown.rows ? shown : { ...shown, rows }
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
}) {
  const words = WORKBENCH_INBOX_TEXT[lang]
  // A new object for every pick and every retry, each read once.
  const [query, setQuery] = useState<Query>({ filter: 'all', channel: null })
  const [channels, setChannels] = useState<WorkbenchChannel[]>([])
  const [shown, setShown] = useState<Shown>({ kind: 'loading' })
  // The `read_at` of the first page first read: the rounds start from it.
  const [firstRead, setFirstRead] = useState<string | null>(null)
  const { filter, channel } = query
  // Which first page the list is on: an answer to another one, or one that
  // comes after the page has gone, is dropped.
  const asked = useRef(0)
  // Which page of Show more is wanted: one on its way when the list is read whole is dropped.
  const askedMore = useRef(0)
  // When the list was last read whole, a first page included, by performance.now().
  const wholeAt = useRef(0)
  // The requests and the conversations found gone, numbered as they come: an
  // answer asked for before a conversation was found gone may still give it.
  const turn = useRef(0)
  const goneAt = useRef(new Map<number, number>())
  // Show more, and the row to have its focus when it goes with the last page.
  const moreButton = useRef<HTMLButtonElement>(null)
  const nextFocus = useRef<number | null>(null)
  const list = useRef<HTMLElement>(null)
  // Read through refs, so that a new callback is not a new request, and the
  // rounds see the list as it is now.
  const lost = useRef(onLost)
  const connection = useRef(onConnection)
  const present = useRef({ shown, query, username, selected })

  useEffect(() => {
    lost.current = onLost
    connection.current = onConnection
    present.current = { shown, query, username, selected }
  })

  /** The conversation open, else the first row shown, else none: what the session is checked by. */
  function checkBy(): number | null {
    const { shown: now, selected: open } = present.current
    if (open !== null) return open
    return now.kind === 'ready' ? (now.rows[0]?.id ?? null) : null
  }

  /** The rows of an answer asked for at `began`, less those found gone since. */
  function stillThere(rows: WorkbenchSummary[], began: number): WorkbenchSummary[] {
    return rows.filter((row) => (goneAt.current.get(row.id) ?? 0) < began)
  }

  useEffect(() => {
    asked.current += 1
    const mine = asked.current
    turn.current += 1
    const began = turn.current
    readConversations({ view: VIEWS[query.filter], channel: query.channel, cursor: null }).then(
      (page) => {
        if (mine !== asked.current) return
        wholeAt.current = performance.now()
        feed.readAt = page.read_at
        setChannels(page.channels)
        setShown({
          kind: 'ready',
          rows: unique(stillThere(page.conversations, began)),
          next: page.next_page,
          more: 'idle',
          pages: 1,
          last: lastOf(page.conversations, null),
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
    // A reading whole that failed, to try again next round.
    let owed = false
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
      setShown((shown) =>
        shown.kind === 'ready' ? { ...shown, whole: true, more: shown.more === 'busy' ? 'idle' : shown.more } : shown,
      )
      const pages: WorkbenchConversations[] = []
      let cursor: string | null = null
      try {
        do {
          const page: WorkbenchConversations = await readConversations(
            { view: VIEWS[wanted.filter], channel: wanted.channel, cursor },
            waiting,
          )
          if (stopped || mine !== asked.current) return 'dropped'
          pages.push(page)
          cursor = page.next_page
        } while (cursor !== null && pages.length < before.pages)
      } catch (failure) {
        if (stopped || mine !== asked.current) return 'dropped'
        setShown((shown) => (shown.kind === 'ready' ? { ...shown, whole: false } : shown))
        return refused(failure)
      }
      const last = pages[pages.length - 1]
      const rows = unique(stillThere(pages.flatMap((page) => page.conversations), began))
      wholeAt.current = performance.now()
      setChannels(last.channels)
      setShown({
        kind: 'ready',
        rows,
        next: last.next_page,
        more: 'idle',
        pages: pages.length,
        last: pages.reduce<Place | null>((place, page) => lastOf(page.conversations, place), null),
        whole: false,
      })
      feed.tell({ summaries: rows, tooMany: false })
      return 'done'
    }

    async function round(): Promise<Outcome> {
      let changes: WorkbenchChanges
      turn.current += 1
      const began = turn.current
      const asked = feed.mark()
      try {
        changes = await readChanges(since, waiting)
      } catch (failure) {
        return stopped ? 'dropped' : refused(failure)
      }
      if (stopped) return 'dropped'
      const { read_at: readAt, conversations, too_many: tooMany, colleagues } = changes
      feed.readAt = readAt
      feed.tell({ summaries: conversations, tooMany, colleagues, asked })
      const { query: wanted, username: me } = present.current
      const given = stillThere(conversations, began)
      setShown((shown) => merged(shown, given, wanted, me))
      if (!tooMany) since = readAt
      if (!tooMany && !owed && performance.now() - wholeAt.current < WHOLE_EVERY_MS) return 'done'
      const outcome = await readWhole()
      if (outcome === null) return 'done'
      if (outcome === 'done') {
        owed = false
        if (tooMany) since = readAt
      } else if (outcome === 'failed') {
        owed = true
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
    }
  }, [firstRead, feed])

  useEffect(() => {
    const id = nextFocus.current
    if (id === null) return
    nextFocus.current = null
    list.current?.querySelector<HTMLElement>(`[data-conversation="${id}"]`)?.focus({ preventScroll: true })
  }, [shown])

  function reload(nextFilter: Filter, nextChannel: number | null) {
    setShown({ kind: 'loading' })
    setQuery({ filter: nextFilter, channel: nextChannel })
  }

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
    readConversations({ view: VIEWS[filter], channel, cursor }).then(
      (page) => {
        if (mine !== asked.current || wanted !== askedMore.current) return
        const come = stillThere(page.conversations, began)
        if (page.next_page === null && document.activeElement === moreButton.current) {
          const { shown: before } = present.current
          const held = before.kind === 'ready' ? before.rows : []
          const first = come.find((row) => !held.some((each) => each.id === row.id)) ?? held[held.length - 1]
          nextFocus.current = first?.id ?? null
        }
        setChannels(page.channels)
        setShown((now) =>
          now.kind === 'ready'
            ? {
                ...now,
                rows: unique([...now.rows, ...come]),
                next: page.next_page,
                more: 'idle',
                pages: now.pages + 1,
                last: lastOf(page.conversations, now.last),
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
        shown={channels.some((each) => each.assignment_enabled)}
        feed={feed}
        hooks={presence}
        checkBy={checkBy}
        onLost={onLost}
      />
      <div className="wb-filters">
        <div className="wb-tabs" role="group" aria-label={t.inbox}>
          {FILTERS.map((each) => (
            <button key={each} type="button" aria-pressed={each === filter} onClick={() => reload(each, channel)}>
              {words[each]}
            </button>
          ))}
        </div>
        {channels.length > 1 && (
          <div className="wb-numbers">
            <select
              aria-label={words.numbers}
              value={channel === null ? '' : String(channel)}
              onChange={(event) => reload(filter, event.target.value === '' ? null : Number(event.target.value))}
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
        )}
      </div>
      {shown.kind === 'loading' && (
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
          <button type="button" className="wb-secondary" onClick={() => reload(filter, channel)}>
            {t.retry}
          </button>
        </div>
      )}
      {shown.kind === 'ready' && shown.rows.length === 0 && (
        <div className="wb-blank">
          <h2>{filter === 'waiting' ? words.empty_f : words.empty_h}</h2>
          <p>{filter === 'waiting' ? words.empty_f_sub : words.empty_sub}</p>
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
  const tag = tagOf(row, username, words)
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
          {row.group?.name && <span className="wb-meta">{row.group.name}</span>}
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
