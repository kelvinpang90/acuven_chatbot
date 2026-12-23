import { useEffect, useId, useRef, useState, type KeyboardEvent, type MouseEvent, type SyntheticEvent } from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT, type WorkbenchAssignText } from '../i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT } from '../i18n/workbenchInbox'
import { ANSWER_WAIT_MS, readTeam, type WorkbenchMember, type WorkbenchSummary } from '../workbenchApi'
import type { Moved } from './WorkbenchReply'

// Transferring a chat to a colleague, and a supervisor assigning one
// (CHAT-TASK-116), after the boards transfer-desktop, transfer-desktop-zh,
// transfer-phone, transfer-loading, transfer-failed, transfer-nobody-phone,
// transfer-refused, transfer-done, assign-supervisor and assign-actions-phone,
// and the README's rules for the assignment. Sending to a group, and the
// dialog's two tabs, are CHAT-TASK-117's.
//
// The browser's own modal dialog, so the focus stays in it; Esc, the close
// button and Cancel close it, save while what was chosen is on its way, when
// nothing does. In the middle of the page from 1000 pixels, against the bottom
// edge narrower. On opening, the team is read, every time: a skeleton
// meanwhile; not read, team_bad, bad_sub and Try again; a 401 or 403
// password_change_required is the page's (`onLost`). An answer that comes once
// the dialog has closed is dropped.
//
// The colleagues online first, the rest in the order the team gives them; an
// agent's has not themselves, a supervisor's has, written as `me`; whoever has
// the chat now is not listed, nor one refused as gone while the dialog is open.
// Each with online or away, how many chats they have and their groups, and
// Acuven's own staff marked so. None to choose, no_people. Until one is chosen
// the main button is off; one away chosen, away_warn under the list, and it
// goes all the same. Pressed, the desk sends it once (WorkbenchReply.tsx), the
// main button off and saying Transferring or Assigning meanwhile; refused, the
// dialog says why, in red, above the list: target_gone and move_lost read the
// team again, the choice cleared; not_moved leaves it to press again. Moved, or
// no longer one's own to move, the chat closes the dialog (WorkbenchChat.tsx).

/** Whether the header has Transfer (an agent's own chat) or Assign (a supervisor's, any): assigning, either way. */
export function canMove(summary: WorkbenchSummary, username: string, supervisor: boolean): boolean {
  if (!summary.assigning) return false
  return supervisor || summary.assignee?.name === username
}

/** The colleagues to choose from, as the comment at the top says. */
function choices(
  members: WorkbenchMember[],
  summary: WorkbenchSummary,
  username: string,
  supervisor: boolean,
  left: number[],
): WorkbenchMember[] {
  const holder = summary.assignee
  const listed = members.filter(
    (member) =>
      !left.includes(member.id) &&
      (supervisor || member.username !== username) &&
      !(holder !== null && (member.id === holder.id || member.username === holder.name)),
  )
  return [...listed.filter((member) => member.presence === 'online'), ...listed.filter((member) => member.presence !== 'online')]
}

/** Under the name: how many chats, and the groups, each named one after another. */
function aboutOf(member: WorkbenchMember, lang: WorkbenchLang, words: WorkbenchAssignText): string {
  const { in_hand: count } = member
  const hand = count === 0 ? words.hand_0 : count === 1 ? words.hand_1 : words.hand_n.replaceAll('{n}', String(count))
  const groups = member.groups.flatMap((group) => (group.name ? [group.name] : []))
  if (groups.length === 0) return hand
  return `${hand} · ${groups.join(lang === 'zh' ? '、' : ', ')}`
}

type Team = { kind: 'loading' } | { kind: 'failed' } | { kind: 'ready'; members: WorkbenchMember[] }

type Refused = { kind: 'target_gone' | 'move_lost'; name: string } | { kind: 'not_moved' }

export default function WorkbenchTransfer({
  summary,
  username,
  supervisor,
  busy,
  lang,
  t,
  onMove,
  onClose,
  onLost,
}: {
  /** The conversation as the chat keeps it now. */
  summary: WorkbenchSummary
  username: string
  supervisor: boolean
  /** What was chosen is on its way: the desk's `moving`. */
  busy: boolean
  lang: WorkbenchLang
  t: WorkbenchText
  /** Send it to the colleague chosen; null when nothing went, something being on its way. */
  onMove: (member: WorkbenchMember) => Promise<Moved | null> | null
  onClose: () => void
  /** True when the page has taken the failure to read the team in hand. */
  onLost: (failure: unknown) => boolean
}) {
  const words = WORKBENCH_ASSIGN_TEXT[lang]
  const inbox = WORKBENCH_INBOX_TEXT[lang]
  const dialog = useRef<HTMLDialogElement>(null)
  const lostRef = useRef(onLost)
  // Set at once on pressing, before `busy` is drawn: nothing closes it meanwhile.
  const sending = useRef(false)
  const mounted = useRef(true)
  const [attempt, setAttempt] = useState(0)
  const [team, setTeam] = useState<Team>({ kind: 'loading' })
  const [picked, setPicked] = useState<number | null>(null)
  // Refused as gone while the dialog is open: not listed again.
  const [left, setLeft] = useState<number[]>([])
  const [refused, setRefused] = useState<Refused | null>(null)
  const title = useId()
  const group = useId()
  const held = busy

  useEffect(() => {
    lostRef.current = onLost
  })

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  useEffect(() => {
    const shown = dialog.current
    if (shown && !shown.open) shown.showModal()
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    readTeam({ signal: controller.signal, wait: ANSWER_WAIT_MS }).then(
      (members) => {
        if (!controller.signal.aborted) setTeam({ kind: 'ready', members })
      },
      (failure: unknown) => {
        if (!controller.signal.aborted && !lostRef.current(failure)) setTeam({ kind: 'failed' })
      },
    )
    return () => controller.abort()
  }, [attempt])

  function readAgain() {
    setTeam({ kind: 'loading' })
    setAttempt((count) => count + 1)
  }

  function close() {
    if (!busy && !sending.current) onClose()
  }

  // Esc, or the browser closing it by itself, while it is on its way: it stays.
  function cancelled(event: SyntheticEvent<HTMLDialogElement>) {
    if (busy || sending.current) event.preventDefault()
  }

  function keyDown(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.key === 'Escape' && (busy || sending.current)) event.preventDefault()
  }

  function closed() {
    const shown = dialog.current
    if ((busy || sending.current) && shown && mounted.current) shown.showModal()
    else onClose()
  }

  const members = team.kind === 'ready' ? choices(team.members, summary, username, supervisor, left) : []
  const chosen = members.find((member) => member.id === picked)

  function submit() {
    if (chosen === undefined || busy || sending.current) return
    const asking = onMove(chosen)
    if (asking === null) return
    sending.current = true
    setRefused(null)
    asking.then((result) => {
      sending.current = false
      if (!mounted.current || result === null || result.moved) return
      if (result.why === 'target_gone') {
        setRefused({ kind: 'target_gone', name: chosen.username })
        setLeft((now) => [...now, chosen.id])
      } else if (result.why === 'move_lost') {
        setRefused({ kind: 'move_lost', name: result.name })
      } else if (result.why === 'not_moved') {
        setRefused({ kind: 'not_moved' })
        return
      } else {
        return
      }
      setPicked(null)
      readAgain()
    })
  }

  const verb = supervisor ? (held ? words.assigning : words.assign) : held ? words.moving : words.transfer
  return (
    <dialog
      ref={dialog}
      className="wb-menu wb-transfer"
      aria-labelledby={title}
      onCancel={cancelled}
      onClose={closed}
      onKeyDown={keyDown}
    >
      <div className="wb-sheet">
        <div className="wb-sheet-head">
          <h2 id={title} className="wb-sheet-title">
            {supervisor ? words.assign_h : words.transfer_h}
          </h2>
          <button
            type="button"
            className="wb-close"
            aria-label={inbox.close}
            title={inbox.close}
            aria-disabled={held}
            onClick={close}
          >
            <Cross />
          </button>
        </div>
        {refused && (
          <div className="wb-notice wb-notice-err" role="alert">
            {refused.kind === 'not_moved' ? words.not_moved : words[refused.kind].replaceAll('{name}', refused.name)}
          </div>
        )}
        {team.kind === 'loading' && (
          <div className="wb-picks" aria-busy="true">
            {[0, 1, 2].map((index) => (
              <div key={index} className="wb-pick">
                <span className="wb-bone" style={{ width: 18, height: 18, borderRadius: '50%' }} />
                <span className="wb-pick-who">
                  <span className="wb-bone" style={{ display: 'block', width: 96, height: 15 }} />
                  <span className="wb-bone" style={{ display: 'block', width: 150, height: 11, marginTop: 7 }} />
                </span>
              </div>
            ))}
          </div>
        )}
        {team.kind === 'failed' && (
          <div className="wb-blank">
            <h2>{words.team_bad}</h2>
            <p>{inbox.bad_sub}</p>
            <button type="button" className="wb-secondary" onClick={readAgain}>
              {t.retry}
            </button>
          </div>
        )}
        {team.kind === 'ready' && members.length === 0 && (
          <div className="wb-blank">
            <h2>{words.no_people}</h2>
          </div>
        )}
        {members.length > 0 && (
          <fieldset className="wb-picks" aria-labelledby={title}>
            {members.map((member) => {
              const on = member === chosen
              const online = member.presence === 'online'
              return (
                <label key={member.id} className={on ? 'wb-pick wb-pick-on' : 'wb-pick'}>
                  <input
                    type="radio"
                    name={group}
                    checked={on}
                    onChange={() => {
                      if (!held) setPicked(member.id)
                    }}
                  />
                  <span className="wb-pick-who">
                    <b className="wb-pick-name">
                      <span>{member.username === username ? words.me.replaceAll('{name}', username) : member.username}</span>
                      {member.platform_staff && <span className="wb-staff">Acuven</span>}
                    </b>
                    <small className="wb-pick-about">{aboutOf(member, lang, words)}</small>
                  </span>
                  <span className="wb-pick-is">
                    <span className={online ? 'wb-presence-dot wb-presence-dot-on' : 'wb-presence-dot'} />
                    {online ? words.online : words.away}
                  </span>
                </label>
              )
            })}
          </fieldset>
        )}
        {chosen && chosen.presence !== 'online' && (
          <div className="wb-notice wb-notice-warn" role="status">
            {words.away_warn.replaceAll('{name}', chosen.username)}
          </div>
        )}
        <div className="wb-ends">
          <button type="button" className="wb-secondary" aria-disabled={held} onClick={close}>
            {t.cancel}
          </button>
          {/* Not `disabled`, which would take the focus from whoever pressed it. */}
          <button type="button" className="wb-send" aria-disabled={held || chosen === undefined} onClick={submit}>
            {verb}
          </button>
        </div>
      </div>
    </dialog>
  )
}

/**
 * More actions, narrower than 1000 pixels (assign-actions-phone): Transfer or
 * Assign, and Hand back to AI when it may, against the bottom edge. The
 * browser's own modal dialog; the close button, Esc and a click outside close
 * it. Pressing either closes it, and the chat goes on from there.
 */
export function MoreActions({
  number,
  lang,
  supervisor,
  handable,
  handing,
  onMove,
  onHandBack,
  onClose,
}: {
  /** The customer's, as the chat's header writes it. */
  number: string
  lang: WorkbenchLang
  supervisor: boolean
  handable: boolean
  handing: boolean
  onMove: () => void
  onHandBack: () => void
  onClose: () => void
}) {
  const words = WORKBENCH_ASSIGN_TEXT[lang]
  const inbox = WORKBENCH_INBOX_TEXT[lang]
  const dialog = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const shown = dialog.current
    if (shown && !shown.open) shown.showModal()
  }, [])

  // The sheet fills the dialog: a click on the dialog itself is on its backdrop.
  function outside(event: MouseEvent<HTMLDialogElement>) {
    if (event.target === event.currentTarget) onClose()
  }

  return (
    <dialog ref={dialog} className="wb-menu wb-acts" aria-label={words.acts} onClose={onClose} onClick={outside}>
      <div className="wb-sheet">
        <div className="wb-sheet-head">
          <h2 className="wb-sheet-title">{number}</h2>
          <button type="button" className="wb-close" aria-label={inbox.close} title={inbox.close} onClick={onClose}>
            <Cross />
          </button>
        </div>
        <button type="button" className="wb-secondary" aria-haspopup="dialog" onClick={onMove}>
          {supervisor ? words.assign : words.transfer}
        </button>
        {handable && (
          // Not `disabled`, which would take the focus from whoever pressed it.
          <button
            type="button"
            className="wb-secondary"
            aria-disabled={handing}
            onClick={() => {
              if (!handing) onHandBack()
            }}
          >
            {handing ? inbox.handing : inbox.handback}
          </button>
        )}
      </div>
    </dialog>
  )
}

export function Dots() {
  return (
    <svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="currentColor">
      <circle cx="5" cy="12" r="2" />
      <circle cx="12" cy="12" r="2" />
      <circle cx="19" cy="12" r="2" />
    </svg>
  )
}

function Cross() {
  return (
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
  )
}
