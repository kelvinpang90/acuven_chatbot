import { useEffect, useRef, useState } from 'react'
import type { WorkbenchLang, WorkbenchText } from '../i18n/workbench'
import { WORKBENCH_INBOX_TEXT } from '../i18n/workbenchInbox'
import { WORKBENCH_SETTINGS_TEXT } from '../i18n/workbenchSettings'
import WorkbenchGroups from './WorkbenchGroups'

// The supervisor's settings (CHAT-TASK-120), after the boards groups-desktop,
// groups-desktop-zh, groups-phone, settings-menu-phone, settings-loading and
// settings-load-failed, and the README's rules for the settings.
//
// Drawn by the page over the inbox, which stays where it was underneath
// (WorkbenchHome.tsx). From 1000 pixels, under the page's own header, a column
// on the left picks the part and the part's own column, at most 760 pixels,
// scrolls on the right. Narrower, the whole page: a header of its own with the
// back button and `set`, the parts in a row under it, and the part under them;
// the back button goes back to the chats and has the focus on opening.
//
// The parts shown are those done: the groups for now. Assignment comes before
// them (CHAT-TASK-121), and is then the one shown on opening; the topics after
// (CHAT-TASK-124). A part is drawn afresh each time it is picked, and so read
// again; what it read for the one before is dropped.

/** The parts of the settings, in order; the first is shown on opening. */
type Part = 'p_groups'

const PARTS: Part[] = ['p_groups']

export default function WorkbenchSettings({
  lang,
  t,
  wide,
  onBack,
  onLost,
}: {
  lang: WorkbenchLang
  t: WorkbenchText
  wide: boolean
  /** Back to the chats, as they were. */
  onBack: () => void
  /** True when the page has taken the failure to read in hand. */
  onLost: (failure: unknown) => boolean
}) {
  const words = WORKBENCH_SETTINGS_TEXT[lang]
  const inbox = WORKBENCH_INBOX_TEXT[lang]
  const [part, setPart] = useState<Part>(PARTS[0])
  const back = useRef<HTMLButtonElement>(null)

  // Narrow, the menu that opened this is gone: the focus goes to the back
  // button. On opening only; a window narrowed later keeps the focus where it is.
  const opening = useRef(wide)
  useEffect(() => {
    if (!opening.current) back.current?.focus()
  }, [])

  const body = (
    <main className="wb-set-right">
      <div className="wb-set-pane">
        <div className="wb-set-inner">
          {part === 'p_groups' && <WorkbenchGroups key={part} lang={lang} t={t} onLost={onLost} />}
        </div>
      </div>
    </main>
  )

  if (wide) {
    return (
      <div className="wb-settings">
        <nav className="wb-set-side" aria-label={words.set}>
          <h1>{words.set}</h1>
          {PARTS.map((each) => (
            <button
              key={each}
              type="button"
              aria-current={each === part ? 'true' : undefined}
              onClick={() => setPart(each)}
            >
              {words[each]}
            </button>
          ))}
        </nav>
        {body}
      </div>
    )
  }
  return (
    <div className="wb-settings wb-settings-phone">
      <header className="wb-chat-head">
        <button ref={back} type="button" className="wb-back" aria-label={inbox.back} title={inbox.back} onClick={onBack}>
          <BackArrow />
        </button>
        <div className="wb-chat-heads">
          <h1>{words.set}</h1>
        </div>
      </header>
      <div className="wb-set-parts">
        <div className="wb-tabs" role="group" aria-label={words.set}>
          {PARTS.map((each) => (
            <button key={each} type="button" aria-pressed={each === part} onClick={() => setPart(each)}>
              {words[each]}
            </button>
          ))}
        </div>
      </div>
      {body}
    </div>
  )
}

/** A part being read (settings-loading): the same bones for every part. */
export function SettingsBones() {
  const line = (index: number) => (
    <div key={index} className="wb-set-row">
      <div>
        <span className="wb-bone" style={{ display: 'block', width: 150, height: 16 }} />
        <span className="wb-bone" style={{ display: 'block', width: '78%', height: 12, marginTop: 9 }} />
      </div>
      <span className="wb-bone" style={{ width: 84, height: 40 }} />
    </div>
  )
  return (
    <div className="wb-set-bones" aria-busy="true">
      <span className="wb-bone" style={{ width: 'min(420px, 100%)', height: 18 }} />
      {[3, 2, 2].map((rows, card) => (
        <section key={card} className="wb-set-card">
          {Array.from({ length: rows }, (_, index) => line(index))}
        </section>
      ))}
    </div>
  )
}

/** A part not read (settings-load-failed): set_bad, bad_sub and Try again. */
export function SettingsBad({ lang, t, onRetry }: { lang: WorkbenchLang; t: WorkbenchText; onRetry: () => void }) {
  return (
    <div className="wb-blank">
      <h2>{WORKBENCH_SETTINGS_TEXT[lang].set_bad}</h2>
      <p>{WORKBENCH_INBOX_TEXT[lang].bad_sub}</p>
      <button type="button" className="wb-secondary" onClick={onRetry}>
        {t.retry}
      </button>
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
