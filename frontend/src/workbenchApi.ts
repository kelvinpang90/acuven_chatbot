import { ApiError } from './api'

// The workbench's requests (CHAT-TASK-092, CHAT-TASK-104): reading the session,
// logging in and out, and changing one's password; fields, statuses and codes
// are backend/app/routers/workbench.py's.
//
// The session is a cookie the page cannot read, so nothing here holds it. No
// console token either: the workbench signs people in itself, and the director's
// token has no business on a page an agent opens. The anti-forgery token is
// passed in by the page, which keeps it in memory only. Nothing is sent twice on
// its own: a login or a change of password that may or may not have landed is
// not something to repeat behind the person's back.

const SESSION_PATH = '/api/workbench/session'
const PASSWORD_PATH = '/api/workbench/password'
const CSRF_HEADER = 'X-CSRF-Token'

export type WorkbenchRole = 'agent' | 'supervisor'

/** Who is signed in. Mirrors `_described` in the router; the login answers with the same. */
export interface WorkbenchSession {
  username: string
  role: WorkbenchRole
  must_change_password: boolean
  expires_at: string
  // Kept in memory only, for the requests that change something (CHAT-TASK-104).
  csrf_token: string
}

export interface LoginFields {
  tenant: string
  username: string
  password: string
}

/** The most characters each field takes, counted in code points: LOGIN_FIELDS in the router. */
export const LOGIN_LIMITS: Record<keyof LoginFields, number> = { tenant: 64, username: 64, password: 256 }

/** In code points: PASSWORD_FIELDS in the router, and auth's 12 to 128 for a new one. */
export const CURRENT_PASSWORD_MAX = 256
export const NEW_PASSWORD_MIN = 12
export const NEW_PASSWORD_MAX = 128

export interface PasswordFields {
  current_password: string
  new_password: string
}

/** The codes the page tells apart; the rest it treats alike. */
export const CSRF_FAILED = 'csrf_failed'
export const BAD_CURRENT_PASSWORD = 'bad_current_password'
export const WEAK_PASSWORD = 'weak_password'

/** The status an ApiError carries when no answer came at all. */
export const NO_ANSWER = 0

/** The code an ApiError carries for an answer that was not the session it should have been. */
export const UNREADABLE = 'unreadable_answer'

function described(body: unknown): WorkbenchSession | null {
  if (typeof body !== 'object' || body === null) return null
  const given = body as Record<string, unknown>
  const { username, role, must_change_password, expires_at, csrf_token } = given
  if (
    typeof username !== 'string' ||
    (role !== 'agent' && role !== 'supervisor') ||
    typeof must_change_password !== 'boolean' ||
    typeof expires_at !== 'string' ||
    typeof csrf_token !== 'string'
  ) {
    return null
  }
  return { username, role: role as WorkbenchRole, must_change_password, expires_at, csrf_token }
}

// A failure is an ApiError with the status and the `detail` code: status 0 when
// the network failed, and UNREADABLE for a 2xx that was not JSON or not a
// session. Telling them apart is the page's business, not this module's.
async function sessionRequest(init: RequestInit): Promise<WorkbenchSession> {
  let response: Response
  try {
    response = await fetch(SESSION_PATH, { ...init, credentials: 'same-origin', cache: 'no-store' })
  } catch {
    throw new ApiError(NO_ANSWER, 'network_error')
  }
  const body: unknown = await response.json().catch(() => undefined)
  if (!response.ok) {
    const detail = (body as { detail?: unknown } | undefined)?.detail
    throw new ApiError(response.status, typeof detail === 'string' ? detail : '')
  }
  const session = described(body)
  if (session === null) throw new ApiError(response.status, UNREADABLE)
  return session
}

/** The session the cookie stands for; 401 not_authenticated without one, 404 when the workbench is off. */
export function readSession(): Promise<WorkbenchSession> {
  return sessionRequest({ method: 'GET' })
}

/** Log in. Without the JSON media type the backend answers 415 to everybody. */
export function logIn(fields: LoginFields): Promise<WorkbenchSession> {
  return sessionRequest({
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ tenant: fields.tenant, username: fields.username, password: fields.password }),
  })
}

// A request answered 204 with no body when it worked. Status 0 when the network
// failed; UNREADABLE for any other 2xx, and for a failure without a code.
async function emptyRequest(path: string, init: RequestInit): Promise<void> {
  let response: Response
  try {
    response = await fetch(path, { ...init, credentials: 'same-origin', cache: 'no-store' })
  } catch {
    throw new ApiError(NO_ANSWER, 'network_error')
  }
  if (response.status === 204) return
  const body: unknown = await response.json().catch(() => undefined)
  const detail = (body as { detail?: unknown } | undefined)?.detail
  if (!response.ok && typeof detail === 'string') throw new ApiError(response.status, detail)
  throw new ApiError(response.status, UNREADABLE)
}

/** Log out: 204, or 401 when the session had ended already, 403 csrf_failed when the token is not its. */
export function logOut(csrfToken: string): Promise<void> {
  return emptyRequest(SESSION_PATH, { method: 'DELETE', headers: { [CSRF_HEADER]: csrfToken } })
}

/** Change one's own password: 204, else 403 bad_current_password, 422 weak_password, 401, 403 csrf_failed... */
export function changePassword(csrfToken: string, fields: PasswordFields): Promise<void> {
  return emptyRequest(PASSWORD_PATH, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', [CSRF_HEADER]: csrfToken },
    body: JSON.stringify({ current_password: fields.current_password, new_password: fields.new_password }),
  })
}
