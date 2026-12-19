import { useId, useRef, useState, type FormEvent } from 'react'
import { ApiError } from '../api'
import type { WorkbenchKey } from '../i18n/workbench'
import {
  BAD_CURRENT_PASSWORD,
  CSRF_FAILED,
  CURRENT_PASSWORD_MAX,
  NEW_PASSWORD_MAX,
  NEW_PASSWORD_MIN,
  NO_ANSWER,
  UNREADABLE,
  WEAK_PASSWORD,
  changePassword,
  type WorkbenchSession,
} from '../workbenchApi'
import { NoticeBox, SidePage, type Look, type Notice } from './WorkbenchFrame'

// Changing one's password (CHAT-TASK-104), after the boards first-password-*,
// password-* and state-password-*. Two ways in: forced, right after signing in
// with a temporary password, where the only ways out are a new password and
// signing out; and from the shell's button, where Cancel goes back.
//
// The page checks what it can before sending anything, and says each problem
// under its field: the first rule broken, in the order below, per field. The
// passwords are taken as typed -- no spaces trimmed, no length cut -- so that
// nothing pasted is quietly changed.
//
// What went wrong decides what is kept. A wrong current password empties that
// field; a session ended goes to the sign-in; a session swapped in another tab
// empties all three and reads the session again; and anything that may have
// landed -- no answer, a 5xx, an answer the page cannot read -- is said as
// unsure, never as not changed, with everything kept. Nothing is sent again on
// its own.

type Field = 'current' | 'next' | 'again'

type Values = Record<Field, string>

type Problems = Partial<Record<Field, WorkbenchKey>>

const EMPTY: Values = { current: '', next: '', again: '' }

// Python's len(), which is what the backend measures with.
function codePoints(text: string): number {
  return [...text].length
}

function problems(values: Values, username: string): Problems {
  const found: Problems = {}
  const { current, next, again } = values
  if (current === '') found.current = 'empty'
  else if (codePoints(current) > CURRENT_PASSWORD_MAX) found.current = 'bad'

  const length = codePoints(next)
  if (next === '') found.next = 'empty'
  else if (length < NEW_PASSWORD_MIN) found.next = 'short'
  else if (length > NEW_PASSWORD_MAX) found.next = 'long'
  else if (next.toLowerCase() === username.toLowerCase()) found.next = 'same_user'
  // The backend lets this one by, but a temporary password set again is no change.
  else if (next === current) found.next = 'same_old'

  if (again === '') found.again = 'empty'
  else if (again !== next) found.again = 'differ'
  return found
}

function isUnsure(failure: unknown): boolean {
  if (!(failure instanceof ApiError)) return true
  return failure.status === NO_ANSWER || failure.status >= 500 || failure.message === UNREADABLE
}

export default function WorkbenchPassword({
  look,
  session,
  forced,
  brought = null,
  onChanged,
  onExpired,
  onSessionChanged,
  onCancel,
  onSignOut,
}: {
  look: Look
  session: WorkbenchSession
  forced: boolean
  brought?: Notice | null
  onChanged: () => void
  onExpired: () => void
  onSessionChanged: () => void
  onCancel: () => void
  /** Resolves true once the page has moved on, false when signing out could not be confirmed. */
  onSignOut: () => Promise<boolean>
}) {
  const { t } = look
  const id = useId()
  const [values, setValues] = useState<Values>(EMPTY)
  const [errors, setErrors] = useState<Problems>({})
  const [notice, setNotice] = useState<Notice | null>(brought)
  const [busy, setBusy] = useState<'save' | 'out' | null>(null)
  // Set at once, before the disabled buttons are drawn: one request at a time.
  const sending = useRef(false)

  const labels: Record<Field, WorkbenchKey> = { current: forced ? 'temp' : 'cur', next: 'new', again: 'again' }
  const autocomplete: Record<Field, string> = {
    current: 'current-password',
    next: 'new-password',
    again: 'new-password',
  }

  function change(field: Field, value: string) {
    setValues((current) => ({ ...current, [field]: value }))
    setErrors((current) => ({ ...current, [field]: undefined }))
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (sending.current) return
    const found = problems(values, session.username)
    setErrors(found)
    if (Object.values(found).some(Boolean)) {
      setNotice(null)
      return
    }

    sending.current = true
    setBusy('save')
    setNotice(null)
    try {
      await changePassword(session.csrf_token, { current_password: values.current, new_password: values.next })
    } catch (failure) {
      sending.current = false
      setBusy(null)
      if (failure instanceof ApiError && failure.status === 401) {
        setValues(EMPTY)
        onExpired()
      } else if (failure instanceof ApiError && failure.status === 403 && failure.message === CSRF_FAILED) {
        setValues(EMPTY)
        onSessionChanged()
      } else if (failure instanceof ApiError && failure.status === 403 && failure.message === BAD_CURRENT_PASSWORD) {
        setValues((current) => ({ ...current, current: '' }))
        setErrors({ current: 'bad' })
      } else if (failure instanceof ApiError && failure.status === 422 && failure.message === WEAK_PASSWORD) {
        setErrors({ next: 'rule' })
      } else {
        setNotice(isUnsure(failure) ? 'unsure' : 'not_saved')
      }
      return
    }
    setValues(EMPTY)
    onChanged()
  }

  async function signOut() {
    if (sending.current) return
    sending.current = true
    setBusy('out')
    setNotice(null)
    const moved = await onSignOut()
    if (moved) return
    sending.current = false
    setBusy(null)
    setNotice('not_out')
  }

  return (
    <SidePage look={look}>
      <div className="wb-heads">
        <h1 className="wb-title">{forced ? t.first_h : t.ch_h}</h1>
        <p className="wb-sub">{forced ? t.first_sub : t.ch_sub}</p>
      </div>
      <form className="wb-form" noValidate onSubmit={submit}>
        {notice && <NoticeBox t={t} notice={notice} />}
        {(['current', 'next', 'again'] as const).map((field) => {
          const input = `${id}-${field}`
          const error = errors[field]
          const described = [field === 'next' ? `${input}-rule` : '', error ? `${input}-error` : '']
            .filter(Boolean)
            .join(' ')
          return (
            <div className="wb-field" key={field}>
              <label className="wb-label" htmlFor={input}>
                {t[labels[field]]}
              </label>
              <input
                id={input}
                className="wb-input"
                type="password"
                autoComplete={autocomplete[field]}
                spellCheck={false}
                value={values[field]}
                aria-invalid={error ? true : undefined}
                aria-describedby={described || undefined}
                onChange={(event) => change(field, event.target.value)}
              />
              {field === 'next' && (
                <p className="wb-hint" id={`${input}-rule`}>
                  {t.rule}
                </p>
              )}
              {error && (
                <p className="wb-field-error" id={`${input}-error`} role="alert">
                  {t[error]}
                </p>
              )}
            </div>
          )
        })}
        <div className="wb-actions">
          <button type="submit" className="wb-primary" disabled={busy !== null}>
            {t.save}
          </button>
          {forced ? (
            <button type="button" className="wb-secondary" disabled={busy !== null} onClick={signOut}>
              {t.out}
            </button>
          ) : (
            <button type="button" className="wb-secondary" disabled={busy !== null} onClick={onCancel}>
              {t.cancel}
            </button>
          )}
        </div>
      </form>
    </SidePage>
  )
}
