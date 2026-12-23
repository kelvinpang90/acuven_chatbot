import type { WorkbenchLang } from '../i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT, type WorkbenchAssignText } from '../i18n/workbenchAssign'
import { clockTime, type WorkbenchEvent, type WorkbenchNamed } from '../workbenchApi'

// The assignment records among a chat's messages (CHAT-TASK-118), after the
// small grey lines of assign-desktop, assign-desktop-zh, assign-take,
// assign-timed-out, transfer-done and transfer-done-queue, and the table under
// "分配记录" in docs/design/workbench/README.md, which wins where a board says
// otherwise. Each record is written by the first row of the table that fits,
// in the words of workbenchAssign.ts; a kind, actor or reason the table does
// not name fits no row and is not written, and nothing is said of it.
//
// - A round begun by the system is the customer asking for a person, but not
//   when a reply from the phone has the same round and moment: the phone began it.
// - A record joining a queue right after one written as moving it to a group's
//   queue, in the same round at the same moment, is not written again.
// - `{who}` is the actor, `admin` for an admin number; `e_late`'s is the one
//   taken back. The one signed in, known by username as the list's tags know
//   them, is `you_s` opening the sentence and `you_o` within it, in Chinese with
//   no space either side. Any name a sentence wants and the record does not give
//   leaves the record unwritten. Names are shown as they are, never read as tags.
//
// The chat keeps every record any read of its latest page gave, by id, the
// later given of one id kept; the rules above go over all of them.

type Slot = 'who' | 'name' | 'group'

// A name to fill in: the one signed in, or words as they are; null when none was given.
type Filler = { you: true } | { text: string } | null

type Line = { key: keyof WorkbenchAssignText; fill: Partial<Record<Slot, Filler>> }

function person(named: WorkbenchNamed | null, username: string): Filler {
  const name = named?.name
  if (!name) return null
  return name === username ? { you: true } : { text: name }
}

function groupOf(named: WorkbenchNamed | null): Filler {
  return named?.name ? { text: named.name } : null
}

function samePerson(one: WorkbenchNamed | null, other: WorkbenchNamed | null): boolean {
  return one !== null && other !== null && one.id === other.id
}

function sameMoment(one: WorkbenchEvent, other: WorkbenchEvent): boolean {
  return one.round_no === other.round_no && Date.parse(one.created_at) === Date.parse(other.created_at)
}

/** The table's row for `event`, the first that fits; null for none. */
function lineOf(event: WorkbenchEvent, all: WorkbenchEvent[], username: string, words: WorkbenchAssignText): Line | null {
  const { kind, reason } = event
  const who = event.actor_kind === 'admin_number' ? { text: words.admin } : person(event.actor_account, username)
  const to = person(event.to_account, username)
  const from = person(event.from_account, username)
  switch (kind) {
    case 'round_started': {
      if (event.actor_kind !== 'system') return null
      const phoneFirst = all.some((other) => other.kind === 'phone_reply' && sameMoment(other, event))
      return phoneFirst ? null : { key: 'e_ask', fill: {} }
    }
    case 'menu_sent':
      return { key: 'e_menu', fill: {} }
    case 'group_set':
      return { key: 'e_group', fill: { group: groupOf(event.to_group) } }
    case 'queued':
      return { key: 'e_queue', fill: { group: groupOf(event.to_group) } }
    case 'assigned':
      if (event.actor_kind === 'auto') return { key: 'e_auto', fill: { name: to } }
      if (reason === 'claim' || reason === 'takeover') return { key: 'e_take', fill: { who } }
      if (samePerson(event.actor_account, event.to_account)) return { key: 'e_take', fill: { who } }
      return { key: 'e_assign', fill: { who, name: to } }
    case 'transferred':
      if (samePerson(event.actor_account, event.to_account)) return { key: 'e_take', fill: { who } }
      if (event.to_account !== null) return { key: 'e_move', fill: { who, name: to } }
      if (event.to_group !== null) return { key: 'e_move_q', fill: { who, group: groupOf(event.to_group) } }
      return null
    case 'reclaimed':
    case 'unassigned':
      if (kind === 'reclaimed' && reason === 'reply_timeout') return { key: 'e_late', fill: { who: from } }
      return { key: 'e_off', fill: { name: from } }
    case 'round_ended':
      if (reason === 'handback' || (reason === 'bot_command' && event.actor_kind === 'admin_number')) {
        return { key: 'e_back', fill: { who } }
      }
      return { key: 'e_end', fill: {} }
    default:
      return null
  }
}

// The sentence with its blanks filled at once, so that a name with `{name}` in
// it is not filled again; null when a blank has nothing to fill it.
function filled(template: string, fill: Line['fill'], lang: WorkbenchLang, words: WorkbenchAssignText): string | null {
  let missing = false
  const blanks = /(\s*)\{(who|name|group)\}(\s*)/g
  const text = template.replace(blanks, (_all: string, before: string, slot: Slot, after: string, at: number) => {
    const value = fill[slot]
    if (value === undefined || value === null) {
      missing = true
      return ''
    }
    if ('text' in value) return `${before}${value.text}${after}`
    const you = at === 0 && before === '' ? words.you_s : words.you_o
    return lang === 'zh' ? you : `${before}${you}${after}`
  })
  return missing ? null : text
}

/** What each record that is written says, by id. */
export function recordLines(events: WorkbenchEvent[], username: string, lang: WorkbenchLang): Map<number, string> {
  const words = WORKBENCH_ASSIGN_TEXT[lang]
  const all = [...events].sort((one, other) => one.id - other.id)
  const lines = new Map<number, string>()
  let last: { event: WorkbenchEvent; key: Line['key'] } | null = null
  for (const event of all) {
    const line = lineOf(event, all, username, words)
    if (line === null) continue
    if (line.key === 'e_queue' && last !== null && last.key === 'e_move_q' && sameMoment(last.event, event)) continue
    const text = filled(words[line.key], line.fill, lang, words)
    if (text === null) continue
    lines.set(event.id, text)
    last = { event, key: line.key }
  }
  return lines
}

/** The records shown, and those of the latest page read again: each id once, the later given kept, smallest first. */
export function joinRecords(shown: WorkbenchEvent[], given: WorkbenchEvent[] | null): WorkbenchEvent[] {
  if (given === null) return shown
  return [...new Map([...shown, ...given].map((event) => [event.id, event])).values()].sort(
    (one, other) => one.id - other.id,
  )
}

/** One record: centred small grey words, then ` · ` and the time, which does not break. Not said to a screen reader as it comes. */
export function AssignRecord({ text, at, lang }: { text: string; at: string; lang: WorkbenchLang }) {
  return (
    <div className="wb-event" aria-live="off">
      {`${text} · `}
      <time dateTime={at}>{clockTime(new Date(at), lang)}</time>
    </div>
  )
}
