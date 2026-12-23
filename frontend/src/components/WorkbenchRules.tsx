import { useEffect, useId, useRef, useState } from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_SETTINGS_TEXT, type WorkbenchSettingsKey } from '../i18n/workbenchSettings'
import {
  ANSWER_WAIT_MS,
  DEFAULT_GROUP_REQUIRED,
  GROUP_NOT_FOUND,
  readGroups,
  readSettings,
  saveSettings,
  type WorkbenchGroup,
  type WorkbenchSettings,
  type WorkbenchSettingsFields,
  type WorkbenchStrategy,
} from '../workbenchApi'
import { Chevron } from './WorkbenchList'
import { SettingsBad, SettingsBones, SettingsPane, useSettingsChange } from './WorkbenchSettings'

// The settings' assignment (CHAT-TASK-121), after the boards settings-desktop,
// settings-desktop-zh, settings-phone, settings-phone-end, settings-phone-zh,
// settings-changed, settings-saving-phone, settings-saved, settings-failed,
// settings-wrong, settings-wrong-phone, settings-no-default and
// settings-group-gone-phone: the base way of choosing, the default group and
// the four numbers, read, changed and saved as one form.
//
// Read each time the part is drawn, the settings and the groups together, shown
// only once both are in: the bones meanwhile; either not read, a 404 for the
// settings included, or no answer within 15 seconds, set_bad, bad_sub and Try
// again, which reads both. The default group is chosen among the groups read;
// with none yet, `r_pick` and `r_need` under it (yellow), which does not stop the
// rest being saved, and once chosen there is no going back to none.
//
// Each number is written in the README's unit (chats, minutes, minutes,
// seconds) and sent in the endpoint's seconds; a number of seconds read that is
// not whole minutes is shown as the nearest, a half up (90 seconds is 2), and
// sent back as it was read while it is not changed. Its box is text, not the
// browser's number box, which a mouse wheel would change. Trimmed, only 0 to 9,
// within the bounds; anything else -- empty, a fraction, a sign, digits that are
// not ASCII -- is written badly.
//
// Changed is each box against what was shown as read: numbers as numbers, so
// spaces around and zeros in front are not a change, and one written badly is.
// While anything is changed a bar sits against the bottom edge: unsaved,
// discard and keep; changed back, it goes. Save with anything written badly
// sends nothing: each such box is marked in red with `range` under it, the bar
// says `fix` and the focus goes to the first; a box put right loses its red at
// once, and with none left the bar says `unsaved` again; one written badly later
// is marked at the next Save. Saving, nothing can be changed and the button says
// `saving`. All six go at once; the last saved wins, as the design accepts.
//
// Saved, the answer is what was read now, and the bar says `saved` (green) until
// the next change. Refused as group_not_found or default_group_required, someone
// has just changed or deleted the default group: both are read again and taken
// as read now, each box not changed here following them, the default group
// included, the changed ones kept; with nothing changed left the bar goes, else
// `not_kept`. Only a group chosen here that is no longer there is cleared, with
// `r_gone` under it and `fix` in the bar, which counts as written badly until
// another is chosen or the changes discarded. Not read again, nothing changes
// and the bar says `not_kept`; so too for anything else -- a 5xx, no network, an
// answer not understood, none within 15 seconds, a 422 -- the changes kept, to
// be saved again; one with no answer may have been saved, and saving it again
// comes to the same. What every change takes alike is WorkbenchSettings.tsx's.
//
// Closing or reloading the tab with changes not saved is the browser's own question.

type NumberKey = 'max' | 'reply' | 'idle' | 'menu'
type Field = NumberKey | 'group'
type NumberField = 'max_auto_assigned' | 'reply_timeout_seconds' | 'idle_away_seconds' | 'menu_wait_seconds'

interface Spec {
  key: NumberKey
  field: NumberField
  // Seconds in one of the unit shown.
  per: number
  low: number
  high: number
  name: WorkbenchSettingsKey
  sub: WorkbenchSettingsKey
  unit: WorkbenchSettingsKey
}

// The README's table of units and bounds.
const SPECS: Record<NumberKey, Spec> = {
  max: { key: 'max', field: 'max_auto_assigned', per: 1, low: 1, high: 50, name: 'r_max', sub: 'r_max_sub', unit: 'u_chats' },
  reply: {
    key: 'reply',
    field: 'reply_timeout_seconds',
    per: 60,
    low: 1,
    high: 60,
    name: 'r_reply',
    sub: 'r_reply_sub',
    unit: 'u_min',
  },
  idle: { key: 'idle', field: 'idle_away_seconds', per: 60, low: 5, high: 120, name: 'r_idle', sub: 'r_idle_sub', unit: 'u_min' },
  menu: { key: 'menu', field: 'menu_wait_seconds', per: 1, low: 30, high: 600, name: 'r_menu', sub: 'r_menu_sub', unit: 'u_sec' },
}

const NUMBER_KEYS: NumberKey[] = ['max', 'reply', 'idle', 'menu']

// In the order on the page: the focus goes to the first written badly.
const FIELDS: Field[] = ['max', 'reply', 'idle', 'group', 'menu']

interface Form {
  strategy: WorkbenchStrategy
  group: number | null
  max: string
  reply: string
  idle: string
  menu: string
}

/** What was read last, as read: the form is held against it. */
interface Base {
  settings: WorkbenchSettings
  groups: WorkbenchGroup[]
}

/** What the bar says, besides unsaved: written badly, saved, not saved. */
type Said = 'none' | 'fix' | 'saved' | 'not_kept'

type Read = { kind: 'loading' } | { kind: 'failed' } | { kind: 'ready' }

/** The number shown for what was read: the nearest whole of its unit, a half up. */
function shownNumber(settings: WorkbenchSettings, spec: Spec): number {
  return Math.floor(settings[spec.field] / spec.per + 0.5)
}

function shownOf(settings: WorkbenchSettings): Form {
  return {
    strategy: settings.strategy,
    group: settings.default_group?.id ?? null,
    max: String(shownNumber(settings, SPECS.max)),
    reply: String(shownNumber(settings, SPECS.reply)),
    idle: String(shownNumber(settings, SPECS.idle)),
    menu: String(shownNumber(settings, SPECS.menu)),
  }
}

/** The number in a box, trimmed: only 0 to 9; null for anything else. */
function parsed(text: string): number | null {
  const bare = text.trim()
  return /^[0-9]+$/.test(bare) ? Number(bare) : null
}

function rightly(spec: Spec, text: string): boolean {
  const value = parsed(text)
  return value !== null && value >= spec.low && value <= spec.high
}

function numberChanged(form: Form, settings: WorkbenchSettings, spec: Spec): boolean {
  return !rightly(spec, form[spec.key]) || parsed(form[spec.key]) !== shownNumber(settings, spec)
}

function isChanged(form: Form, settings: WorkbenchSettings): boolean {
  const read = shownOf(settings)
  return (
    form.strategy !== read.strategy ||
    form.group !== read.group ||
    NUMBER_KEYS.some((key) => numberChanged(form, settings, SPECS[key]))
  )
}

/** All six, each number in seconds; one not changed as it was read. */
function fieldsOf(form: Form, settings: WorkbenchSettings): WorkbenchSettingsFields {
  const seconds = (spec: Spec) =>
    numberChanged(form, settings, spec) ? parsed(form[spec.key])! * spec.per : settings[spec.field]
  return {
    strategy: form.strategy,
    default_group_id: form.group,
    menu_wait_seconds: seconds(SPECS.menu),
    idle_away_seconds: seconds(SPECS.idle),
    reply_timeout_seconds: seconds(SPECS.reply),
    max_auto_assigned: seconds(SPECS.max),
  }
}

function readBoth(): Promise<Base> {
  return Promise.all([readSettings({ wait: ANSWER_WAIT_MS }), readGroups({ wait: ANSWER_WAIT_MS })]).then(
    ([settings, groups]) => ({ settings, groups }),
  )
}

export default function WorkbenchRules({ lang, t, wide }: { lang: WorkbenchLang; t: WorkbenchText; wide: boolean }) {
  const words = WORKBENCH_SETTINGS_TEXT[lang]
  const change = useSettingsChange()
  const { busy } = change
  const [attempt, setAttempt] = useState(0)
  const [read, setRead] = useState<Read>({ kind: 'loading' })
  const [base, setBase] = useState<Base | null>(null)
  const [form, setForm] = useState<Form | null>(null)
  const [marked, setMarked] = useState<ReadonlySet<Field>>(() => new Set())
  // The group chosen here was found deleted, and none chosen since.
  const [gone, setGone] = useState(false)
  const [said, setSaid] = useState<Said>('none')
  const boxes = useRef<Partial<Record<NumberKey, HTMLInputElement | null>>>({})
  const drop = useRef<HTMLSelectElement>(null)
  const way = useId()
  const changeRef = useRef(change)

  useEffect(() => {
    changeRef.current = change
  })

  useEffect(() => {
    const controller = new AbortController()
    const waiting = { signal: controller.signal, wait: ANSWER_WAIT_MS }
    Promise.all([readSettings(waiting), readGroups(waiting)]).then(
      ([settings, groups]) => {
        if (controller.signal.aborted) return
        setBase({ settings, groups })
        setForm(shownOf(settings))
        setRead({ kind: 'ready' })
      },
      (failure: unknown) => {
        if (!controller.signal.aborted && !changeRef.current.lost(failure)) setRead({ kind: 'failed' })
      },
    )
    return () => controller.abort()
  }, [attempt])

  const changed = base !== null && form !== null && isChanged(form, base.settings)
  // Changes not saved: a group found deleted counts, until another is chosen or they are discarded.
  const pending = changed || gone

  useEffect(() => {
    changeRef.current.changed(pending)
  }, [pending])

  useEffect(() => {
    if (!pending) return
    const ask = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', ask)
    return () => window.removeEventListener('beforeunload', ask)
  }, [pending])

  function readAgain() {
    setRead({ kind: 'loading' })
    setAttempt((count) => count + 1)
  }

  if (read.kind !== 'ready' || base === null || form === null) {
    return (
      <SettingsPane>
        {read.kind === 'failed' ? <SettingsBad lang={lang} t={t} onRetry={readAgain} /> : <SettingsBones />}
      </SettingsPane>
    )
  }
  const now = form
  const held = base

  function edit(next: Partial<Form>) {
    if (busy) return
    const after = { ...now, ...next }
    const stillGone = gone && after.group === null
    setForm(after)
    setGone(stillGone)
    const left = new Set([...marked].filter((field) => (field === 'group' ? stillGone : !rightly(SPECS[field], after[field]))))
    setMarked(left)
    if (said !== 'fix' || left.size === 0) setSaid('none')
  }

  function discard() {
    if (busy) return
    setForm(shownOf(held.settings))
    setMarked(new Set())
    setGone(false)
    setSaid('none')
  }

  function focusOn(field: Field) {
    if (field === 'group') drop.current?.focus()
    else boxes.current[field]?.focus()
  }

  function save() {
    if (busy) return
    const wrong = FIELDS.filter((field) => (field === 'group' ? gone : !rightly(SPECS[field], now[field])))
    if (wrong.length > 0) {
      setMarked(new Set(wrong))
      setSaid('fix')
      focusOn(wrong[0])
      return
    }
    const fields = fieldsOf(now, held.settings)
    change.run(async () => {
      const outcome = await change.send((token) => saveSettings(token, fields))
      if (outcome.kind === 'moved') return
      if (outcome.kind === 'done') {
        setBase({ settings: outcome.value, groups: held.groups })
        setForm(shownOf(outcome.value))
        setMarked(new Set())
        setGone(false)
        setSaid('saved')
        return
      }
      const someoneElse =
        (outcome.status === 404 && outcome.code === GROUP_NOT_FOUND) ||
        (outcome.status === 409 && outcome.code === DEFAULT_GROUP_REQUIRED)
      if (!someoneElse) {
        setSaid('not_kept')
        return
      }
      let fresh: Base
      try {
        fresh = await readBoth()
      } catch (failure) {
        if (change.here() && !change.lost(failure)) setSaid('not_kept')
        return
      }
      if (!change.here()) return
      followRead(fresh)
    })
  }

  // Read again after someone else's change: what was not changed here follows it, the rest kept.
  function followRead(fresh: Base) {
    const before = shownOf(held.settings)
    const after = shownOf(fresh.settings)
    const next: Form = {
      strategy: now.strategy !== before.strategy ? now.strategy : after.strategy,
      group: now.group !== before.group ? now.group : after.group,
      max: numberChanged(now, held.settings, SPECS.max) ? now.max : after.max,
      reply: numberChanged(now, held.settings, SPECS.reply) ? now.reply : after.reply,
      idle: numberChanged(now, held.settings, SPECS.idle) ? now.idle : after.idle,
      menu: numberChanged(now, held.settings, SPECS.menu) ? now.menu : after.menu,
    }
    // Only a group chosen here that is no longer there is cleared.
    const lostGroup = now.group !== before.group && !fresh.groups.some((group) => group.id === now.group)
    if (lostGroup) next.group = null
    setBase(fresh)
    setForm(next)
    setGone(lostGroup)
    setMarked(new Set<Field>(lostGroup ? ['group'] : []))
    setSaid(lostGroup ? 'fix' : isChanged(next, fresh.settings) ? 'not_kept' : 'none')
  }

  // The groups read, and the default group read even when they did not give it.
  const choices = held.groups.map((group) => ({ id: group.id, name: group.name }))
  const readDefault = held.settings.default_group
  if (readDefault !== null && !choices.some((group) => group.id === readDefault.id)) choices.push(readDefault)

  function numberRow(key: NumberKey) {
    const spec = SPECS[key]
    const bad = marked.has(key)
    return (
      <div className="wb-set-row">
        <div>
          <b>{words[spec.name]}</b>
          <p>{words[spec.sub]}</p>
          {bad && (
            <p className="wb-set-wrong">{words.range.replaceAll('{a}', String(spec.low)).replaceAll('{b}', String(spec.high))}</p>
          )}
        </div>
        <div className="wb-much">
          <input
            ref={(element) => {
              boxes.current[key] = element
            }}
            className="wb-input"
            type="text"
            inputMode="numeric"
            autoComplete="off"
            aria-label={words[spec.name]}
            aria-invalid={bad || undefined}
            value={now[key]}
            disabled={busy}
            onChange={(event) => {
              const next: Partial<Form> = {}
              next[key] = event.target.value
              edit(next)
            }}
          />
          <span>{words[spec.unit]}</span>
        </div>
      </div>
    )
  }

  const shown = pending || busy || said === 'saved'
  const bad = gone || said === 'fix' || said === 'not_kept'
  const barWords = said === 'not_kept' ? words.not_kept : gone || said === 'fix' ? words.fix : words.unsaved
  const bar = shown && (
    <div className="wb-set-bar">
      {said === 'saved' && !pending && !busy ? (
        <div className="wb-notice wb-notice-ok" role="status">
          {words.saved}
        </div>
      ) : (
        <>
          {busy ? (
            <p>{words.unsaved}</p>
          ) : (
            <p className={bad ? 'wb-set-bad' : undefined} role={bad ? 'alert' : undefined}>
              {barWords}
            </p>
          )}
          <button type="button" className="wb-secondary" disabled={busy} onClick={discard}>
            {words.discard}
          </button>
          <button type="button" className="wb-primary" disabled={busy} onClick={save}>
            {busy ? words.saving : words.keep}
          </button>
        </>
      )}
    </div>
  )

  return (
    <SettingsPane after={bar}>
      <div className="wb-set-intro">
        <div>
          <h2>{words.p_rules}</h2>
          <p>{words.r_sub}</p>
        </div>
      </div>
      <section className="wb-set-card">
        <div className="wb-set-row wb-set-tall">
          <div>
            <b>{words.r_way}</b>
            <p>{words.r_way_sub}</p>
          </div>
          <fieldset className="wb-ways" aria-label={words.r_way}>
            {(['round_robin', 'least_busy'] as const).map((strategy) => (
              <label key={strategy} className={now.strategy === strategy ? 'wb-way wb-way-on' : 'wb-way'}>
                <input
                  type="radio"
                  name={way}
                  value={strategy}
                  checked={now.strategy === strategy}
                  disabled={busy}
                  onChange={() => edit({ strategy })}
                />
                <span>
                  <b>{strategy === 'round_robin' ? words.r_turns : words.r_few}</b>
                  <small>{strategy === 'round_robin' ? words.r_turns_sub : words.r_few_sub}</small>
                </span>
              </label>
            ))}
          </fieldset>
        </div>
        {numberRow('max')}
      </section>
      <section className="wb-set-card">
        {numberRow('reply')}
        {numberRow('idle')}
      </section>
      <section className="wb-set-card">
        <div className={wide ? 'wb-set-row' : 'wb-set-row wb-set-stack'}>
          <div>
            <b>{words.r_group}</b>
            <p>{words.r_group_sub}</p>
            {gone ? (
              <p className="wb-set-wrong">{words.r_gone}</p>
            ) : (
              now.group === null && <p className="wb-set-need">{words.r_need}</p>
            )}
          </div>
          <div className="wb-numbers wb-drop">
            <select
              ref={drop}
              aria-label={words.r_group}
              aria-invalid={gone || undefined}
              value={now.group === null ? '' : String(now.group)}
              disabled={busy}
              onChange={(event) => {
                if (event.target.value !== '') edit({ group: Number(event.target.value) })
              }}
            >
              {/* No going back to none once one is chosen. */}
              {now.group === null && (
                <option value="" disabled>
                  {words.r_pick}
                </option>
              )}
              {choices.map((group) => (
                <option key={group.id} value={String(group.id)}>
                  {group.name}
                </option>
              ))}
            </select>
            <Chevron />
          </div>
        </div>
        {numberRow('menu')}
      </section>
    </SettingsPane>
  )
}
