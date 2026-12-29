import { useEffect, useId, useRef, useState } from 'react'
import type { WorkbenchText } from '../i18n/workbench'
import type { WorkbenchInboxText } from '../i18n/workbenchInbox'
import { readTemplates, type WorkbenchTemplate as Template } from '../workbenchApi'
import { squeezed, tooLong, type ReplyDesk } from './WorkbenchReply'

// Sending a template (CHAT-TASK-112), after the boards template-desktop,
// template-phone and template-none, the rules in docs/design/workbench/README.md
// and DESIGN_WORKBENCH.md's D-29 and D-31.
//
// The browser's own modal dialog, so the focus stays in it; Esc, the close
// button and Cancel close it, and nothing else. In the middle of the page from
// 1000 pixels, against the bottom edge narrower. On opening, the templates the
// conversation may send are read (D-29), every time: a skeleton meanwhile; not
// read, bad_sub and Try again; a 404, 401 or 403 password_change_required is the
// chat's (`onRefused`), as on reading it; none at all, template-none.
//
// The first template is chosen to start with, and each of its blanks has a field
// of its own, at most 1024 characters, counted in code points, the rest not
// taken. What is written is kept by its place when another template is chosen.
// A blank goes, and shows, trimmed and with each run of white space inside it one
// space, the five the backend's strip() takes besides \s counting (squeezed):
// the backend refuses line breaks, tabs and runs of spaces in one. The preview
// fills every blank at once, so that `{{2}}` written in one stays as it is;
// one not filled in is shown as its placeholder. Filled in past 4096 characters,
// too_long, and it cannot go. Sent with a blank empty, nothing goes, and tpl_need
// is under each such one. Sent, the dialog closes and the reply is the desk's,
// which holds it among the messages as it holds a reply in words.

/** The most a blank takes, in code points: Meta's, as the backend counts it. */
export const BLANK_MAX = 1024

// A placeholder as the backend takes it: a number from 1, no leading 0, in double braces.
const PLACEHOLDER = /\{\{([1-9][0-9]*)\}\}/g

/** `body` with each placeholder its blank, at once; one beyond them, or empty, as it is. */
export function filledIn(body: string, blanks: string[]): string {
  return body.replace(PLACEHOLDER, (whole: string, number: string) => blanks[Number(number) - 1] || whole)
}

function cut(text: string): string {
  const points = [...text]
  return points.length > BLANK_MAX ? points.slice(0, BLANK_MAX).join('') : text
}

type Loaded = { kind: 'loading' } | { kind: 'failed' } | { kind: 'ready'; templates: Template[] }

export default function WorkbenchTemplate({
  id,
  desk,
  busy,
  resend,
  t,
  words,
  onClose,
  onRefused,
}: {
  id: number
  desk: ReplyDesk
  /** A reply on its way in the conversation: nothing more goes meanwhile. */
  busy: boolean
  /** The reply not sent that this sends again, under its key; null for a new one. */
  resend: number | null
  t: WorkbenchText
  words: WorkbenchInboxText
  onClose: () => void
  /** True when the failure to read the templates has been taken in hand, the chat gone or the page moving on. */
  onRefused: (failure: unknown) => boolean
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const fields = useRef<HTMLDivElement>(null)
  const refusedRef = useRef(onRefused)
  const [attempt, setAttempt] = useState(0)
  const [loaded, setLoaded] = useState<Loaded>({ kind: 'loading' })
  const [chosen, setChosen] = useState(0)
  // What is written in each blank, by its place, whichever template is chosen.
  const [blanks, setBlanks] = useState<string[]>([])
  // Send pressed: the blanks still empty say so.
  const [tried, setTried] = useState(false)
  const title = useId()
  const group = useId()

  useEffect(() => {
    refusedRef.current = onRefused
  })

  useEffect(() => {
    const shown = dialog.current
    if (shown && !shown.open) shown.showModal()
  }, [])

  useEffect(() => {
    let current = true
    readTemplates(id).then(
      (templates) => {
        if (current) setLoaded({ kind: 'ready', templates })
      },
      (failure: unknown) => {
        if (current && !refusedRef.current(failure)) setLoaded({ kind: 'failed' })
      },
    )
    return () => {
      current = false
    }
  }, [id, attempt])

  function retry() {
    setLoaded({ kind: 'loading' })
    setAttempt((count) => count + 1)
  }

  function write(index: number, text: string) {
    setBlanks((now) => {
      const next = [...now]
      while (next.length < index) next.push('')
      next[index] = cut(text)
      return next
    })
  }

  const templates = loaded.kind === 'ready' ? loaded.templates : []
  const template: Template | undefined = templates[chosen] ?? templates[0]
  const params = template ? Array.from({ length: template.slot_count }, (_, index) => squeezed(blanks[index] ?? '')) : []
  const text = template ? filledIn(template.body, params) : ''
  const long = tooLong(text)
  const empty = params.map((param) => param === '')

  function send() {
    if (template === undefined || busy || long) return
    setTried(true)
    const first = empty.indexOf(true)
    if (first !== -1) {
      fields.current?.querySelectorAll('input')[first]?.focus()
      return
    }
    if (desk.sendTemplate(id, { id: template.id, params }, text, resend)) onClose()
  }

  return (
    <dialog ref={dialog} className="wb-menu wb-template" aria-labelledby={title} onClose={onClose}>
      <div className="wb-sheet">
        <div className="wb-sheet-head">
          <h2 id={title} className="wb-sheet-title">
            {words.tpl_h}
          </h2>
          <button type="button" className="wb-close" aria-label={words.close} title={words.close} onClick={onClose}>
            <Cross />
          </button>
        </div>
        {loaded.kind === 'loading' && (
          <div className="wb-tpl-bones" aria-busy="true">
            <span className="wb-bone" style={{ width: '100%', height: 44 }} />
            <span className="wb-bone" style={{ width: '100%', height: 44 }} />
            <span className="wb-bone" style={{ width: '100%', height: 96 }} />
          </div>
        )}
        {loaded.kind === 'failed' && (
          <div className="wb-blank">
            <p>{words.bad_sub}</p>
            <button type="button" className="wb-secondary" onClick={retry}>
              {t.retry}
            </button>
          </div>
        )}
        {loaded.kind === 'ready' && template === undefined && (
          <>
            <div className="wb-blank">
              <h2>{words.tpl_none}</h2>
              <p>{words.tpl_none_sub}</p>
            </div>
            <div className="wb-ends">
              <button type="button" className="wb-secondary" onClick={onClose}>
                {words.close}
              </button>
            </div>
          </>
        )}
        {template !== undefined && (
          <>
            <fieldset className="wb-choices" aria-labelledby={title}>
              {templates.map((each, index) => (
                <label key={each.id} className={each === template ? 'wb-choice wb-choice-on' : 'wb-choice'}>
                  <input type="radio" name={group} checked={each === template} onChange={() => setChosen(index)} />
                  <span className="wb-choice-name">{each.name}</span>
                  <span className="wb-choice-lang">{each.language}</span>
                </label>
              ))}
            </fieldset>
            {params.length > 0 && (
              <div ref={fields} className="wb-blanks">
                {params.map((_, index) => {
                  const need = tried && empty[index]
                  const field = `${group}-blank-${index}`
                  return (
                    <div key={index} className="wb-field">
                      <label className="wb-label" htmlFor={field}>
                        {words.tpl_val.replaceAll('{n}', String(index + 1))}
                      </label>
                      <input
                        id={field}
                        className="wb-input"
                        value={blanks[index] ?? ''}
                        aria-invalid={need}
                        aria-describedby={need ? `${field}-need` : undefined}
                        onChange={(event) => write(index, event.target.value)}
                      />
                      {need && (
                        <p id={`${field}-need`} className="wb-field-error">
                          {words.tpl_need}
                        </p>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
            <div className="wb-preview">
              <span className="wb-preview-says">{words.tpl_pre}</span>
              <div className="wb-preview-bubble">{text}</div>
            </div>
            {long && (
              <div className="wb-notice wb-notice-err" role="alert">
                {words.too_long}
              </div>
            )}
            <div className="wb-ends">
              <button type="button" className="wb-secondary" onClick={onClose}>
                {t.cancel}
              </button>
              {/* Not `disabled`, which would take the focus from whoever pressed it. */}
              <button type="button" className="wb-send" aria-disabled={busy || long} onClick={send}>
                {words.tpl_send}
              </button>
            </div>
          </>
        )}
      </div>
    </dialog>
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
