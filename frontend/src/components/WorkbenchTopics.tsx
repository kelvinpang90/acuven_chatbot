import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_SETTINGS_TEXT } from '../i18n/workbenchSettings'
import {
  ANSWER_WAIT_MS,
  GROUP_NOT_FOUND,
  NAME_TAKEN,
  NOT_FOUND,
  TOO_MANY_CATEGORIES,
  createCategory,
  deleteCategory,
  readCategories,
  readGroups,
  updateCategory,
  type CategoryChange,
  type NewCategory,
  type Waiting,
  type WorkbenchCategory,
  type WorkbenchGroup,
} from '../workbenchApi'
import { GroupAsk, filled, trimmedPoints } from './WorkbenchGroups'
import { Chevron } from './WorkbenchList'
import { SettingsBad, SettingsBones, useSettingsChange } from './WorkbenchSettings'

// The settings' topics (CHAT-TASK-124), after the boards topics-desktop,
// topics-desktop-zh, topics-phone, topics-phone-zh, topics-new,
// topics-edit-phone, topics-wrong, topics-empty, topics-full-phone,
// topics-delete and topics-order-failed. A topic is the backend's category.
//
// Read each time the part is drawn, the categories and the groups together, as
// the groups' part reads them (WorkbenchGroups.tsx), and shown only once both
// are in; the default group is the one the groups say is.
//
// In the answer's order, the menu's, a card for each: the arrows, the place
// from 1, the name, the description when there is one, and t_to with its group.
// None at all, t_none_h with t_none_sub, or t_none_sub_no with no default group.
// Ten, t_full; no group at all, t_need_group; both yellow, and t_new not to be
// pressed (aria-disabled, so it keeps the focus).
//
// New topic and Edit, in the groups' dialog: the name and the description are
// trimmed as a group's name is, their counts in code points of what is left.
// A name of 1 to 24 that is not only digits (half or full width), else t_long or
// t_number; a description of at most 255, else t_desc_long, its control
// characters, line breaks and tabs among them, sent as spaces, the backend
// taking none; empty, null. The group from the browser's own drop-down: none
// chosen, or one the answer no longer has, and the main button is off. A new
// topic sends the three and no position, the backend putting it last; an edit
// only what changed, and closes sending nothing when nothing did; what an edit
// sent that may have been saved all the same, its answer lost, is sent again
// even when put back as it was. Done, the answer takes the card's place. 409 name_taken
// is t_taken; 404 group_not_found is r_gone under the group, the groups read
// again and the choice cleared; 409 too_many_categories reads the part again,
// and closes when it has ten, t_full saying the rest, else not_kept; a topic no
// longer there (404 not_found) closes, `gone` above the list, read again; anything else
// not_kept, what was typed kept, the part read again behind it. Delete asks
// t_del_h first; 204, its card goes.
//
// The order: an arrow moves the card at once, then each card whose position is
// not its place from 0 is sent its place, PATCH with only `position`, one after
// the other from the top: two, unless the backend's numbers repeat or skip.
// Meanwhile nothing in the part can be pressed (aria-disabled, so the focus
// stays), nor the other parts nor the way back (WorkbenchSettings.tsx); leaving
// by another way, those not sent are not sent, as accepted. Each done takes the
// card's place. One not done stops it: the part read again shows the order as
// it is now, under t_not_moved; not read, set_bad. The focus stays on the same
// arrow of the card moved, the other one when that can no longer be pressed;
// the card gone, neither to be pressed or the part not read, on p_topics. Moved
// elsewhere by the person meanwhile, it stays there.

interface Both {
  groups: WorkbenchGroup[]
  categories: WorkbenchCategory[]
}

type Read = { kind: 'loading' } | { kind: 'failed' } | ({ kind: 'ready' } & Both)

type Dir = 'up' | 'down'

/** What a topic's dialog says is wrong, field by field. */
interface Said {
  name: 'long' | 'number' | 'taken' | null
  description: boolean
  group: boolean
  notKept: boolean
}

const CLEAR: Said = { name: null, description: false, group: false, notKept: false }

// `group`: the id chosen, as the drop-down holds it; '' for none. `tried`: what
// an edit sent without knowing whether it was saved.
type EditAsk = {
  kind: 'edit'
  topic: WorkbenchCategory | null
  name: string
  description: string
  group: string
  tried: CategoryChange
  said: Said
}
type DeleteAsk = { kind: 'delete'; topic: WorkbenchCategory; notKept: boolean }
type Ask = EditAsk | DeleteAsk

/** Where the focus goes next: the button that opened the dialog, an arrow of the card moved, or p_topics. */
type Focus = { to: 'opener'; key: string } | { to: 'arrow'; id: number; dir: Dir } | { to: 'part' }

// The backend's rules (app/workbench/categories.py) and D-13's ten.
const NAME_MOST = 24
const DESCRIPTION_MOST = 255
const TOPICS_MOST = 10
const DIGITS = /^[0-9０-９]+$/u

function readBoth(waiting: Waiting): Promise<Both> {
  return Promise.all([readGroups(waiting), readCategories(waiting)]).then(([groups, categories]) => ({ groups, categories }))
}

function arrowKey(id: number, dir: Dir): string {
  return `${dir}-${id}`
}

export default function WorkbenchTopics({
  lang,
  t,
  onLost,
  onFocusPart,
}: {
  lang: WorkbenchLang
  t: WorkbenchText
  onLost: (failure: unknown) => boolean
  /** The focus on p_topics. */
  onFocusPart: () => void
}) {
  const words = WORKBENCH_SETTINGS_TEXT[lang]
  const change = useSettingsChange()
  const { busy } = change
  const lostRef = useRef(onLost)
  const partRef = useRef(onFocusPart)
  const [attempt, setAttempt] = useState(0)
  const [read, setRead] = useState<Read>({ kind: 'loading' })
  // A topic was found no longer there: said above the list until the next change.
  const [gone, setGone] = useState(false)
  // The order not saved: said above the list until the next change.
  const [notMoved, setNotMoved] = useState(false)
  const [moving, setMoving] = useState(false)
  const [ask, setAsk] = useState<Ask | null>(null)
  // Set at once as a change starts, before `busy` is drawn: nothing closes the dialog or moves a card meanwhile.
  const sending = useRef(false)
  // One more at each change to the list here: a reading again begun before it is not taken.
  const stamp = useRef(0)
  // One more each time the groups alone are read: a reading again begun before it leaves them.
  const groupsStamp = useRef(0)
  const opener = useRef<string | null>(null)
  const focus = useRef<Focus | null>(null)
  const buttons = useRef(new Map<string, HTMLButtonElement>())
  const newButton = useRef<HTMLButtonElement>(null)
  const nameBox = useRef<HTMLInputElement>(null)
  const descriptionBox = useRef<HTMLTextAreaElement>(null)
  const nameId = useId()
  const nameNote = useId()
  const descriptionId = useId()
  const descriptionNote = useId()
  const groupId = useId()
  const groupNote = useId()
  const held = busy || moving

  useEffect(() => {
    lostRef.current = onLost
    partRef.current = onFocusPart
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

  // The focus where it is to go, once the dialog is closed; an arrow's kept
  // while the order is on its way, the card moved in the page meanwhile, unless
  // it is on something else that can be pressed: the person moved it there.
  useEffect(() => {
    const want = focus.current
    if (want === null || ask !== null) return
    if (want.to === 'arrow') {
      const same = buttons.current.get(arrowKey(want.id, want.dir))
      const at = document.activeElement
      const kept = at !== null && at !== document.body && !at.matches(':disabled')
      if (held) {
        if (!kept) same?.focus()
        return
      }
      focus.current = null
      if (kept) return
      const other = buttons.current.get(arrowKey(want.id, want.dir === 'up' ? 'down' : 'up'))
      const next = [same, other].find((each) => each?.isConnected && !each.disabled)
      if (next) next.focus()
      else partRef.current()
      return
    }
    focus.current = null
    if (want.to === 'part') {
      partRef.current()
      return
    }
    const back = buttons.current.get(want.key)
    ;(back?.isConnected ? back : newButton.current)?.focus()
  })

  function readAgain() {
    setRead({ kind: 'loading' })
    setAttempt((count) => count + 1)
  }

  if (read.kind === 'loading') return <SettingsBones />
  if (read.kind === 'failed') return <SettingsBad lang={lang} t={t} onRetry={readAgain} />
  const list = read.categories
  const groups = read.groups
  const full = list.length >= TOPICS_MOST
  const noGroups = groups.length === 0
  const fallback = groups.find((group) => group.default)

  /** The list changed here. */
  function edit(next: (categories: WorkbenchCategory[]) => WorkbenchCategory[]) {
    stamp.current += 1
    setRead((now) => (now.kind === 'ready' ? { ...now, categories: next(now.categories) } : now))
  }

  /** The part read again behind the list, which stays as it is when not read. */
  function refresh() {
    const mine = (stamp.current += 1)
    const groupsMine = groupsStamp.current
    readBoth({ wait: ANSWER_WAIT_MS }).then(
      (fresh) => {
        if (!change.here() || stamp.current !== mine) return
        const newer = groupsStamp.current !== groupsMine
        setRead((now) => ({ kind: 'ready', ...fresh, ...(newer && now.kind === 'ready' ? { groups: now.groups } : {}) }))
      },
      (failure: unknown) => {
        if (change.here()) change.lost(failure)
      },
    )
  }

  function open(next: Ask, key: string) {
    if (held || sending.current) return
    setGone(false)
    setNotMoved(false)
    focus.current = null
    opener.current = key
    setAsk(next)
  }

  function close() {
    if (sending.current) return
    focus.current = { to: 'opener', key: opener.current ?? '' }
    setAsk(null)
  }

  /** The topic is no longer there: its card goes, the part is read again, and `gone` says so. */
  function goneNow(id: number) {
    sending.current = false
    edit((categories) => categories.filter((each) => each.id !== id))
    setGone(true)
    close()
    refresh()
  }

  function pressNew() {
    if (full || noGroups) return
    open({ kind: 'edit', topic: null, name: '', description: '', group: '', tried: {}, said: CLEAR }, 'new')
  }

  /** The group chosen, when the answer has it. */
  function chosen(given: EditAsk): number | null {
    return groups.find((group) => String(group.id) === given.group)?.id ?? null
  }

  function submitEdit(given: EditAsk) {
    if (busy || sending.current) return
    const group = chosen(given)
    if (group === null) return
    const name = trimmedPoints(given.name)
    const description = trimmedPoints(given.description)
    const nameSaid = name.length < 1 || name.length > NAME_MOST ? 'long' : DIGITS.test(name.join('')) ? 'number' : null
    const descriptionWrong = description.length > DESCRIPTION_MOST
    if (nameSaid !== null || descriptionWrong) {
      setAsk({ ...given, said: { ...CLEAR, name: nameSaid, description: descriptionWrong } })
      ;(nameSaid !== null ? nameBox : descriptionBox).current?.focus()
      return
    }
    const fields: NewCategory = {
      name: name.join(''),
      description: description.length === 0 ? null : description.join('').replace(/\p{Cc}/gu, ' '),
      group_id: group,
    }
    const topic = given.topic
    const changed: CategoryChange = {}
    if (topic !== null) {
      const { tried } = given
      if (fields.name !== topic.name || 'name' in tried) changed.name = fields.name
      if (fields.description !== topic.description || 'description' in tried) changed.description = fields.description
      if (fields.group_id !== topic.group.id || 'group_id' in tried) changed.group_id = fields.group_id
      if (Object.keys(changed).length === 0) {
        close()
        return
      }
    }
    change.run(async () => {
      sending.current = true
      try {
        const outcome = await change.send((token) =>
          topic === null ? createCategory(token, fields) : updateCategory(token, topic.id, changed),
        )
        if (outcome.kind === 'moved') return
        if (outcome.kind === 'done') {
          const made = outcome.value
          edit((categories) =>
            topic === null ? [...categories, made] : categories.map((each) => (each.id === topic.id ? made : each)),
          )
          sending.current = false
          close()
          return
        }
        const { status, code } = outcome
        if (status === 409 && code === NAME_TAKEN) {
          setAsk({ ...given, said: { ...CLEAR, name: 'taken' } })
          return
        }
        if (status === 404 && code === GROUP_NOT_FOUND) {
          setAsk({ ...given, group: '', said: { ...CLEAR, group: true } })
          try {
            const fresh = await readGroups({ wait: ANSWER_WAIT_MS })
            if (!change.here()) return
            groupsStamp.current += 1
            setRead((now) => (now.kind === 'ready' ? { ...now, groups: fresh } : now))
          } catch (failure) {
            if (change.here()) change.lost(failure)
          }
          return
        }
        if (topic !== null && status === 404 && code === NOT_FOUND) {
          goneNow(topic.id)
          return
        }
        if (status !== 409 || code !== TOO_MANY_CATEGORIES) {
          // No answer, one not understood or a 5xx: it may have been saved all the same.
          const unsure = status < 400 || status >= 500
          setAsk({ ...given, tried: unsure ? changed : given.tried, said: { ...CLEAR, notKept: true } })
          refresh()
          return
        }
        // Someone has just added one: closed when there are ten, t_full saying so.
        const mine = (stamp.current += 1)
        let fresh: Both
        try {
          fresh = await readBoth({ wait: ANSWER_WAIT_MS })
        } catch (failure) {
          if (change.here() && !change.lost(failure)) setAsk({ ...given, said: { ...CLEAR, notKept: true } })
          return
        }
        if (!change.here()) return
        if (stamp.current === mine) setRead({ kind: 'ready', ...fresh })
        if (fresh.categories.length >= TOPICS_MOST) {
          sending.current = false
          close()
        } else {
          setAsk({ ...given, said: { ...CLEAR, notKept: true } })
        }
      } finally {
        sending.current = false
      }
    })
  }

  function submitDelete(given: DeleteAsk) {
    if (busy || sending.current) return
    const topic = given.topic
    change.run(async () => {
      sending.current = true
      try {
        const outcome = await change.send((token) => deleteCategory(token, topic.id))
        if (outcome.kind === 'moved') return
        if (outcome.kind === 'done') {
          edit((categories) => categories.filter((each) => each.id !== topic.id))
          sending.current = false
          close()
          return
        }
        if (outcome.status === 404 && outcome.code === NOT_FOUND) {
          goneNow(topic.id)
          return
        }
        setAsk({ ...given, notKept: true })
        refresh()
      } finally {
        sending.current = false
      }
    })
  }

  function move(topic: WorkbenchCategory, dir: Dir) {
    if (held || sending.current) return
    const index = list.findIndex((each) => each.id === topic.id)
    const other = dir === 'up' ? index - 1 : index + 1
    if (index < 0 || other < 0 || other >= list.length) return
    const order = [...list]
    ;[order[index], order[other]] = [order[other], order[index]]
    // Those whose position is not their place, from the top.
    const due = order.flatMap((each, place) => (each.position === place ? [] : [{ id: each.id, place }]))
    setGone(false)
    setNotMoved(false)
    // Pressed without taking the focus, as some browsers and screen readers do: it takes it.
    buttons.current.get(arrowKey(topic.id, dir))?.focus()
    focus.current = { to: 'arrow', id: topic.id, dir }
    edit(() => order)
    change.run(async () => {
      sending.current = true
      setMoving(true)
      try {
        for (const { id, place } of due) {
          if (!change.here()) return
          const outcome = await change.send((token) => updateCategory(token, id, { position: place }))
          if (outcome.kind === 'moved') return
          if (outcome.kind === 'done') {
            const made = outcome.value
            edit((categories) => categories.map((each) => (each.id === made.id ? made : each)))
            continue
          }
          // Not moved: the order customers see now.
          let fresh: Both
          try {
            fresh = await readBoth({ wait: ANSWER_WAIT_MS })
          } catch (failure) {
            if (change.here() && !change.lost(failure)) setRead({ kind: 'failed' })
            return
          }
          if (!change.here()) return
          stamp.current += 1
          setRead({ kind: 'ready', ...fresh })
          setNotMoved(true)
          return
        }
      } finally {
        sending.current = false
        if (change.here()) setMoving(false)
      }
    })
  }

  function holdButton(key: string) {
    return (element: HTMLButtonElement | null) => {
      if (element) buttons.current.set(key, element)
      else buttons.current.delete(key)
    }
  }

  const isHeld = () => sending.current
  let dialog: ReactNode = null
  if (ask?.kind === 'edit') {
    const group = chosen(ask)
    const nameCount = trimmedPoints(ask.name).length
    const descriptionCount = trimmedPoints(ask.description).length
    const nameWords =
      ask.said.name === 'long'
        ? words.t_long
        : ask.said.name === 'number'
          ? words.t_number
          : ask.said.name === 'taken'
            ? words.t_taken
            : null
    const update = (next: Partial<EditAsk>) => {
      if (!busy && !sending.current) setAsk({ ...ask, ...next })
    }
    dialog = (
      <GroupAsk
        lang={lang}
        title={ask.topic === null ? words.t_new : words.t_edit_h}
        busy={busy}
        held={isHeld}
        first={nameBox}
        onClose={close}
      >
        <form
          className="wb-group-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault()
            submitEdit(ask)
          }}
        >
          <div className="wb-field">
            <div className="wb-over">
              <label className="wb-label" htmlFor={nameId}>
                {words.t_name}
              </label>
              <span className={nameCount > NAME_MOST ? 'wb-tally wb-tally-over' : 'wb-tally'}>
                {nameCount}/{NAME_MOST}
              </span>
            </div>
            <input
              ref={nameBox}
              id={nameId}
              className="wb-input"
              type="text"
              autoComplete="off"
              value={ask.name}
              readOnly={busy}
              aria-invalid={nameWords !== null || undefined}
              aria-describedby={nameNote}
              onChange={(event) =>
                update({ name: event.target.value, said: { ...ask.said, name: null, notKept: false } })
              }
            />
            {nameWords === null ? (
              <p id={nameNote} className="wb-hint">
                {words.t_name_sub}
              </p>
            ) : (
              <p id={nameNote} className="wb-field-error" role="alert">
                {nameWords}
              </p>
            )}
          </div>
          <div className="wb-field">
            <div className="wb-over">
              <label className="wb-label" htmlFor={descriptionId}>
                {words.t_desc}
              </label>
              <span className={descriptionCount > DESCRIPTION_MOST ? 'wb-tally wb-tally-over' : 'wb-tally'}>
                {descriptionCount}/{DESCRIPTION_MOST}
              </span>
            </div>
            <textarea
              ref={descriptionBox}
              id={descriptionId}
              className="wb-input wb-words"
              value={ask.description}
              readOnly={busy}
              aria-invalid={ask.said.description || undefined}
              aria-describedby={descriptionNote}
              onChange={(event) =>
                update({ description: event.target.value, said: { ...ask.said, description: false, notKept: false } })
              }
            />
            {ask.said.description ? (
              <p id={descriptionNote} className="wb-field-error" role="alert">
                {words.t_desc_long}
              </p>
            ) : (
              <p id={descriptionNote} className="wb-hint">
                {words.t_desc_sub}
              </p>
            )}
          </div>
          <div className="wb-field">
            <label className="wb-label" htmlFor={groupId}>
              {words.t_group}
            </label>
            <div className="wb-numbers wb-topic-drop">
              <select
                id={groupId}
                value={group === null ? '' : String(group)}
                disabled={busy}
                aria-invalid={ask.said.group || undefined}
                aria-describedby={ask.said.group ? groupNote : undefined}
                onChange={(event) =>
                  update({ group: event.target.value, said: { ...ask.said, group: false, notKept: false } })
                }
              >
                {group === null && (
                  <option value="" disabled>
                    {words.r_pick}
                  </option>
                )}
                {groups.map((each) => (
                  <option key={each.id} value={String(each.id)}>
                    {each.name}
                  </option>
                ))}
              </select>
              <Chevron />
            </div>
            {ask.said.group && (
              <p id={groupNote} className="wb-field-error" role="alert">
                {words.r_gone}
              </p>
            )}
          </div>
          {ask.said.notKept && (
            <div className="wb-notice wb-notice-err" role="alert">
              {words.not_kept}
            </div>
          )}
          <div className="wb-ends">
            <button type="button" className="wb-secondary" disabled={busy} onClick={close}>
              {t.cancel}
            </button>
            <button type="submit" className="wb-primary" disabled={busy || group === null}>
              {ask.topic === null ? words.t_create : words.keep}
            </button>
          </div>
        </form>
      </GroupAsk>
    )
  } else if (ask?.kind === 'delete') {
    dialog = (
      <GroupAsk lang={lang} title={filled(words.t_del_h, { topic: ask.topic.name })} busy={busy} held={isHeld} onClose={close}>
        <p className="wb-group-sub">{words.t_del_sub}</p>
        {ask.notKept && (
          <div className="wb-notice wb-notice-err" role="alert">
            {words.not_kept}
          </div>
        )}
        <div className="wb-ends">
          <button type="button" className="wb-secondary" disabled={busy} onClick={close}>
            {t.cancel}
          </button>
          <button type="button" className="wb-danger" disabled={busy} onClick={() => submitDelete(ask)}>
            {words.t_del}
          </button>
        </div>
      </GroupAsk>
    )
  }

  return (
    <>
      <div className="wb-set-intro">
        <div>
          <h2>{words.p_topics}</h2>
          <p>{words.t_sub}</p>
        </div>
        <button
          ref={newButton}
          type="button"
          className="wb-primary"
          aria-haspopup="dialog"
          aria-disabled={held || full || noGroups || undefined}
          onClick={pressNew}
        >
          {words.t_new}
        </button>
      </div>
      {gone && (
        <div className="wb-notice wb-notice-err" role="alert">
          {words.gone}
        </div>
      )}
      {notMoved && (
        <div className="wb-notice wb-notice-err" role="alert">
          {words.t_not_moved}
        </div>
      )}
      {full && (
        <div className="wb-notice wb-notice-warn" role="status">
          {words.t_full}
        </div>
      )}
      {noGroups && (
        <div className="wb-notice wb-notice-warn" role="status">
          {words.t_need_group}
        </div>
      )}
      {list.length === 0 ? (
        <div className="wb-blank wb-set-empty">
          <h2>{words.t_none_h}</h2>
          <p>{fallback === undefined ? words.t_none_sub_no : filled(words.t_none_sub, { default: fallback.name })}</p>
        </div>
      ) : (
        <ul className="wb-things">
          {list.map((topic, index) => (
            <li key={topic.id} className="wb-thing wb-topic" data-topic={topic.id}>
              <div className="wb-order">
                {(['up', 'down'] as const).map((dir) => (
                  <button
                    key={dir}
                    ref={holdButton(arrowKey(topic.id, dir))}
                    type="button"
                    aria-label={filled(dir === 'up' ? words.t_up : words.t_down, { topic: topic.name })}
                    // At an end it cannot be pressed; while anything is on its way, none can, keeping the focus.
                    disabled={!held && (dir === 'up' ? index === 0 : index === list.length - 1)}
                    aria-disabled={held || undefined}
                    onClick={() => move(topic, dir)}
                  >
                    <Arrow dir={dir} />
                  </button>
                ))}
              </div>
              <span className="wb-place">{index + 1}</span>
              <div className="wb-about">
                <h3>
                  <span className="wb-thing-name">{topic.name}</span>
                </h3>
                {topic.description !== null && topic.description !== '' && <p>{topic.description}</p>}
                <p className="wb-topic-to">{filled(words.t_to, { group: topic.group.name })}</p>
              </div>
              <div className="wb-does">
                <button
                  ref={holdButton(`edit-${topic.id}`)}
                  type="button"
                  aria-haspopup="dialog"
                  aria-disabled={held || undefined}
                  onClick={() =>
                    open(
                      {
                        kind: 'edit',
                        topic,
                        name: topic.name,
                        description: topic.description ?? '',
                        group: String(topic.group.id),
                        tried: {},
                        said: CLEAR,
                      },
                      `edit-${topic.id}`,
                    )
                  }
                >
                  {words.edit}
                </button>
                <button
                  ref={holdButton(`delete-${topic.id}`)}
                  type="button"
                  aria-haspopup="dialog"
                  aria-disabled={held || undefined}
                  onClick={() => open({ kind: 'delete', topic, notKept: false }, `delete-${topic.id}`)}
                >
                  {words.del}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {dialog}
    </>
  )
}

function Arrow({ dir }: { dir: Dir }) {
  if (dir === 'down') return <Chevron />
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
      <path d="M6 15l6-6 6 6" />
    </svg>
  )
}
