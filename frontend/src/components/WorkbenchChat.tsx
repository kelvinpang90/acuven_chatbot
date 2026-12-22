import { Fragment, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { ApiError } from '../api'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_INBOX_TEXT, type WorkbenchInboxText } from '../i18n/workbenchInbox'
import {
  clockTime,
  dayOf,
  isToday,
  phoneNumber,
  readConversation,
  sameDay,
  type WorkbenchMessage,
  type WorkbenchSummary,
} from '../workbenchApi'

// One conversation, opened from the list (CHAT-TASK-107), after the boards
// inbox-desktop, inbox-loading, chat-phone, chat-ai, chat-waiting, chat-other,
// chat-phone-app, chat-failed and chat-gone, and the rules in
// docs/design/workbench/README.md: the header says whose number and who has it
// now, and the messages follow, oldest first. Replying, handing back, the
// assignment records and following changes are later tasks'.
//
// The page mounts one of these for each conversation opened, so an answer for
// the one before never lands here; nor does one that comes once this has gone.
// Every read is the person's own -- opening, trying again, paging back -- so
// none carries `background` (D-32).
//
// It opens scrolled to the bottom. Earlier messages are read on asking, put
// before the ones shown, and the place being read stays where it is on the
// screen. A 404, on opening or paging back, is "no longer yours to see", and
// the page takes the row out of the list. A refusal because the session ended
// or wants a new password is the page's (`onLost`); anything else on opening is
// "couldn't open", with a retry, and on paging back leaves the button to try again.

type Shown =
  | { kind: 'loading' }
  | { kind: 'failed' }
  | { kind: 'gone' }
  | {
      kind: 'ready'
      summary: WorkbenchSummary
      messages: WorkbenchMessage[]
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

/** A moment put in a sentence: the time today, else the day before it. */
function momentIn(moment: Date, lang: WorkbenchLang): string {
  const time = clockTime(moment, lang)
  if (isToday(moment)) return time
  return lang === 'zh' ? `${dayOf(moment, lang)} ${time}` : `${dayOf(moment, lang)}, ${time}`
}

/** Where a day's messages start: `Today`, `Wednesday, Dec 16`, `12月16日 星期三`. */
function dayHeading(moment: Date, lang: WorkbenchLang, words: WorkbenchInboxText): string {
  if (isToday(moment)) return words.today
  const weekday = WEEKDAYS[lang][moment.getDay()]
  return lang === 'zh' ? `${dayOf(moment, lang)} ${weekday}` : `${weekday}, ${dayOf(moment, lang)}`
}

// Who has it, by the README's table: the first that fits, as the list's tag.
function handling(summary: WorkbenchSummary, username: string, lang: WorkbenchLang, words: WorkbenchInboxText): string {
  if (summary.state === 'ai') return words.s_ai
  const { assignee } = summary
  if (assignee !== null) {
    if (assignee.name === username) return words.s_you
    if (assignee.name) return words.s_who.replaceAll('{name}', assignee.name)
    return words.t_team
  }
  if (summary.state === 'requested') {
    return summary.since === null ? words.waiting : words.s_wait.replaceAll('{time}', momentIn(new Date(summary.since), lang))
  }
  if (summary.phone_touched || summary.via === 'phone_app') return words.t_phone
  return words.t_team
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

/** Each message once, smallest id first. */
function inOrder(messages: WorkbenchMessage[]): WorkbenchMessage[] {
  return [...new Map(messages.map((message) => [message.id, message])).values()].sort((one, other) => one.id - other.id)
}

function isGone(failure: unknown): boolean {
  return failure instanceof ApiError && failure.status === 404
}

export default function WorkbenchChat({
  id,
  lang,
  t,
  username,
  onBack,
  onGone,
  onLost,
}: {
  id: number
  lang: WorkbenchLang
  t: WorkbenchText
  username: string
  /** Below 1000 pixels, where the chat covers the list: back to it. */
  onBack?: () => void
  /** The conversation answered 404: no longer the viewer's to see. */
  onGone: (id: number) => void
  /** True when the page has taken the failure in hand and is moving on; the chat then does nothing. */
  onLost: (failure: unknown) => boolean
}) {
  const words = WORKBENCH_INBOX_TEXT[lang]
  // One more for every retry, each read once.
  const [attempt, setAttempt] = useState(0)
  const [shown, setShown] = useState<Shown>({ kind: 'loading' })
  // Which read the chat is on: an answer to another one, or one that comes
  // after the chat has gone, is dropped.
  const asked = useRef(0)
  // Read through refs, so that a new callback is not a new request.
  const lost = useRef(onLost)
  const gone = useRef(onGone)
  const thread = useRef<HTMLDivElement>(null)
  const back = useRef<HTMLButtonElement>(null)
  // How far from the bottom to scroll the messages once drawn: none on
  // opening, and after an earlier page as far as before it came.
  const fromBottom = useRef<number | null>(null)
  const title = useId()

  useEffect(() => {
    lost.current = onLost
    gone.current = onGone
  })

  // Covering the list, the chat takes the focus from the row that opened it.
  useEffect(() => {
    back.current?.focus()
  }, [])

  useEffect(() => {
    asked.current += 1
    const mine = asked.current
    readConversation(id, null).then(
      (detail) => {
        if (mine !== asked.current) return
        fromBottom.current = 0
        setShown({
          kind: 'ready',
          summary: detail.summary,
          messages: inOrder(detail.messages),
          hasOlder: detail.has_older,
          older: 'idle',
        })
      },
      (failure: unknown) => {
        if (mine !== asked.current) return
        refused(failure, () => setShown({ kind: 'failed' }))
      },
    )
    return () => {
      asked.current += 1
    }
  }, [id, attempt])

  useLayoutEffect(() => {
    const area = thread.current
    const wanted = fromBottom.current
    if (area === null || wanted === null) return
    fromBottom.current = null
    area.scrollTop = area.scrollHeight - area.clientHeight - wanted
  }, [shown])

  function refused(failure: unknown, otherwise: () => void) {
    if (lost.current(failure)) return
    if (isGone(failure)) {
      setShown({ kind: 'gone' })
      gone.current(id)
      return
    }
    otherwise()
  }

  // What is being read stays where it is, whatever comes above it.
  function keepPlace() {
    const area = thread.current
    if (area !== null) fromBottom.current = area.scrollHeight - area.clientHeight - area.scrollTop
  }

  function retry() {
    setShown({ kind: 'loading' })
    setAttempt((count) => count + 1)
  }

  function showOlder() {
    if (shown.kind !== 'ready' || !shown.hasOlder || shown.older === 'busy') return
    const first = shown.messages[0]
    if (first === undefined) return
    const mine = asked.current
    setShown({ ...shown, older: 'busy' })
    // Only the messages and whether there are more: the rest of a page further back is not the conversation's now.
    readConversation(id, first.id).then(
      (page) => {
        if (mine !== asked.current) return
        keepPlace()
        setShown((now) =>
          now.kind === 'ready'
            ? { ...now, messages: inOrder([...page.messages, ...now.messages]), hasOlder: page.has_older, older: 'idle' }
            : now,
        )
      },
      (failure: unknown) => {
        if (mine !== asked.current) return
        refused(failure, () => {
          keepPlace()
          setShown((now) => (now.kind === 'ready' ? { ...now, older: 'failed' } : now))
        })
      },
    )
  }

  const ready = shown.kind === 'ready' ? shown : null
  return (
    <section className="wb-conversation">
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
          {shown.kind === 'loading' && <span className="wb-bone" style={{ width: 190, height: 20 }} />}
          {ready && (
            <div className="wb-chat-heads">
              <h1 id={title}>{phoneNumber(ready.summary.customer_ref)}</h1>
              <p>{handling(ready.summary, username, lang, words)}</p>
            </div>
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
        <div className="wb-blank wb-grid">
          <h2>{words.gone_h}</h2>
          <p>{words.gone_sub}</p>
        </div>
      )}
      {ready && (
        <div ref={thread} className="wb-thread wb-grid" tabIndex={0} role="region" aria-labelledby={title}>
          {ready.hasOlder && ready.messages.length > 0 && (
            <div className="wb-more">
              <button type="button" className="wb-secondary" disabled={ready.older === 'busy'} onClick={showOlder}>
                {words.older}
              </button>
              {ready.older === 'failed' && <p>{words.bad_sub}</p>}
            </div>
          )}
          {ready.messages.map((message, index) => {
            const moment = new Date(message.created_at)
            const previous = ready.messages[index - 1]
            const newDay = previous === undefined || !sameDay(new Date(previous.created_at), moment)
            return (
              <Fragment key={message.id}>
                {newDay && <span className="wb-day">{dayHeading(moment, lang, words)}</span>}
                <Message message={message} moment={moment} lang={lang} username={username} words={words} />
              </Fragment>
            )
          })}
        </div>
      )}
    </section>
  )
}

// The text as it was written: line breaks kept, and nothing in it read as
// markup, a link or a format.
function Message({
  message,
  moment,
  lang,
  username,
  words,
}: {
  message: WorkbenchMessage
  moment: Date
  lang: WorkbenchLang
  username: string
  words: WorkbenchInboxText
}) {
  const { side, who } = authorOf(message, username, words)
  return (
    <div className={`wb-msg wb-msg-${side}`}>
      <div className="wb-bubble">{message.body}</div>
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
