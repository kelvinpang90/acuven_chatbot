import { ApiError } from './api'

// The workbench's requests (CHAT-TASK-092, CHAT-TASK-104): reading the session,
// logging in and out, and changing one's password; fields, statuses and codes
// are backend/app/routers/workbench.py's. Since CHAT-TASK-106 also the list of
// conversations, whose are backend/app/routers/workbench_desk.py's.
//
// The session is a cookie the page cannot read, so nothing here holds it. No
// console token either: the workbench signs people in itself, and the director's
// token has no business on a page an agent opens. The anti-forgery token is
// passed in by the page, which keeps it in memory only. Nothing is sent twice on
// its own: a login or a change of password that may or may not have landed is
// not something to repeat behind the person's back.

const SESSION_PATH = '/api/workbench/session'
const PASSWORD_PATH = '/api/workbench/password'
const CONVERSATIONS_PATH = '/api/workbench/conversations'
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
export const PASSWORD_CHANGE_REQUIRED = 'password_change_required'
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

// -- the list of conversations (CHAT-TASK-106) ---------------------------------

/** A colleague, group or category: `Named` in app/workbench/views.py. */
export interface WorkbenchNamed {
  id: number
  name: string | null
}

/** A conversation as the list shows it: `Summary` in app/workbench/views.py. Moments carry their offset. */
export interface WorkbenchSummary {
  id: number
  channel_id: number
  // The customer's number, or a string of digits and letters when they hid it.
  customer_ref: string
  state: string
  via: string | null
  since: string | null
  hold: boolean
  last_message_at: string | null
  updated_at: string
  assignee: WorkbenchNamed | null
  assigned_at: string | null
  group: WorkbenchNamed | null
  waiting_for_group: boolean
  queued_at: string | null
  reply_due_at: string | null
  phone_touched: boolean
  assigning: boolean
}

/** A WhatsApp number to filter by: `ChannelChoice` in app/workbench/views.py. */
export interface WorkbenchChannel {
  id: number
  display_number: string
  assignment_enabled: boolean
}

/** One page of the list: `ConversationList` in app/workbench/views.py. */
export interface WorkbenchConversations {
  read_at: string
  conversations: WorkbenchSummary[]
  next_page: string | null
  channels: WorkbenchChannel[]
  groups: WorkbenchNamed[]
}

/** The list's `view`; `queue` is W-19's. */
export type WorkbenchView = 'all' | 'requested' | 'human' | 'mine'

export interface ConversationsQuery {
  view: WorkbenchView
  channel: number | null
  // A `next_page` given before, of the same view; null for the first page.
  cursor: string | null
}

type Fields = Record<string, unknown>

function isObject(value: unknown): value is Fields {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isId(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0
}

function isMoment(value: unknown): value is string {
  return typeof value === 'string' && !Number.isNaN(Date.parse(value))
}

function isNullable(value: unknown, test: (value: unknown) => boolean): boolean {
  return value === null || test(value)
}

function isString(value: unknown): value is string {
  return typeof value === 'string'
}

function isNamed(value: unknown): value is WorkbenchNamed {
  return isObject(value) && isId(value.id) && isNullable(value.name, isString)
}

function isSummary(given: unknown): given is WorkbenchSummary {
  if (!isObject(given)) return false
  return (
    isId(given.id) &&
    isId(given.channel_id) &&
    isString(given.customer_ref) &&
    isString(given.state) &&
    isNullable(given.via, isString) &&
    isNullable(given.since, isMoment) &&
    typeof given.hold === 'boolean' &&
    isNullable(given.last_message_at, isMoment) &&
    isMoment(given.updated_at) &&
    isNullable(given.assignee, isNamed) &&
    isNullable(given.assigned_at, isMoment) &&
    isNullable(given.group, isNamed) &&
    typeof given.waiting_for_group === 'boolean' &&
    isNullable(given.queued_at, isMoment) &&
    isNullable(given.reply_due_at, isMoment) &&
    typeof given.phone_touched === 'boolean' &&
    typeof given.assigning === 'boolean'
  )
}

function isChannel(value: unknown): value is WorkbenchChannel {
  return (
    isObject(value) &&
    isId(value.id) &&
    isString(value.display_number) &&
    typeof value.assignment_enabled === 'boolean'
  )
}

function isListOf<T>(value: unknown, test: (item: unknown) => item is T): value is T[] {
  return Array.isArray(value) && value.every(test)
}

// Only the fields named here are kept, so nothing the page was not meant to
// have rides along. Null when anything is missing or of another type.
function listed(body: unknown): WorkbenchConversations | null {
  if (!isObject(body)) return null
  const { read_at, conversations, next_page, channels, groups } = body
  if (
    !isMoment(read_at) ||
    !isListOf(conversations, isSummary) ||
    !isNullable(next_page, isString) ||
    !isListOf(channels, isChannel) ||
    !isListOf(groups, isNamed)
  ) {
    return null
  }
  const named = (item: WorkbenchNamed | null) => item && { id: item.id, name: item.name }
  return {
    read_at,
    conversations: conversations.map((item) => ({
      id: item.id,
      channel_id: item.channel_id,
      customer_ref: item.customer_ref,
      state: item.state,
      via: item.via,
      since: item.since,
      hold: item.hold,
      last_message_at: item.last_message_at,
      updated_at: item.updated_at,
      assignee: named(item.assignee),
      assigned_at: item.assigned_at,
      group: named(item.group),
      waiting_for_group: item.waiting_for_group,
      queued_at: item.queued_at,
      reply_due_at: item.reply_due_at,
      phone_touched: item.phone_touched,
      assigning: item.assigning,
    })),
    next_page: next_page as string | null,
    channels: channels.map(({ id, display_number, assignment_enabled }) => ({ id, display_number, assignment_enabled })),
    groups: groups.map(({ id, name }) => ({ id, name })),
  }
}

/**
 * One page of the list. A failure is an ApiError as the session's: the status
 * and the `detail` code, status 0 when the network failed, and UNREADABLE for
 * a 2xx that was not JSON or not a page of the list.
 */
export async function readConversations(query: ConversationsQuery): Promise<WorkbenchConversations> {
  const params = new URLSearchParams({ view: query.view })
  if (query.channel !== null) params.set('channel', String(query.channel))
  if (query.cursor !== null) params.set('cursor', query.cursor)
  let response: Response
  try {
    response = await fetch(`${CONVERSATIONS_PATH}?${params}`, {
      method: 'GET',
      credentials: 'same-origin',
      cache: 'no-store',
    })
  } catch {
    throw new ApiError(NO_ANSWER, 'network_error')
  }
  const body: unknown = await response.json().catch(() => undefined)
  if (!response.ok) {
    const detail = (body as { detail?: unknown } | undefined)?.detail
    throw new ApiError(response.status, typeof detail === 'string' ? detail : '')
  }
  const page = listed(body)
  if (page === null) throw new ApiError(response.status, UNREADABLE)
  return page
}
