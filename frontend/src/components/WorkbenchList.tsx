import { useEffect, useRef, useState } from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_INBOX_TEXT, type WorkbenchInboxText } from '../i18n/workbenchInbox'
import {
  readConversations,
  type WorkbenchChannel,
  type WorkbenchSummary,
  type WorkbenchView,
} from '../workbenchApi'

// The list of conversations (CHAT-TASK-106), after the boards inbox-none,
// inbox-empty, inbox-loading, inbox-failed, inbox-phone, inbox-phone-zh and
// inbox-filter-empty-phone, and the rules in docs/design/workbench/README.md.
// A row only shows, for now: opening one is CHAT-TASK-107's.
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
// A request refused because the session ended or wants a new password is the
// page's to handle (`onLost`); anything else is "couldn't load".

type Filter = 'all' | 'waiting' | 'team' | 'mine'

const FILTERS: Filter[] = ['all', 'waiting', 'team', 'mine']

const VIEWS: Record<Filter, WorkbenchView> = { all: 'all', waiting: 'requested', team: 'human', mine: 'mine' }

interface Query {
  filter: Filter
  channel: number | null
}

type Shown =
  | { kind: 'loading' }
  | { kind: 'failed' }
  | { kind: 'ready'; rows: WorkbenchSummary[]; next: string | null; more: 'idle' | 'busy' | 'failed' }

type Tone = 'ai' | 'you' | 'waiting' | 'other'

const SKELETON = [150, 132, 160, 140, 150]

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** A number all of digits gets its `+`; anything else, a customer's hidden one say, is shown as it is. */
function phoneNumber(text: string): string {
  return /^\d+$/.test(text) ? `+${text}` : text
}

function twoDigits(value: number): string {
  return String(value).padStart(2, '0')
}

/** In the browser's time zone, twelve hours: `2:05 pm`, `下午 2:05`. */
function clockTime(moment: Date, lang: WorkbenchLang): string {
  const hours = moment.getHours()
  const time = `${hours % 12 || 12}:${twoDigits(moment.getMinutes())}`
  if (lang === 'zh') return `${hours < 12 ? '上午' : '下午'} ${time}`
  return `${time} ${hours < 12 ? 'am' : 'pm'}`
}

/** `Dec 16`, `12月16日`. */
function dayOf(moment: Date, lang: WorkbenchLang): string {
  if (lang === 'zh') return `${moment.getMonth() + 1}月${moment.getDate()}日`
  return `${MONTHS[moment.getMonth()]} ${moment.getDate()}`
}

function isToday(moment: Date): boolean {
  const now = new Date()
  return (
    moment.getFullYear() === now.getFullYear() &&
    moment.getMonth() === now.getMonth() &&
    moment.getDate() === now.getDate()
  )
}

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

export default function WorkbenchList({
  lang,
  t,
  username,
  onLost,
}: {
  lang: WorkbenchLang
  t: WorkbenchText
  username: string
  /** True when the page has taken the failure in hand and is moving on; the list then does nothing. */
  onLost: (failure: unknown) => boolean
}) {
  const words = WORKBENCH_INBOX_TEXT[lang]
  // A new object for every pick and every retry, each read once.
  const [query, setQuery] = useState<Query>({ filter: 'all', channel: null })
  const [channels, setChannels] = useState<WorkbenchChannel[]>([])
  const [shown, setShown] = useState<Shown>({ kind: 'loading' })
  const { filter, channel } = query
  // Which first page the list is on: an answer to another one, or one that
  // comes after the page has gone, is dropped.
  const asked = useRef(0)
  // Read through a ref, so that a new callback is not a new request.
  const lost = useRef(onLost)

  useEffect(() => {
    lost.current = onLost
  })

  useEffect(() => {
    asked.current += 1
    const mine = asked.current
    readConversations({ view: VIEWS[query.filter], channel: query.channel, cursor: null }).then(
      (page) => {
        if (mine !== asked.current) return
        setChannels(page.channels)
        setShown({ kind: 'ready', rows: unique(page.conversations), next: page.next_page, more: 'idle' })
      },
      (failure: unknown) => {
        if (mine !== asked.current || lost.current(failure)) return
        setShown({ kind: 'failed' })
      },
    )
    return () => {
      asked.current += 1
    }
  }, [query])

  function reload(nextFilter: Filter, nextChannel: number | null) {
    setShown({ kind: 'loading' })
    setQuery({ filter: nextFilter, channel: nextChannel })
  }

  function showMore() {
    if (shown.kind !== 'ready' || shown.next === null || shown.more === 'busy') return
    const mine = asked.current
    const before = shown
    setShown({ ...before, more: 'busy' })
    readConversations({ view: VIEWS[filter], channel, cursor: before.next }).then(
      (page) => {
        if (mine !== asked.current) return
        setChannels(page.channels)
        const rows = unique([...before.rows, ...page.conversations])
        setShown({ kind: 'ready', rows, next: page.next_page, more: 'idle' })
      },
      (failure: unknown) => {
        if (mine !== asked.current || lost.current(failure)) return
        setShown({ ...before, more: 'failed' })
      },
    )
  }

  return (
    <main className="wb-list">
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
              <Row key={row.id} row={row} lang={lang} username={username} words={words} />
            ))}
          </ul>
          {shown.next !== null && (
            <div className="wb-more">
              <button type="button" className="wb-secondary" disabled={shown.more === 'busy'} onClick={showMore}>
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

function Row({
  row,
  lang,
  username,
  words,
}: {
  row: WorkbenchSummary
  lang: WorkbenchLang
  username: string
  words: WorkbenchInboxText
}) {
  // The order the list comes in: the latest message, else the last change.
  const at = row.last_message_at ?? row.updated_at
  const moment = new Date(at)
  const tag = tagOf(row, username, words)
  return (
    <li className="wb-row">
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
