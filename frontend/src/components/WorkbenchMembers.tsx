import { useEffect, useRef, useState, type RefObject } from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT } from '../i18n/workbenchInbox'
import { WORKBENCH_SETTINGS_TEXT } from '../i18n/workbenchSettings'
import {
  ANSWER_WAIT_MS,
  MEMBER_NOT_FOUND,
  NOT_FOUND,
  readGroups,
  readTeam,
  setMembers,
  type Waiting,
  type WorkbenchGroup,
  type WorkbenchMember,
} from '../workbenchApi'
import type { SettingsChange } from './WorkbenchSettings'

// Who is in a group (CHAT-TASK-123), after the boards groups-people and
// groups-people-phone, and transfer-loading and transfer-failed while read: the
// inside of the group's dialog, which WorkbenchGroups.tsx opens from the card's
// People, and by itself once a group is created, and closes.
//
// Read each time the dialog opens, the groups and the team together, shown
// only once both are in: the bones meanwhile; either not read, or no answer
// within 15 seconds, team_bad, bad_sub and Try again, which reads both; a 401
// or 403 password_change_required is the page's (`onLost`). An answer that
// comes once the dialog has closed is dropped. The group no longer there, as
// read: `onGone`.
//
// The list: everyone the team gives, the accounts on, and the group's members
// the team does not give, enabled or not, the two being read at moments apart,
// written g_off_acc; by username. The one signed in, told by username, is
// written `me`; Acuven's own staff are marked so, those the team does not give
// not, the groups not saying. Those in the group now are ticked; one written
// g_off_acc can be taken out, and ticked again until it is saved. None ticked
// may be saved too.
//
// Save sends all those ticked, whole, the same as read included; whatever
// someone else changed meanwhile is overwritten, as the design accepts. Done,
// the group answered takes its card's place (`onSaved`). Refused as
// member_not_found, g_mem_gone, and both read again, the dialog held
// meanwhile: those still listed keep their ticks, those gone go, those new are
// ticked as they are in the group now, and the group no longer there is
// `onGone`; not read, the list and the ticks stay as they are. Refused as
// not_found, `onGone`. Anything else, not_kept, the ticks kept to save again.

/** One to tick: `off` when the team does not give them. */
interface Person {
  id: number
  username: string
  staff: boolean
  off: boolean
}

interface Listed {
  people: Person[]
  // Those in the group as read.
  inGroup: number[]
}

type Read = { kind: 'loading' } | { kind: 'failed' } | { kind: 'ready'; people: Person[]; ticked: number[] }

function byUsername(one: Person, other: Person): number {
  const a = one.username.toLowerCase()
  const b = other.username.toLowerCase()
  if (a !== b) return a < b ? -1 : 1
  return one.username < other.username ? -1 : one.username > other.username ? 1 : 0
}

function peopleOf(team: WorkbenchMember[], group: WorkbenchGroup): Person[] {
  const people: Person[] = team.map((member) => ({
    id: member.id,
    username: member.username,
    staff: member.platform_staff,
    off: false,
  }))
  for (const member of group.members) {
    if (!team.some((each) => each.id === member.id)) {
      people.push({ id: member.id, username: member.username, staff: false, off: true })
    }
  }
  return people.sort(byUsername)
}

/** The list for the group `id`, as read now; null when the group is no longer there. */
async function readList(id: number, waiting: Waiting): Promise<Listed | null> {
  const [groups, team] = await Promise.all([readGroups(waiting), readTeam(waiting)])
  const group = groups.find((each) => each.id === id)
  if (group === undefined) return null
  return { people: peopleOf(team, group), inGroup: group.members.map((member) => member.id) }
}

export default function WorkbenchMembers({
  lang,
  t,
  group,
  username,
  change,
  sending,
  onLost,
  onSaved,
  onGone,
  onClose,
}: {
  lang: WorkbenchLang
  t: WorkbenchText
  /** The group as its card has it. */
  group: WorkbenchGroup
  /** Who is signed in; null when not known. */
  username: string | null
  change: SettingsChange
  /** The group's dialog's: set while what was saved is on its way, so nothing closes it. */
  sending: RefObject<boolean>
  onLost: (failure: unknown) => boolean
  onSaved: (group: WorkbenchGroup) => void
  /** The group is no longer there. */
  onGone: () => void
  onClose: () => void
}) {
  const words = WORKBENCH_SETTINGS_TEXT[lang]
  const assign = WORKBENCH_ASSIGN_TEXT[lang]
  const inbox = WORKBENCH_INBOX_TEXT[lang]
  const { busy } = change
  const lostRef = useRef(onLost)
  const goneRef = useRef(onGone)
  const mounted = useRef(true)
  const [attempt, setAttempt] = useState(0)
  const [read, setRead] = useState<Read>({ kind: 'loading' })
  const [said, setSaid] = useState<'none' | 'mem_gone' | 'not_kept'>('none')
  const id = group.id

  useEffect(() => {
    lostRef.current = onLost
    goneRef.current = onGone
  })

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    readList(id, { signal: controller.signal, wait: ANSWER_WAIT_MS }).then(
      (listed) => {
        if (controller.signal.aborted) return
        if (listed === null) goneRef.current()
        else setRead({ kind: 'ready', people: listed.people, ticked: listed.inGroup })
      },
      (failure: unknown) => {
        if (!controller.signal.aborted && !lostRef.current(failure)) setRead({ kind: 'failed' })
      },
    )
    return () => controller.abort()
  }, [attempt, id])

  function readAgain() {
    setRead({ kind: 'loading' })
    setAttempt((count) => count + 1)
  }

  function tick(person: number) {
    if (busy || sending.current) return
    setRead((now) =>
      now.kind === 'ready'
        ? {
            ...now,
            ticked: now.ticked.includes(person) ? now.ticked.filter((each) => each !== person) : [...now.ticked, person],
          }
        : now,
    )
  }

  function submit() {
    if (busy || sending.current || read.kind !== 'ready') return
    const ids = read.people.filter((person) => read.ticked.includes(person.id)).map((person) => person.id)
    change.run(async () => {
      sending.current = true
      try {
        setSaid('none')
        const outcome = await change.send((token) => setMembers(token, id, ids))
        if (outcome.kind === 'moved') return
        if (outcome.kind === 'done') {
          sending.current = false
          onSaved(outcome.value)
          return
        }
        const { status, code } = outcome
        if (status === 404 && code === NOT_FOUND) {
          onGone()
          return
        }
        if (status !== 404 || code !== MEMBER_NOT_FOUND) {
          setSaid('not_kept')
          return
        }
        setSaid('mem_gone')
        let fresh: Listed | null
        try {
          fresh = await readList(id, { wait: ANSWER_WAIT_MS })
        } catch (failure) {
          if (mounted.current && change.here()) change.lost(failure)
          return
        }
        if (!mounted.current || !change.here()) return
        if (fresh === null) {
          onGone()
          return
        }
        const { people, inGroup } = fresh
        setRead((now) => {
          if (now.kind !== 'ready') return now
          const ticked = people
            .filter((person) =>
              now.people.some((each) => each.id === person.id) ? now.ticked.includes(person.id) : inGroup.includes(person.id),
            )
            .map((person) => person.id)
          return { kind: 'ready', people, ticked }
        })
      } finally {
        sending.current = false
      }
    })
  }

  return (
    <>
      {said !== 'none' && (
        <div className="wb-notice wb-notice-err" role="alert">
          {said === 'mem_gone' ? words.g_mem_gone : words.not_kept}
        </div>
      )}
      {read.kind === 'loading' && (
        <div className="wb-picks" aria-busy="true">
          {[0, 1, 2].map((index) => (
            <div key={index} className="wb-pick">
              <span className="wb-bone" style={{ width: 18, height: 18, borderRadius: 4 }} />
              <span className="wb-pick-who">
                <span className="wb-bone" style={{ display: 'block', width: 120, height: 15 }} />
              </span>
            </div>
          ))}
        </div>
      )}
      {read.kind === 'failed' && (
        <div className="wb-blank">
          <h2>{assign.team_bad}</h2>
          <p>{inbox.bad_sub}</p>
          <button type="button" className="wb-secondary" onClick={readAgain}>
            {t.retry}
          </button>
        </div>
      )}
      {read.kind === 'ready' && (
        <>
          <fieldset className="wb-picks" disabled={busy}>
            {read.people.map((person) => {
              const on = read.ticked.includes(person.id)
              return (
                <label key={person.id} className={on ? 'wb-pick wb-pick-on' : 'wb-pick'} data-account={person.id}>
                  <input type="checkbox" checked={on} onChange={() => tick(person.id)} />
                  <span className="wb-pick-who">
                    <b className="wb-pick-name">
                      <span>{person.username === username ? assign.me.replaceAll('{name}', person.username) : person.username}</span>
                      {person.staff && <span className="wb-staff">Acuven</span>}
                    </b>
                  </span>
                  {person.off && <span className="wb-pick-is">{words.g_off_acc}</span>}
                </label>
              )
            })}
          </fieldset>
          <p className="wb-group-sub">
            {words.g_mem_sub}
            {lang === 'zh' ? '' : ' '}
            {words.g_mem_ask}
          </p>
        </>
      )}
      <div className="wb-ends">
        <button type="button" className="wb-secondary" disabled={busy} onClick={onClose}>
          {t.cancel}
        </button>
        <button type="button" className="wb-primary" disabled={busy || read.kind !== 'ready'} onClick={submit}>
          {words.keep}
        </button>
      </div>
    </>
  )
}
