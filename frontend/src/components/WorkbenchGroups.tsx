import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  type SyntheticEvent,
} from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_INBOX_TEXT } from '../i18n/workbenchInbox'
import { WORKBENCH_SETTINGS_TEXT } from '../i18n/workbenchSettings'
import {
  ANSWER_WAIT_MS,
  DEFAULT_GROUP,
  GROUP_HAS_CATEGORIES,
  NAME_TAKEN,
  NO_DEFAULT_GROUP,
  NOT_FOUND,
  createGroup,
  deleteGroup,
  readCategories,
  readGroups,
  renameGroup,
  signedInUsername,
  type Waiting,
  type WorkbenchCategory,
  type WorkbenchGroup,
} from '../workbenchApi'
import WorkbenchMembers from './WorkbenchMembers'
import { SettingsBad, SettingsBones, useSettingsChange } from './WorkbenchSettings'

// The settings' groups (CHAT-TASK-120), after the boards groups-desktop,
// groups-desktop-zh and groups-phone; since CHAT-TASK-122 created, renamed and
// deleted, after groups-new, groups-new-phone, groups-delete,
// groups-delete-default and groups-delete-topics-phone. Since CHAT-TASK-123
// the cards' first button, People, chooses who is in the group, in a dialog
// whose inside is WorkbenchMembers.tsx's.
//
// Read each time the part is drawn, the groups and the categories together,
// shown only once both are in: the bones meanwhile; either not read, or no
// answer within 15 seconds, set_bad, bad_sub and Try again, which reads both; a
// 401 or 403 password_change_required is the page's (`onLost`). An answer that
// comes once the part has gone is dropped.
//
// In the order the answer gives, a card for each group: its name, `g_default`
// after the default group's, and the usernames of its members whose accounts
// are on, in the answer's order, after a comma or 、; with none, g_none, yellow.
// No group at all, g_empty_h and g_empty_sub. Names are shown as they are,
// never as markup.
//
// Each change is in the browser's own modal dialog: Esc, the close button and
// Cancel close it, except while it is on its way; closed, the focus goes back to
// the button that opened it, or to g_new when that is gone. What was typed and
// not sent goes with it, asking nothing. What every change takes alike is
// WorkbenchSettings.tsx's.
//
// New group and Rename: the box holds the name as it is. Trimmed of the
// browser's whitespace, U+001C to U+001F and U+0085 too, as the backend trims,
// it is to be 1 to 64 code points with no four whitespace in a row, else g_bad
// and nothing sent; 409 name_taken is g_taken, a 422 g_bad, both in red, the
// name kept. Done, a new group goes last and a renamed one takes the place of
// the old, and the dialog closes, saying nothing more; a new group's, for the
// dialog to choose its members, which may be closed as well, the group made.
//
// People: done, the group answered takes its card's place and the dialog
// closes. The group no longer there is as below.
//
// Delete: the default group says g_stuck_default and Go to Assignment; one that
// categories go to, g_stuck_topics with their names, in the answer's order, and
// Go to Topics (CHAT-TASK-124); both, only the default.
// Neither, g_del_h asks first, saying the default group takes its queue, or
// g_del_sub_no without one; deleted, its card goes. Refused as default_group or
// group_has_categories, someone has just changed them: the part is read again
// and the dialog says why as read now; read and no longer in the way, or not
// read, not_kept. Refused as no_default_group, g_stuck_none and Go to Assignment.
//
// A group no longer there (404 not_found): the dialog closes, its card goes, the
// part is read again and `gone` sits above the list until the next change; not
// read, the list stays as it is. Anything else -- a 5xx, no network, an answer not
// understood, none within 15 seconds -- is not_kept in the dialog, the name kept
// to send again, and the part is read again behind it, since one with no answer
// may have been done; not read, the list stays as it is.
//
// The groups the list of chats gives, to filter by and to transfer to, are not
// read again for this: the list's own reading again takes them, up to 5 minutes
// later, as the design accepts.

interface Both {
  groups: WorkbenchGroup[]
  categories: WorkbenchCategory[]
}

type Read = { kind: 'loading' } | { kind: 'failed' } | ({ kind: 'ready' } & Both)

/** Why a group cannot be deleted yet. */
type Stuck = { why: 'default' } | { why: 'topics'; topics: string[] } | { why: 'none' }

type NameAsk = { kind: 'name'; group: WorkbenchGroup | null; text: string; said: 'none' | 'bad' | 'taken' | 'not_kept' }
type DeleteAsk = { kind: 'delete'; group: WorkbenchGroup; said: 'none' | 'not_kept' }
type Ask =
  | NameAsk
  | DeleteAsk
  | { kind: 'stuck'; group: WorkbenchGroup; stuck: Stuck }
  | { kind: 'members'; group: WorkbenchGroup }

// The backend's rules for a name (app/workbench/groups.py).
const NAME_MOST = 64
const SPACES_IN_A_ROW = 4
// Whitespace to Python that the browser's trim leaves: U+001C to U+001F and U+0085.
const MORE_SPACES = [0x1c, 0x1d, 0x1e, 0x1f, 0x85]

function isSpace(character: string): boolean {
  return /^\s$/u.test(character) || MORE_SPACES.includes(character.codePointAt(0)!)
}

/** The text's code points, its first and last whitespace off as the backend trims (CHAT-TASK-124 trims a topic so too). */
export function trimmedPoints(text: string): string[] {
  const points = [...text]
  let start = 0
  let end = points.length
  while (start < end && isSpace(points[start])) start += 1
  while (end > start && isSpace(points[end - 1])) end -= 1
  return points.slice(start, end)
}

/** The name as sent, trimmed; null when written badly. */
function cleanName(text: string): string | null {
  const kept = trimmedPoints(text)
  if (kept.length < 1 || kept.length > NAME_MOST) return null
  let inARow = 0
  for (const character of kept) {
    inARow = isSpace(character) ? inARow + 1 : 0
    if (inARow >= SPACES_IN_A_ROW) return null
  }
  return kept.join('')
}

/** Why the group cannot be deleted as read, the default group first; null when it can. */
function stuckOf(group: WorkbenchGroup, categories: WorkbenchCategory[]): Stuck | null {
  if (group.default) return { why: 'default' }
  const topics = categories.filter((category) => category.group.id === group.id).map((category) => category.name)
  return topics.length > 0 ? { why: 'topics', topics } : null
}

/** The words with each `{key}` filled in, in one pass: a name holding braces is left as it is. */
export function filled(words: string, fill: Record<string, string>): string {
  return words.replace(/\{(\w+)\}/g, (all, key: string) => fill[key] ?? all)
}

function readBoth(waiting: Waiting): Promise<Both> {
  return Promise.all([readGroups(waiting), readCategories(waiting)]).then(([groups, categories]) => ({ groups, categories }))
}

export default function WorkbenchGroups({
  lang,
  t,
  onLost,
  onRules,
  onTopics,
}: {
  lang: WorkbenchLang
  t: WorkbenchText
  onLost: (failure: unknown) => boolean
  /** To the assignment, where the default group is chosen. */
  onRules: () => void
  /** To the topics, where a topic is given another group. */
  onTopics: () => void
}) {
  const words = WORKBENCH_SETTINGS_TEXT[lang]
  const inbox = WORKBENCH_INBOX_TEXT[lang]
  const change = useSettingsChange()
  const { busy } = change
  const lostRef = useRef(onLost)
  const [attempt, setAttempt] = useState(0)
  const [read, setRead] = useState<Read>({ kind: 'loading' })
  // A group was found no longer there: said above the list until the next change.
  const [gone, setGone] = useState(false)
  const [ask, setAsk] = useState<Ask | null>(null)
  // Set at once as a change starts, before `busy` is drawn: nothing closes the dialog meanwhile.
  const sending = useRef(false)
  // One more at each change to the list here: a reading again begun before it is not taken.
  const stamp = useRef(0)
  // The button that opened the dialog, by key: the focus goes back to it once closed.
  const opener = useRef<string | null>(null)
  const refocus = useRef(false)
  const buttons = useRef(new Map<string, HTMLButtonElement>())
  const newButton = useRef<HTMLButtonElement>(null)
  const nameBox = useRef<HTMLInputElement>(null)
  const box = useId()
  const note = useId()

  useEffect(() => {
    lostRef.current = onLost
  })

  useEffect(() => {
    const controller = new AbortController()
    readBoth({ signal: controller.signal, wait: ANSWER_WAIT_MS }).then(
      (both) => {
        if (!controller.signal.aborted) setRead({ kind: 'ready', ...both })
      },
      (failure: unknown) => {
        if (!controller.signal.aborted && !lostRef.current(failure)) setRead({ kind: 'failed' })
      },
    )
    return () => controller.abort()
  }, [attempt])

  // The dialog closed: the focus back where it came from.
  useEffect(() => {
    if (!refocus.current || ask !== null) return
    refocus.current = false
    const back = opener.current === null ? undefined : buttons.current.get(opener.current)
    ;(back?.isConnected ? back : newButton.current)?.focus()
  })

  function readAgain() {
    setRead({ kind: 'loading' })
    setAttempt((count) => count + 1)
  }

  if (read.kind === 'loading') return <SettingsBones />
  if (read.kind === 'failed') return <SettingsBad lang={lang} t={t} onRetry={readAgain} />
  const list = read.groups
  const categories = read.categories
  const between = lang === 'zh' ? '、' : ', '

  /** The list changed here. */
  function edit(next: (groups: WorkbenchGroup[]) => WorkbenchGroup[]) {
    stamp.current += 1
    setRead((now) => (now.kind === 'ready' ? { ...now, groups: next(now.groups) } : now))
  }

  /** The part read again behind the list, which stays as it is when not read. */
  function refresh() {
    const mine = (stamp.current += 1)
    readBoth({ wait: ANSWER_WAIT_MS }).then(
      (fresh) => {
        if (change.here() && stamp.current === mine) setRead({ kind: 'ready', ...fresh })
      },
      (failure: unknown) => {
        if (change.here()) change.lost(failure)
      },
    )
  }

  function open(next: Ask, key: string) {
    if (busy || sending.current) return
    setGone(false)
    opener.current = key
    setAsk(next)
  }

  function close() {
    if (sending.current) return
    refocus.current = true
    setAsk(null)
  }

  /** The group is no longer there: its card goes, the part is read again, and `gone` says so. */
  function goneNow(id: number) {
    sending.current = false
    edit((groups) => groups.filter((each) => each.id !== id))
    setGone(true)
    close()
    refresh()
  }

  function pressDelete(group: WorkbenchGroup) {
    const stuck = stuckOf(group, categories)
    open(stuck === null ? { kind: 'delete', group, said: 'none' } : { kind: 'stuck', group, stuck }, `delete-${group.id}`)
  }

  function submitName(given: NameAsk) {
    if (busy || sending.current) return
    const name = cleanName(given.text)
    if (name === null) {
      setAsk({ ...given, said: 'bad' })
      nameBox.current?.focus()
      return
    }
    const group = given.group
    change.run(async () => {
      sending.current = true
      try {
        const outcome = await change.send((token) =>
          group === null ? createGroup(token, name) : renameGroup(token, group.id, name),
        )
        if (outcome.kind === 'moved') return
        if (outcome.kind === 'done') {
          const made = outcome.value
          edit((groups) => (group === null ? [...groups, made] : groups.map((each) => (each.id === group.id ? made : each))))
          sending.current = false
          // A new group: on to who is in it, the focus going back to New group after.
          if (group === null) setAsk({ kind: 'members', group: made })
          else close()
          return
        }
        const { status, code } = outcome
        if (status === 409 && code === NAME_TAKEN) {
          setAsk({ ...given, said: 'taken' })
        } else if (status === 422) {
          setAsk({ ...given, said: 'bad' })
        } else if (group !== null && status === 404 && code === NOT_FOUND) {
          goneNow(group.id)
        } else {
          setAsk({ ...given, said: 'not_kept' })
          refresh()
        }
      } finally {
        sending.current = false
      }
    })
  }

  function submitDelete(given: DeleteAsk) {
    if (busy || sending.current) return
    const group = given.group
    change.run(async () => {
      sending.current = true
      try {
        const outcome = await change.send((token) => deleteGroup(token, group.id))
        if (outcome.kind === 'moved') return
        if (outcome.kind === 'done') {
          edit((groups) => groups.filter((each) => each.id !== group.id))
          sending.current = false
          close()
          return
        }
        const { status, code } = outcome
        if (status === 404 && code === NOT_FOUND) {
          goneNow(group.id)
          return
        }
        if (status === 409 && code === NO_DEFAULT_GROUP) {
          setAsk({ kind: 'stuck', group, stuck: { why: 'none' } })
          return
        }
        if (status !== 409 || (code !== DEFAULT_GROUP && code !== GROUP_HAS_CATEGORIES)) {
          setAsk({ ...given, said: 'not_kept' })
          refresh()
          return
        }
        // Someone has just changed them: why, as read now.
        const mine = (stamp.current += 1)
        let fresh: Both
        try {
          fresh = await readBoth({ wait: ANSWER_WAIT_MS })
        } catch (failure) {
          if (change.here() && !change.lost(failure)) setAsk({ ...given, said: 'not_kept' })
          return
        }
        if (!change.here()) return
        if (stamp.current === mine) setRead({ kind: 'ready', ...fresh })
        const now = fresh.groups.find((each) => each.id === group.id)
        const stuck = now === undefined ? null : stuckOf(now, fresh.categories)
        setAsk(now !== undefined && stuck !== null ? { kind: 'stuck', group: now, stuck } : { ...given, said: 'not_kept' })
      } finally {
        sending.current = false
      }
    })
  }

  function holdButton(key: string) {
    return (element: HTMLButtonElement | null) => {
      if (element) buttons.current.set(key, element)
      else buttons.current.delete(key)
    }
  }

  const held = () => sending.current
  let dialog: ReactNode = null
  if (ask?.kind === 'name') {
    const wrong = ask.said === 'bad' || ask.said === 'taken'
    dialog = (
      <GroupAsk
        lang={lang}
        title={ask.group === null ? words.g_new : filled(words.g_rename_h, { group: ask.group.name })}
        busy={busy}
        held={held}
        first={nameBox}
        onClose={close}
      >
        <form
          className="wb-group-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault()
            submitName(ask)
          }}
        >
          <div className="wb-field">
            <label className="wb-label" htmlFor={box}>
              {words.g_name}
            </label>
            <input
              ref={nameBox}
              id={box}
              className="wb-input"
              type="text"
              autoComplete="off"
              value={ask.text}
              readOnly={busy}
              aria-invalid={wrong || undefined}
              aria-describedby={wrong ? note : undefined}
              onChange={(event) => {
                if (!busy && !sending.current) setAsk({ ...ask, text: event.target.value, said: 'none' })
              }}
            />
            {wrong && (
              <p id={note} className="wb-field-error" role="alert">
                {ask.said === 'taken' ? words.g_taken : words.g_bad}
              </p>
            )}
          </div>
          {ask.said === 'not_kept' && (
            <div className="wb-notice wb-notice-err" role="alert">
              {words.not_kept}
            </div>
          )}
          <div className="wb-ends">
            <button type="button" className="wb-secondary" disabled={busy} onClick={close}>
              {t.cancel}
            </button>
            <button type="submit" className="wb-primary" disabled={busy}>
              {ask.group === null ? words.g_create : words.keep}
            </button>
          </div>
        </form>
      </GroupAsk>
    )
  } else if (ask?.kind === 'delete') {
    const fallback = list.find((each) => each.default && each.id !== ask.group.id)
    dialog = (
      <GroupAsk lang={lang} title={filled(words.g_del_h, { group: ask.group.name })} busy={busy} held={held} onClose={close}>
        <p className="wb-group-sub">
          {fallback === undefined ? words.g_del_sub_no : filled(words.g_del_sub, { default: fallback.name })}
        </p>
        {ask.said === 'not_kept' && (
          <div className="wb-notice wb-notice-err" role="alert">
            {words.not_kept}
          </div>
        )}
        <div className="wb-ends">
          <button type="button" className="wb-secondary" disabled={busy} onClick={close}>
            {t.cancel}
          </button>
          <button type="button" className="wb-danger" disabled={busy} onClick={() => submitDelete(ask)}>
            {words.g_del}
          </button>
        </div>
      </GroupAsk>
    )
  } else if (ask?.kind === 'stuck') {
    const { stuck } = ask
    const why =
      stuck.why === 'default'
        ? words.g_stuck_default
        : stuck.why === 'none'
          ? words.g_stuck_none
          : filled(words.g_stuck_topics, { topics: stuck.topics.join(between) })
    dialog = (
      <GroupAsk lang={lang} title={filled(words.g_stuck_h, { group: ask.group.name })} busy={busy} held={held} onClose={close}>
        <p className="wb-group-sub">{why}</p>
        <div className="wb-ends">
          <button type="button" className="wb-secondary" onClick={close}>
            {inbox.close}
          </button>
          <button type="button" className="wb-primary" onClick={stuck.why === 'topics' ? onTopics : onRules}>
            {stuck.why === 'topics' ? words.g_to_topics : words.g_to_rules}
          </button>
        </div>
      </GroupAsk>
    )
  } else if (ask?.kind === 'members') {
    const group = ask.group
    dialog = (
      // A dialog of its own, read afresh, whatever was open before it.
      <GroupAsk
        key={`members-${group.id}`}
        lang={lang}
        title={filled(words.g_mem_h, { group: group.name })}
        busy={busy}
        held={held}
        onClose={close}
      >
        <WorkbenchMembers
          lang={lang}
          t={t}
          group={group}
          username={signedInUsername()}
          change={change}
          sending={sending}
          onLost={(failure) => lostRef.current(failure)}
          onSaved={(made) => {
            edit((groups) => groups.map((each) => (each.id === made.id ? made : each)))
            sending.current = false
            close()
          }}
          onGone={() => goneNow(group.id)}
          onClose={close}
        />
      </GroupAsk>
    )
  }

  return (
    <>
      <div className="wb-set-intro">
        <div>
          <h2>{words.p_groups}</h2>
          <p>{words.g_sub}</p>
        </div>
        <button
          ref={newButton}
          type="button"
          className="wb-primary"
          aria-haspopup="dialog"
          onClick={() => open({ kind: 'name', group: null, text: '', said: 'none' }, 'new')}
        >
          {words.g_new}
        </button>
      </div>
      {gone && (
        <div className="wb-notice wb-notice-err" role="alert">
          {words.gone}
        </div>
      )}
      {list.length === 0 ? (
        <div className="wb-blank wb-set-empty">
          <h2>{words.g_empty_h}</h2>
          <p>{words.g_empty_sub}</p>
        </div>
      ) : (
        <ul className="wb-things">
          {list.map((group) => {
            const members = group.members.filter((member) => member.enabled).map((member) => member.username)
            return (
              <li key={group.id} className="wb-thing" data-group={group.id}>
                <div className="wb-about">
                  <h3>
                    <span className="wb-thing-name">{group.name}</span>
                    {group.default && <span className="wb-role">{words.g_default}</span>}
                  </h3>
                  {members.length > 0 ? (
                    <p>{members.join(between)}</p>
                  ) : (
                    <p className="wb-thing-none">{words.g_none}</p>
                  )}
                </div>
                <div className="wb-does">
                  <button
                    ref={holdButton(`members-${group.id}`)}
                    type="button"
                    aria-haspopup="dialog"
                    onClick={() => open({ kind: 'members', group }, `members-${group.id}`)}
                  >
                    {words.g_members}
                  </button>
                  <button
                    ref={holdButton(`rename-${group.id}`)}
                    type="button"
                    aria-haspopup="dialog"
                    onClick={() => open({ kind: 'name', group, text: group.name, said: 'none' }, `rename-${group.id}`)}
                  >
                    {words.g_rename}
                  </button>
                  <button
                    ref={holdButton(`delete-${group.id}`)}
                    type="button"
                    aria-haspopup="dialog"
                    onClick={() => pressDelete(group)}
                  >
                    {words.del}
                  </button>
                </div>
              </li>
            )
          })}
        </ul>
      )}
      {dialog}
    </>
  )
}

/**
 * A group's dialog: the browser's own modal one, in the middle from 1000 pixels
 * and against the bottom edge narrower. Esc and the close button close it,
 * except while what it sent is on its way (`held`). A topic's too (CHAT-TASK-124).
 */
export function GroupAsk({
  lang,
  title,
  busy,
  held,
  first,
  onClose,
  children,
}: {
  lang: WorkbenchLang
  title: string
  busy: boolean
  held: () => boolean
  /** What has the focus on opening, else the browser's first. */
  first?: RefObject<HTMLElement | null>
  onClose: () => void
  children: ReactNode
}) {
  const inbox = WORKBENCH_INBOX_TEXT[lang]
  const dialog = useRef<HTMLDialogElement>(null)
  const mounted = useRef(true)
  const heading = useId()
  const firstRef = useRef(first)

  useEffect(() => {
    mounted.current = true
    const shown = dialog.current
    if (shown && !shown.open) shown.showModal()
    firstRef.current?.current?.focus()
    return () => {
      mounted.current = false
    }
  }, [])

  function shut() {
    if (!busy && !held()) onClose()
  }

  // Esc, or the browser closing it by itself, while it is on its way: it stays.
  function cancelled(event: SyntheticEvent<HTMLDialogElement>) {
    if (busy || held()) event.preventDefault()
  }

  function keyDown(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.key === 'Escape' && (busy || held())) event.preventDefault()
  }

  function closed() {
    const shown = dialog.current
    if ((busy || held()) && shown && mounted.current) shown.showModal()
    else onClose()
  }

  return (
    <dialog
      ref={dialog}
      className="wb-menu wb-group-ask"
      aria-labelledby={heading}
      onCancel={cancelled}
      onClose={closed}
      onKeyDown={keyDown}
    >
      <div className="wb-sheet">
        <div className="wb-sheet-head">
          <h2 id={heading} className="wb-sheet-title">
            {title}
          </h2>
          <button
            type="button"
            className="wb-close"
            aria-label={inbox.close}
            title={inbox.close}
            aria-disabled={busy || undefined}
            onClick={shut}
          >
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
          </button>
        </div>
        {children}
      </div>
    </dialog>
  )
}
