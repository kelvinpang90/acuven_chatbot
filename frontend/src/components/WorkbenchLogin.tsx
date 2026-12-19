import { useId, useRef, useState, type FormEvent } from 'react'
import { ApiError } from '../api'
import type { WorkbenchKey } from '../i18n/workbench'
import { LOGIN_LIMITS, logIn, type LoginFields, type WorkbenchSession } from '../workbenchApi'
import { SampleChat, Wires } from './WorkbenchArt'
import { Brand, Company, Controls, type Look } from './WorkbenchFrame'

// The workbench's sign-in (CHAT-TASK-092), after the boards login-desktop,
// login-phone and the state-* ones for its notices. From 1000 pixels wide the
// sample chat takes the left half; narrower, a strip of it sits above the form.
//
// What the person typed stays put whatever happens -- a language or theme
// switched, a failure -- except the password after a 401, which is the field
// most likely to be the wrong one. A notice is kept as its key, so it follows
// the language.

type Field = keyof LoginFields

const FIELDS: Field[] = ['tenant', 'username', 'password']

const LABELS: Record<Field, WorkbenchKey> = { tenant: 'company', username: 'user', password: 'pw' }

const AUTOCOMPLETE: Record<Field, string> = {
  tenant: 'organization',
  username: 'username',
  password: 'current-password',
}

type Notice = 'wrong' | 'locked' | 'crowded' | 'in_fail'

// Red for what went wrong, yellow for a wait (docs/design/workbench/README.md).
const TONE: Record<Notice, string> = {
  wrong: 'wb-notice wb-notice-err',
  locked: 'wb-notice wb-notice-err',
  in_fail: 'wb-notice wb-notice-err',
  crowded: 'wb-notice wb-notice-warn',
}

// The company ID that last signed in on this browser, to fill in next time.
// Only the ID: never the username, and never the password.
const TENANT_STORAGE_KEY = 'workbench_tenant'

function storedTenant(): string {
  try {
    return window.localStorage.getItem(TENANT_STORAGE_KEY) ?? ''
  } catch {
    return ''
  }
}

function rememberTenant(tenant: string): void {
  try {
    window.localStorage.setItem(TENANT_STORAGE_KEY, tenant)
  } catch {
    // A browser refusing storage still signs in; it just asks for the ID again.
  }
}

// Python's len(), which is what the backend measures with.
function codePoints(text: string): number {
  return [...text].length
}

// A 401 does not say which field was wrong, and neither does the page.
function failureNotice(failure: unknown): Notice {
  if (!(failure instanceof ApiError)) return 'in_fail'
  if (failure.status === 401) return 'wrong'
  if (failure.status === 429) return 'locked'
  if (failure.status === 503 && failure.message === 'login_busy') return 'crowded'
  return 'in_fail'
}

export default function WorkbenchLogin({
  look,
  onSignedIn,
}: {
  look: Look
  onSignedIn: (session: WorkbenchSession) => void
}) {
  const { t } = look
  const id = useId()
  const [values, setValues] = useState<LoginFields>(() => ({ tenant: storedTenant(), username: '', password: '' }))
  const [empty, setEmpty] = useState<Field[]>([])
  const [notice, setNotice] = useState<Notice | null>(null)
  const [busy, setBusy] = useState(false)
  // The button is disabled while a login is out, but a second Enter or click can
  // land before the page has drawn that; this one is set at once.
  const sending = useRef(false)

  function change(field: Field, value: string) {
    setValues((current) => ({ ...current, [field]: value }))
    setEmpty((current) => current.filter((name) => name !== field))
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (sending.current) return
    const given: LoginFields = {
      tenant: values.tenant.trim(),
      username: values.username.trim(),
      password: values.password,
    }
    const missing = FIELDS.filter((field) => given[field] === '')
    setEmpty(missing)
    if (missing.length > 0) {
      setNotice(null)
      return
    }
    // Longer than the backend takes is a login that cannot succeed. It is said
    // the way a 401 is, so the length is no clue to what an account looks like.
    if (FIELDS.some((field) => codePoints(given[field]) > LOGIN_LIMITS[field])) {
      setNotice('wrong')
      setValues((current) => ({ ...current, password: '' }))
      return
    }

    sending.current = true
    setBusy(true)
    setNotice(null)
    let session: WorkbenchSession
    try {
      session = await logIn(given)
    } catch (failure) {
      const said = failureNotice(failure)
      setNotice(said)
      if (said === 'wrong') setValues((current) => ({ ...current, password: '' }))
      sending.current = false
      setBusy(false)
      return
    }
    rememberTenant(given.tenant)
    onSignedIn(session)
  }

  return (
    <div className="wb-page wb-login">
      <section className="wb-hero wb-grid">
        <Wires name="hero" />
        <div className="wb-hero-top">
          <Brand size={44} />
        </div>
        <div className="wb-hero-body">
          <p className="wb-hero-title">{t.hero}</p>
          <SampleChat t={t} />
        </div>
        <div className="wb-hero-foot">
          <Company large />
        </div>
      </section>

      <div className="wb-side wb-grid">
        <header className="wb-bar">
          <Brand />
          <Controls look={look} />
        </header>
        <div className="wb-strip wb-grid">
          <Wires name="strip" />
          <SampleChat t={t} short />
        </div>
        <div className="wb-center">
          <main className="wb-login-card">
            <div className="wb-heads">
              <h1 className="wb-title">{t.in_h}</h1>
              <p className="wb-sub">{t.in_sub}</p>
            </div>
            <form className="wb-form" noValidate onSubmit={submit}>
              {notice && (
                <div className={TONE[notice]} role="alert">
                  {t[notice]}
                </div>
              )}
              {FIELDS.map((field) => {
                const input = `${id}-${field}`
                const missing = empty.includes(field)
                return (
                  <div className="wb-field" key={field}>
                    <label className="wb-label" htmlFor={input}>
                      {t[LABELS[field]]}
                    </label>
                    <input
                      id={input}
                      className="wb-input"
                      type={field === 'password' ? 'password' : 'text'}
                      autoComplete={AUTOCOMPLETE[field]}
                      autoCapitalize={field === 'password' ? undefined : 'none'}
                      spellCheck={false}
                      value={values[field]}
                      aria-invalid={missing || undefined}
                      aria-describedby={missing ? `${input}-error` : undefined}
                      onChange={(event) => change(field, event.target.value)}
                    />
                    {missing && (
                      <p className="wb-field-error" id={`${input}-error`} role="alert">
                        {t.empty}
                      </p>
                    )}
                  </div>
                )
              })}
              <button type="submit" className="wb-primary" disabled={busy}>
                {busy ? t.in_w : t.in_b}
              </button>
            </form>
          </main>
        </div>
        <footer className="wb-foot">
          <Company />
        </footer>
      </div>
    </div>
  )
}
