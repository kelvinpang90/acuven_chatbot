import { ApiError } from './api'
import type { WorkbenchLang } from './i18n/workbench'

// The workbench's requests (CHAT-TASK-092, CHAT-TASK-104): reading the session,
// logging in and out, and changing one's password; fields, statuses and codes
// are backend/app/routers/workbench.py's. Since CHAT-TASK-106 also the list of
// conversations, and since CHAT-TASK-107 one conversation, whose are
// backend/app/routers/workbench_desk.py's; with them, how the inbox writes the
// numbers and moments they carry, which the list and the chat share. Since
// CHAT-TASK-108 the changes too, and the reads the page makes by itself, which
// wait 15 seconds for an answer and no longer. Since CHAT-TASK-109 a reply,
// whose rules are backend/app/routers/workbench_actions.py's, and the moment
// the conversation's 24-hour window closes. Since CHAT-TASK-110 the replies
// not sent that the conversation gives. Since CHAT-TASK-111 handing a
// conversation back to the AI. Since CHAT-TASK-112 the templates a conversation
// may send, and sending one. Since CHAT-TASK-113 the team the changes give, and
// going online or away. Since CHAT-TASK-114 the list's queue, by group. Since
// CHAT-TASK-115 taking a chat, and of a conversation's records the fields the
// chat reads to tell a chat taken back for want of a reply. Since CHAT-TASK-116
// the team, and transferring or assigning a chat to a colleague. Since
// CHAT-TASK-117 transferring one to a group. Since CHAT-TASK-118 the fields of a
// record the chat writes among the messages. Since CHAT-TASK-119 the notices:
// how many are unread, as the changes give it, a page of them, and one marked read.
// Since CHAT-TASK-120 the supervisor's groups, whose are
// backend/app/routers/workbench_manage.py's. Since CHAT-TASK-121 the
// assignment's settings, read and saved. Since CHAT-TASK-122 a group created,
// renamed and deleted, and the categories read. Since CHAT-TASK-123 a group's
// members given whole, and the username of the session last given. Since
// CHAT-TASK-124 the categories whole, and a category created, changed and deleted.
// Since CHAT-TASK-127 the CRM user the session's account is bound to, and
// logging in with the one-time token the CRM signed. Since CHAT-TASK-129 the
// changes' `held` and `gone`. Since CHAT-TASK-150 a message's original: what
// the conversation says of it, where it is, and whether it is still there.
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
const CHANGES_PATH = '/api/workbench/changes'
const PRESENCE_PATH = '/api/workbench/presence'
const TEAM_PATH = '/api/workbench/team'
const NOTICES_PATH = '/api/workbench/notices'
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
  // The CRM user the account is bound to, null for none (CHAT-TASK-126): only compared, never shown.
  crm_user_ref: string | null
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
  const { username, role, must_change_password, expires_at, csrf_token, crm_user_ref } = given
  if (
    typeof username !== 'string' ||
    (role !== 'agent' && role !== 'supervisor') ||
    typeof must_change_password !== 'boolean' ||
    typeof expires_at !== 'string' ||
    typeof csrf_token !== 'string' ||
    !('crm_user_ref' in given) ||
    (crm_user_ref !== null && typeof crm_user_ref !== 'string')
  ) {
    return null
  }
  return {
    username,
    role: role as WorkbenchRole,
    must_change_password,
    expires_at,
    csrf_token,
    crm_user_ref: crm_user_ref as string | null,
  }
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
  signedInName = session.username
  return session
}

// The username of the session last given, by a read of it or the login: every
// session the page holds comes through here (CHAT-TASK-123).
let signedInName: string | null = null

/** Who is signed in, by username, as the session last given says; null before any. */
export function signedInUsername(): string | null {
  return signedInName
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

// -- logging in from the CRM (CHAT-TASK-127) --------------------------------------

/** What logging in from the CRM gives: the session, and the conversation to open, null for none. */
export interface CrmLogin {
  session: WorkbenchSession
  open_conversation: number | null
}

/**
 * Log in with the CRM's one-time token, the body that one field, as JSON, and
 * no anti-forgery header: there is no session yet. 401 and 422 for a token
 * refused, 429 locked out, 404 when the workbench is off; no answer within
 * ANSWER_WAIT_MS, or none at all, status 0, and a 2xx that is not the session
 * with its `open_conversation` UNREADABLE. Nothing is sent again here: the
 * token works once, and may have been used by a request whose answer was lost.
 */
export async function logInFromCrm(token: string): Promise<CrmLogin> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), ANSWER_WAIT_MS)
  try {
    let response: Response
    try {
      response = await fetch(`${SESSION_PATH}/crm`, {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token }),
        signal: controller.signal,
      })
    } catch {
      throw new ApiError(NO_ANSWER, 'network_error')
    }
    const body: unknown = await response.json().catch(() => undefined)
    if (controller.signal.aborted) throw new ApiError(NO_ANSWER, 'network_error')
    if (!response.ok) {
      const detail = isObject(body) ? body.detail : undefined
      throw new ApiError(response.status, typeof detail === 'string' ? detail : '')
    }
    const session = described(body)
    const opening = isObject(body) ? body.open_conversation : undefined
    if (session === null || !isObject(body) || !('open_conversation' in body) || !isNullable(opening, isId)) {
      throw new ApiError(response.status, UNREADABLE)
    }
    signedInName = session.username
    return { session, open_conversation: opening as number | null }
  } finally {
    window.clearTimeout(timer)
  }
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

/** The list's `view`; `queue` is W-19's (CHAT-TASK-114). */
export type WorkbenchView = 'all' | 'requested' | 'human' | 'mine' | 'queue'

export interface ConversationsQuery {
  view: WorkbenchView
  // Not sent with the queue, which goes by group instead.
  channel: number | null
  // The queue's group; null, or absent, for all of them. Sent with the queue only.
  group?: number | null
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

function summaryOf(item: WorkbenchSummary): WorkbenchSummary {
  const named = (given: WorkbenchNamed | null) => given && { id: given.id, name: given.name }
  return {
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
  }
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
  return {
    read_at,
    conversations: conversations.map(summaryOf),
    next_page: next_page as string | null,
    channels: channels.map(({ id, display_number, assignment_enabled }) => ({ id, display_number, assignment_enabled })),
    groups: groups.map(({ id, name }) => ({ id, name })),
  }
}

/** How long a read the page makes by itself waits for an answer (CHAT-TASK-108). */
export const ANSWER_WAIT_MS = 15_000

/**
 * For a read the page makes by itself: dropped when `signal` aborts, the page
 * having gone, and given up on after `wait` milliseconds without an answer.
 * Either is a failure with status 0, as no network is.
 */
export interface Waiting {
  signal?: AbortSignal
  wait?: number
}

// A read of the workbench: the answer's body, or an ApiError as the session's,
// the status and the `detail` code, status 0 when the network failed. The wait
// is a timer and not AbortSignal.timeout, which the page tests' clock cannot move.
async function readBody(path: string, { signal, wait }: Waiting = {}): Promise<{ status: number; body: unknown }> {
  const controller = new AbortController()
  const abort = () => controller.abort()
  signal?.addEventListener('abort', abort)
  if (signal?.aborted) abort()
  const timer = wait === undefined ? undefined : window.setTimeout(abort, wait)
  try {
    let response: Response
    try {
      response = await fetch(path, {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
        signal: controller.signal,
      })
    } catch {
      throw new ApiError(NO_ANSWER, 'network_error')
    }
    const body: unknown = await response.json().catch(() => undefined)
    if (controller.signal.aborted) throw new ApiError(NO_ANSWER, 'network_error')
    if (!response.ok) {
      const detail = (body as { detail?: unknown } | undefined)?.detail
      throw new ApiError(response.status, typeof detail === 'string' ? detail : '')
    }
    return { status: response.status, body }
  } finally {
    window.clearTimeout(timer)
    signal?.removeEventListener('abort', abort)
  }
}

/**
 * One page of the list. A failure is an ApiError as the session's: the status
 * and the `detail` code, status 0 when the network failed, and UNREADABLE for
 * a 2xx that was not JSON or not a page of the list.
 */
export async function readConversations(
  query: ConversationsQuery,
  waiting: Waiting = {},
): Promise<WorkbenchConversations> {
  const params = new URLSearchParams({ view: query.view })
  if (query.view === 'queue') {
    if (query.group != null) params.set('group', String(query.group))
  } else if (query.channel !== null) {
    params.set('channel', String(query.channel))
  }
  if (query.cursor !== null) params.set('cursor', query.cursor)
  const { status, body } = await readBody(`${CONVERSATIONS_PATH}?${params}`, waiting)
  const page = listed(body)
  if (page === null) throw new ApiError(status, UNREADABLE)
  return page
}

// -- one conversation (CHAT-TASK-107) --------------------------------------------

/** One message: `Message` in app/workbench/views.py. `agent` is the colleague who sent it from the workbench. */
export interface WorkbenchMessage {
  id: number
  // `user` is the customer's; anything else is ours.
  role: string
  body: string
  source: string
  created_at: string
  agent: WorkbenchNamed | null
  // Its original (CHAT-TASK-150), null for none: an answer without the field
  // is taken as none, and so is one of a kind or status not known. As read
  // here it is always given.
  media?: WorkbenchMedia | null
}

/** The kinds of an original: KINDS in app/services/message_media.py. */
export const MEDIA_KINDS = ['image', 'video', 'audio', 'document', 'sticker'] as const
export type WorkbenchMediaKind = (typeof MEDIA_KINDS)[number]

/** The statuses of an original: `message_media.status` in the backend's migration 0012. */
export const MEDIA_STATUSES = ['pending', 'stored', 'failed', 'too_large', 'expired'] as const
export type WorkbenchMediaStatus = (typeof MEDIA_STATUSES)[number]

/** A message's original as the conversation gives it: `MessageMedia` in app/workbench/views.py. */
export interface WorkbenchMedia {
  kind: WorkbenchMediaKind
  // The customer's file name; null when there is none.
  filename: string | null
  bytes: number | null
  status: WorkbenchMediaStatus
  // Whether the page may show or play it in place, as the backend judged its first bytes.
  inline: boolean
}

/** One of the viewer's own replies not sent, of the last 24 hours (D-31): `UnsentReply` in app/workbench/views.py. */
export interface WorkbenchUnsent {
  id: number
  idempotency_key: string
  body: string | null
  status: 'pending' | 'failed' | 'unknown'
  created_at: string
}

/**
 * One assignment record: `Event` in app/workbench/views.py, with only the
 * fields the chat reads: to tell a chat taken back for want of a reply
 * (CHAT-TASK-115), and to write each among the messages (CHAT-TASK-118). Its
 * kind, actor and reason are taken as any text: one not known is not shown.
 */
export interface WorkbenchEvent {
  id: number
  round_no: number
  kind: string
  from_account: WorkbenchNamed | null
  to_account: WorkbenchNamed | null
  to_group: WorkbenchNamed | null
  actor_kind: string
  actor_account: WorkbenchNamed | null
  reason: string | null
  created_at: string
}

/** A conversation and a page of its messages, oldest first: `ConversationDetail` in app/workbench/views.py. */
export interface WorkbenchDetail {
  summary: WorkbenchSummary
  messages: WorkbenchMessage[]
  has_older: boolean
  // The assignment records, oldest first; null on a page further back.
  events: WorkbenchEvent[] | null
  // When the 24-hour window closes (D-30); null when the customer has not
  // written, and on a page further back, where it means nothing.
  window_closes_at: string | null
  // The viewer's replies not sent (CHAT-TASK-110), oldest first; null on a page further back.
  unsent: WorkbenchUnsent[] | null
}

// A message's original as given: null for none, absent too, and for one of a
// kind or status not known, so that the message shows as one without; undefined
// for one that is not an original at all.
function mediaOf(value: unknown): WorkbenchMedia | null | undefined {
  if (value === undefined || value === null) return null
  if (!isObject(value)) return undefined
  const { kind, filename, bytes, status, inline } = value
  if (!isNullable(filename, isString) || !isNullable(bytes, isCount) || typeof inline !== 'boolean') return undefined
  const kinds: readonly unknown[] = MEDIA_KINDS
  const statuses: readonly unknown[] = MEDIA_STATUSES
  if (!kinds.includes(kind) || !statuses.includes(status)) return null
  return {
    kind: kind as WorkbenchMediaKind,
    filename: filename as string | null,
    bytes: bytes as number | null,
    status: status as WorkbenchMediaStatus,
    inline,
  }
}

function isMessage(value: unknown): value is WorkbenchMessage {
  return (
    isObject(value) &&
    isId(value.id) &&
    isString(value.role) &&
    isString(value.body) &&
    isString(value.source) &&
    isMoment(value.created_at) &&
    isNullable(value.agent, isNamed) &&
    mediaOf(value.media) !== undefined
  )
}

const UNSENT_STATUSES = ['pending', 'failed', 'unknown']

function isUnsent(value: unknown): value is WorkbenchUnsent {
  return (
    isObject(value) &&
    isId(value.id) &&
    isString(value.idempotency_key) &&
    isNullable(value.body, isString) &&
    UNSENT_STATUSES.includes(value.status as string) &&
    isMoment(value.created_at)
  )
}

function isEvent(value: unknown): value is WorkbenchEvent {
  return (
    isObject(value) &&
    isId(value.id) &&
    isCount(value.round_no) &&
    isString(value.kind) &&
    isNullable(value.from_account, isNamed) &&
    isNullable(value.to_account, isNamed) &&
    isNullable(value.to_group, isNamed) &&
    isString(value.actor_kind) &&
    isNullable(value.actor_account, isNamed) &&
    isNullable(value.reason, isString) &&
    isMoment(value.created_at)
  )
}

function detailed(body: unknown): WorkbenchDetail | null {
  if (!isObject(body)) return null
  const { summary, messages, has_older, events, window_closes_at, unsent } = body
  if (
    !isSummary(summary) ||
    !isListOf(messages, isMessage) ||
    typeof has_older !== 'boolean' ||
    !isNullable(events, (value) => isListOf(value, isEvent)) ||
    !isNullable(window_closes_at, isMoment) ||
    !isNullable(unsent, (value) => isListOf(value, isUnsent))
  ) {
    return null
  }
  const replies = unsent as WorkbenchUnsent[] | null
  const records = events as WorkbenchEvent[] | null
  const named = (given: WorkbenchNamed | null) => given && { id: given.id, name: given.name }
  return {
    summary: summaryOf(summary),
    messages: messages.map(({ id, role, body: text, source, created_at, agent, media }) => ({
      id,
      role,
      body: text,
      source,
      created_at,
      agent: agent && { id: agent.id, name: agent.name },
      media: mediaOf(media) ?? null,
    })),
    has_older,
    events:
      records &&
      records.map((record) => ({
        id: record.id,
        round_no: record.round_no,
        kind: record.kind,
        from_account: named(record.from_account),
        to_account: named(record.to_account),
        to_group: named(record.to_group),
        actor_kind: record.actor_kind,
        actor_account: named(record.actor_account),
        reason: record.reason,
        created_at: record.created_at,
      })),
    window_closes_at: window_closes_at as string | null,
    unsent:
      replies &&
      replies.map(({ id, idempotency_key, body: text, status, created_at }) => ({
        id,
        idempotency_key,
        body: text,
        status,
        created_at,
      })),
  }
}

/**
 * One conversation. Read because the person opened it or paged back, it goes
 * without `background`, so the backend counts it as something they did; read
 * again by the page itself, following a change, with `background` (D-32).
 * `before`, a message's id, reads the page before it. A failure is as the
 * list's: 404 not_found for one not there or no longer seen.
 */
export async function readConversation(
  id: number,
  before: number | null,
  { background = false, ...waiting }: Waiting & { background?: boolean } = {},
): Promise<WorkbenchDetail> {
  const params = new URLSearchParams()
  if (before !== null) params.set('before', String(before))
  if (background) params.set('background', '1')
  const query = params.toString()
  const { status, body } = await readBody(`${CONVERSATIONS_PATH}/${id}${query === '' ? '' : `?${query}`}`, waiting)
  const detail = detailed(body)
  if (detail === null) throw new ApiError(status, UNREADABLE)
  return detail
}

// -- a message's original (CHAT-TASK-150) -----------------------------------------

/** Where the original of message `messageId` of conversation `id` is; with `download`, given as a file to keep. */
export function mediaAddress(id: number, messageId: number, download = false): string {
  return `${CONVERSATIONS_PATH}/${id}/messages/${messageId}/media${download ? '?download=1' : ''}`
}

// What a request of its first byte answers when the original is there: the
// byte, the whole of it from a server that takes no Range, and an empty file.
const THERE = [200, 206, 416]

/**
 * Whether the original is still there: one request of its first byte alone,
 * which no one counts as an operation. Resolved when it is; else an ApiError
 * with the status and the `detail` code, 401 and 403 password_change_required
 * among them, which are the page's; no answer within ANSWER_WAIT_MS, or none at
 * all, status 0. Nothing is asked again here.
 */
export async function checkOriginal(id: number, messageId: number): Promise<void> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), ANSWER_WAIT_MS)
  try {
    let response: Response
    try {
      response = await fetch(mediaAddress(id, messageId), {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { Range: 'bytes=0-0' },
        signal: controller.signal,
      })
    } catch {
      throw new ApiError(NO_ANSWER, 'network_error')
    }
    if (THERE.includes(response.status)) {
      // Not the file itself: a server that took no Range would send all of it.
      await response.body?.cancel().catch(() => undefined)
      return
    }
    const body: unknown = await response.json().catch(() => undefined)
    if (controller.signal.aborted) throw new ApiError(NO_ANSWER, 'network_error')
    const detail = isObject(body) ? body.detail : undefined
    throw new ApiError(response.status, typeof detail === 'string' ? detail : '')
  } finally {
    window.clearTimeout(timer)
  }
}

// -- the changes (CHAT-TASK-108) -------------------------------------------------

/** A colleague as the changes give them: `Colleague` in app/workbench/desk.py. */
export interface WorkbenchColleague {
  id: number
  username: string
  // `online` or `away`.
  presence: string
  in_hand: number
}

/**
 * What changed since the moment given back: GET /changes. Of the answer the
 * page keeps what it follows now, the team since CHAT-TASK-113, the notices
 * unread since CHAT-TASK-119, and since CHAT-TASK-129 the conversations held
 * that the viewer no longer sees.
 */
export interface WorkbenchChanges {
  // To give back as `since` next time, as it is.
  read_at: string
  // Empty when `too_many`.
  conversations: WorkbenchSummary[]
  too_many: boolean
  colleagues: WorkbenchColleague[]
  unread_notices: number
  // Of the ids given as `held`, those not seen now; given when `too_many` too.
  gone: number[]
}

/** The most ids `held` takes (DESIGN_CRM_LINK.md 6.3). */
export const HELD_MOST = 200

function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function isColleague(value: unknown): value is WorkbenchColleague {
  return (
    isObject(value) &&
    isId(value.id) &&
    isString(value.username) &&
    isString(value.presence) &&
    isCount(value.in_hand)
  )
}

function changed(body: unknown): WorkbenchChanges | null {
  if (!isObject(body)) return null
  const { read_at, conversations, too_many, colleagues, unread_notices, marked_seen, gone } = body
  if (
    !isMoment(read_at) ||
    !isListOf(conversations, isSummary) ||
    typeof too_many !== 'boolean' ||
    !isListOf(colleagues, isColleague) ||
    !isCount(unread_notices) ||
    typeof marked_seen !== 'boolean' ||
    !isListOf(gone, isId)
  ) {
    return null
  }
  return {
    read_at,
    conversations: conversations.map(summaryOf),
    too_many,
    colleagues: colleagues.map(({ id, username, presence, in_hand }) => ({ id, username, presence, in_hand })),
    unread_notices,
    gone: [...gone],
  }
}

/**
 * The changes since `since`, a `read_at` given before, sent encoded, its `+`
 * included; `held`, the ids of the conversations the page has in hand on
 * channels that may be linked to the CRM, joined by commas, and not sent when
 * there are none. A failure is as the list's; an answer without `gone`, or
 * with one that is not a list of ids, UNREADABLE.
 */
export async function readChanges(since: string, held: number[], waiting: Waiting = {}): Promise<WorkbenchChanges> {
  const params = new URLSearchParams({ since })
  if (held.length > 0) params.set('held', held.join(','))
  const { status, body } = await readBody(`${CHANGES_PATH}?${params}`, waiting)
  const changes = changed(body)
  if (changes === null) throw new ApiError(status, UNREADABLE)
  return changes
}

/** What one answer told: the summaries it gave, and whether there were too many to give. */
export interface Heard {
  summaries: WorkbenchSummary[]
  tooMany: boolean
  // Given by the answer to something the person did, a reply say, and not by
  // the list's own reads: the list merges these too (CHAT-TASK-109).
  answered?: boolean
  // Given by a round of the changes only (CHAT-TASK-113): the team it gave,
  // and the feed's `mark` taken just before it was asked.
  colleagues?: WorkbenchColleague[]
  asked?: number
  // Given by a round of the changes only (CHAT-TASK-119): how many notices are unread.
  notices?: number
  // Given by a round of the changes only (CHAT-TASK-129): the ids held that are no longer seen.
  gone?: number[]
}

/**
 * The list asks for the changes and the chat open follows them: one round, one
 * answer, told to each part of the page that listens, as it comes.
 */
export interface ChangesFeed {
  listen: (hear: (heard: Heard) => void) => () => void
  tell: (heard: Heard) => void
  /** The server's `read_at` last given, by its clock and not this machine's; null before the list is read. */
  readAt: string | null
  /** One more at each call, for the page's life: what came before what, a round asked or a status changed. */
  mark: () => number
  /** The channel of each conversation the chat has read, which never changes: for `held` (CHAT-TASK-129). */
  channelOf: Map<number, number>
}

export function changesFeed(): ChangesFeed {
  const listeners = new Set<(heard: Heard) => void>()
  let marks = 0
  return {
    mark: () => {
      marks += 1
      return marks
    },
    listen(hear) {
      listeners.add(hear)
      return () => {
        listeners.delete(hear)
      }
    },
    tell(heard) {
      for (const hear of [...listeners]) hear(heard)
    },
    readAt: null,
    channelOf: new Map(),
  }
}

// -- a reply (CHAT-TASK-109) -----------------------------------------------------

/** How long a reply waits for its answer: past it, it is taken as none. */
export const REPLY_WAIT_MS = 30_000

/** What came of a reply kept: `status` in the answer. */
export type ReplyStatus = 'sent' | 'failed' | 'unknown'

export interface ReplyDone {
  status: ReplyStatus
  // The conversation as it is after; null when the backend could not read it.
  summary: WorkbenchSummary | null
}

/** An operation refused, with the `detail` code and the summary the refusal gave, if any. */
export class Refusal extends ApiError {
  summary: WorkbenchSummary | null
  constructor(status: number, code: string, summary: WorkbenchSummary | null) {
    super(status, code)
    this.summary = summary
  }
}

function givenSummary(body: unknown): WorkbenchSummary | null {
  return isObject(body) && isSummary(body.summary) ? summaryOf(body.summary) : null
}

// An operation on a conversation, POST /conversations/{id}/<name>: `json` as
// its body, or none at all, and then no media type either. The answer's status
// and body when it is a 2xx; else a Refusal, a 5xx included; no answer within
// `wait`, REPLY_WAIT_MS unless said, or none at all, is an ApiError with status 0.
async function act(
  csrfToken: string,
  id: number,
  name: string,
  json?: object,
  wait = REPLY_WAIT_MS,
): Promise<{ status: number; body: unknown }> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), wait)
  try {
    let response: Response
    try {
      response = await fetch(`${CONVERSATIONS_PATH}/${id}/${name}`, {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
        headers:
          json === undefined ? { [CSRF_HEADER]: csrfToken } : { 'Content-Type': 'application/json', [CSRF_HEADER]: csrfToken },
        ...(json === undefined ? {} : { body: JSON.stringify(json) }),
        signal: controller.signal,
      })
    } catch {
      throw new ApiError(NO_ANSWER, 'network_error')
    }
    const body: unknown = await response.json().catch(() => undefined)
    if (controller.signal.aborted) throw new ApiError(NO_ANSWER, 'network_error')
    if (!response.ok) {
      const detail = isObject(body) ? body.detail : undefined
      throw new Refusal(response.status, typeof detail === 'string' ? detail : '', givenSummary(body))
    }
    return { status: response.status, body }
  } finally {
    window.clearTimeout(timer)
  }
}

/**
 * Reply `text`, under the idempotency key `key` (D-18): the same key sent
 * again sends nothing twice. A 200 is what came of it; a refusal is a Refusal,
 * its status and code, a 5xx included; no answer within REPLY_WAIT_MS, or none
 * at all, is an ApiError with status 0, and a 200 that is not a reply's answer
 * one with UNREADABLE. Nothing is sent again here.
 */
export async function sendReply(csrfToken: string, id: number, text: string, key: string): Promise<ReplyDone> {
  const { status: code, body } = await act(csrfToken, id, 'reply', { text, key })
  return replyDone(code, body)
}

// A 200 to a reply or a template: what came of it, or UNREADABLE.
function replyDone(code: number, body: unknown): ReplyDone {
  const status = isObject(body) ? body.status : undefined
  if (status !== 'sent' && status !== 'failed' && status !== 'unknown') throw new ApiError(code, UNREADABLE)
  return { status: status as ReplyStatus, summary: givenSummary(body) }
}

// -- handing back (CHAT-TASK-111) ------------------------------------------------

/** The code of a refusal to hand back a conversation that has no round: it is with the AI already. */
export const NO_ROUND = 'no_round'

/**
 * Hand the conversation back to the AI, without a body. A 200 is done, with
 * the summary as it is after, null when the backend could not read it; a
 * refusal is a Refusal, and no answer as a reply's. Nothing is sent again here.
 */
export async function handBack(csrfToken: string, id: number): Promise<WorkbenchSummary | null> {
  const { body } = await act(csrfToken, id, 'handback')
  return givenSummary(body)
}

// -- taking a chat (CHAT-TASK-115) -----------------------------------------------

/** The code of a claim refused because someone has the chat: who, the refusal's summary says. */
export const ALREADY_ASSIGNED = 'already_assigned'

/**
 * Take the conversation, without a body. A 200 is done, with the summary as it
 * is after, null when the backend could not read it; one that gives no summary
 * field, or one not a summary, is an ApiError with UNREADABLE. A refusal is a
 * Refusal; no answer within ANSWER_WAIT_MS, or none at all, an ApiError with
 * status 0. Nothing is sent again here.
 */
export async function claim(csrfToken: string, id: number): Promise<WorkbenchSummary | null> {
  const { status, body } = await act(csrfToken, id, 'claim', undefined, ANSWER_WAIT_MS)
  return summaryAnswer(status, body)
}

// A 200 that is to give the summary: it, null when the backend could not read
// it; no summary field, or one not a summary, is UNREADABLE.
function summaryAnswer(status: number, body: unknown): WorkbenchSummary | null {
  if (!isObject(body) || !('summary' in body) || !isNullable(body.summary, isSummary)) {
    throw new ApiError(status, UNREADABLE)
  }
  return givenSummary(body)
}

// -- transferring and assigning (CHAT-TASK-116) ------------------------------------

/** A colleague as the team gives them: `Member` in app/workbench/desk.py. */
export interface WorkbenchMember {
  id: number
  username: string
  role: string
  // Acuven's own staff, marked as such.
  platform_staff: boolean
  // `online` or `away`.
  presence: string
  in_hand: number
  groups: WorkbenchNamed[]
}

/** The codes of a transfer or an assignment refused that the page tells apart. */
export const NOT_HOLDER = 'not_holder'
export const TARGET_IS_ASSIGNEE = 'target_is_assignee'
export const TARGET_DISABLED = 'target_disabled'
export const TARGET_EXPIRED = 'target_expired'
export const TARGET_NOT_FOUND = 'target_not_found'
export const GROUP_NOT_FOUND = 'group_not_found'

function isMember(value: unknown): value is WorkbenchMember {
  return (
    isObject(value) &&
    isId(value.id) &&
    isString(value.username) &&
    isString(value.role) &&
    typeof value.platform_staff === 'boolean' &&
    isString(value.presence) &&
    isCount(value.in_hand) &&
    isListOf(value.groups, isNamed)
  )
}

/**
 * The team, as the backend gives it, in its order: read each time the person
 * opens the dialog to transfer or assign, which does not count as an
 * operation. A failure is as the list's.
 */
export async function readTeam(waiting: Waiting = {}): Promise<WorkbenchMember[]> {
  const { status, body } = await readBody(TEAM_PATH, waiting)
  const members = isObject(body) ? body.members : undefined
  if (!isListOf(members, isMember)) throw new ApiError(status, UNREADABLE)
  return members.map(({ id, username, role, platform_staff, presence, in_hand, groups }) => ({
    id,
    username,
    role,
    platform_staff,
    presence,
    in_hand,
    groups: groups.map((group) => ({ id: group.id, name: group.name })),
  }))
}

/**
 * Transfer the conversation, the one signed in's, to the colleague `accountId`:
 * the body that one field, as JSON. Answered as taking a chat is, and nothing
 * is sent again here.
 */
export async function transfer(csrfToken: string, id: number, accountId: number): Promise<WorkbenchSummary | null> {
  const { status, body } = await act(csrfToken, id, 'transfer', { account_id: accountId }, ANSWER_WAIT_MS)
  return summaryAnswer(status, body)
}

/**
 * Transfer the conversation to the group `groupId`, its queue: the body that
 * one field, an agent's and a supervisor's alike. Answered as `transfer` is.
 */
export async function transferToGroup(csrfToken: string, id: number, groupId: number): Promise<WorkbenchSummary | null> {
  const { status, body } = await act(csrfToken, id, 'transfer', { group_id: groupId }, ANSWER_WAIT_MS)
  return summaryAnswer(status, body)
}

/** Assign the conversation, a supervisor, to the colleague `accountId`, themselves included; as `transfer`. */
export async function assign(csrfToken: string, id: number, accountId: number): Promise<WorkbenchSummary | null> {
  const { status, body } = await act(csrfToken, id, 'assign', { account_id: accountId }, ANSWER_WAIT_MS)
  return summaryAnswer(status, body)
}

// -- templates (CHAT-TASK-112) ---------------------------------------------------

/** One template the conversation may send (D-29): `Template` in app/workbench/views.py. Its blanks are `{{1}}` on. */
export interface WorkbenchTemplate {
  id: number
  name: string
  language: string
  body: string
  slot_count: number
}

/** The codes of a template refused as it was chosen: sent again as it is, it would be refused again. */
export const TEMPLATE_NOT_AVAILABLE = 'template_not_available'
export const TEMPLATE_PARAMS_INVALID = 'template_params_invalid'

function isTemplate(value: unknown): value is WorkbenchTemplate {
  return (
    isObject(value) &&
    isId(value.id) &&
    isString(value.name) &&
    isString(value.language) &&
    isString(value.body) &&
    isCount(value.slot_count)
  )
}

/**
 * The templates the conversation may send, read when the person wants one
 * (D-29), and so without `background`: the backend counts it as something they
 * did. A failure is as the list's: 404 not_found for a conversation not seen.
 */
export async function readTemplates(id: number): Promise<WorkbenchTemplate[]> {
  const { status, body } = await readBody(`${CONVERSATIONS_PATH}/${id}/templates`)
  const templates = isObject(body) ? body.templates : undefined
  if (!isListOf(templates, isTemplate)) throw new ApiError(status, UNREADABLE)
  return templates.map(({ id: given, name, language, body: text, slot_count }) => ({
    id: given,
    name,
    language,
    body: text,
    slot_count,
  }))
}

/**
 * Send the template `templateId` with `params`, its blanks in order, under the
 * idempotency key `key`, the window open or not. Answered as a reply is, and
 * nothing is sent again here.
 */
export async function sendTemplate(
  csrfToken: string,
  id: number,
  templateId: number,
  params: string[],
  key: string,
): Promise<ReplyDone> {
  const { status: code, body } = await act(csrfToken, id, 'template', { template_id: templateId, params, key })
  return replyDone(code, body)
}

// -- online or away (CHAT-TASK-113) ----------------------------------------------

/** Whether chats come to the one signed in by themselves (5.8). */
export type WorkbenchPresence = 'online' | 'away'

/**
 * Go online or away: PUT /presence, its body the one field. A 200 is the
 * presence as it now is, `openings` not read; a refusal is an ApiError with
 * its status and code, a 5xx included; no answer within ANSWER_WAIT_MS, or
 * none at all, one with status 0, and a 2xx that gives no presence one with
 * UNREADABLE. Nothing is sent again here.
 */
export async function setPresence(csrfToken: string, presence: WorkbenchPresence): Promise<WorkbenchPresence> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), ANSWER_WAIT_MS)
  try {
    let response: Response
    try {
      response = await fetch(PRESENCE_PATH, {
        method: 'PUT',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/json', [CSRF_HEADER]: csrfToken },
        body: JSON.stringify({ presence }),
        signal: controller.signal,
      })
    } catch {
      throw new ApiError(NO_ANSWER, 'network_error')
    }
    const body: unknown = await response.json().catch(() => undefined)
    if (controller.signal.aborted) throw new ApiError(NO_ANSWER, 'network_error')
    if (!response.ok) {
      const detail = isObject(body) ? body.detail : undefined
      throw new ApiError(response.status, typeof detail === 'string' ? detail : '')
    }
    const now = isObject(body) ? body.presence : undefined
    if (now !== 'online' && now !== 'away') throw new ApiError(response.status, UNREADABLE)
    return now
  } finally {
    window.clearTimeout(timer)
  }
}

// -- the notices (CHAT-TASK-119) -------------------------------------------------

/**
 * One of the viewer's notices (5.10): `Notice` in app/workbench/desk.py. Its
 * kind is taken as any text: one not known is not shown.
 */
export interface WorkbenchNotice {
  id: number
  kind: string
  conversation_id: number | null
  group: WorkbenchNamed | null
  // The colleague it is about.
  subject: WorkbenchNamed | null
  created_at: string
  read_at: string | null
}

/** A page of notices, the largest id first: `NoticePage` in app/workbench/desk.py. */
export interface WorkbenchNotices {
  notices: WorkbenchNotice[]
  // The id to page back from; null on the last.
  next_before: number | null
}

function isNotice(value: unknown): value is WorkbenchNotice {
  return (
    isObject(value) &&
    isId(value.id) &&
    isString(value.kind) &&
    isNullable(value.conversation_id, isId) &&
    isNullable(value.group, isNamed) &&
    isNullable(value.subject, isNamed) &&
    isMoment(value.created_at) &&
    isNullable(value.read_at, isMoment)
  )
}

/**
 * A page of the notices, from the newest or, with `before`, from before that
 * notice's id; which is no operation. A failure is as the list's.
 */
export async function readNotices(before: number | null, waiting: Waiting = {}): Promise<WorkbenchNotices> {
  const query = before === null ? '' : `?${new URLSearchParams({ before: String(before) })}`
  const { status, body } = await readBody(`${NOTICES_PATH}${query}`, waiting)
  const notices = isObject(body) ? body.notices : undefined
  const next = isObject(body) ? body.next_before : undefined
  if (!isListOf(notices, isNotice) || !isNullable(next, isId)) throw new ApiError(status, UNREADABLE)
  const named = (given: WorkbenchNamed | null) => given && { id: given.id, name: given.name }
  return {
    notices: notices.map((notice) => ({
      id: notice.id,
      kind: notice.kind,
      conversation_id: notice.conversation_id,
      group: named(notice.group),
      subject: named(notice.subject),
      created_at: notice.created_at,
      read_at: notice.read_at,
    })),
    next_before: next as number | null,
  }
}

/**
 * Mark the notice read, without a body: 204. A refusal is an ApiError with its
 * status and code, 404 not_found for one not the viewer's; no answer within
 * ANSWER_WAIT_MS, or none at all, one with status 0, and any other 2xx one with
 * UNREADABLE. Nothing is sent again here.
 */
export async function markNoticeRead(csrfToken: string, id: number): Promise<void> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), ANSWER_WAIT_MS)
  try {
    let response: Response
    try {
      response = await fetch(`${NOTICES_PATH}/${id}/read`, {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { [CSRF_HEADER]: csrfToken },
        signal: controller.signal,
      })
    } catch {
      throw new ApiError(NO_ANSWER, 'network_error')
    }
    if (response.status === 204) return
    const body: unknown = await response.json().catch(() => undefined)
    if (controller.signal.aborted) throw new ApiError(NO_ANSWER, 'network_error')
    const detail = isObject(body) ? body.detail : undefined
    if (!response.ok && typeof detail === 'string') throw new ApiError(response.status, detail)
    throw new ApiError(response.status, UNREADABLE)
  } finally {
    window.clearTimeout(timer)
  }
}

// -- the supervisor's settings (CHAT-TASK-120) -----------------------------------

const GROUPS_PATH = '/api/workbench/groups'

/** A member of a group: `id`, `username`, and whether the account is on. */
export interface WorkbenchGroupMember {
  id: number
  username: string
  enabled: boolean
}

/** A group as GET /groups gives it (backend/app/routers/workbench_manage.py). */
export interface WorkbenchGroup {
  id: number
  name: string
  // Whether it is the default group.
  default: boolean
  members: WorkbenchGroupMember[]
}

function isGroupMember(value: unknown): value is WorkbenchGroupMember {
  return isObject(value) && isId(value.id) && isString(value.username) && typeof value.enabled === 'boolean'
}

function isGroup(value: unknown): value is WorkbenchGroup {
  return (
    isObject(value) &&
    isId(value.id) &&
    isString(value.name) &&
    typeof value.default === 'boolean' &&
    isListOf(value.members, isGroupMember)
  )
}

/**
 * The groups and their members, in the backend's order: read each time the
 * supervisor opens them, which is no operation. A failure is as the list's,
 * UNREADABLE for an answer with a field missing or of another type.
 */
export async function readGroups(waiting: Waiting = {}): Promise<WorkbenchGroup[]> {
  const { status, body } = await readBody(GROUPS_PATH, waiting)
  const groups = isObject(body) ? body.groups : undefined
  if (!isListOf(groups, isGroup)) throw new ApiError(status, UNREADABLE)
  return groups.map(groupOf)
}

function groupOf(group: WorkbenchGroup): WorkbenchGroup {
  return {
    id: group.id,
    name: group.name,
    default: group.default,
    members: group.members.map(({ id, username, enabled }) => ({ id, username, enabled })),
  }
}

// -- the groups' changes and the categories (CHAT-TASK-122) ------------------------

const CATEGORIES_PATH = '/api/workbench/categories'

/** The codes of a group's change refused that the page tells apart. */
export const NOT_FOUND = 'not_found'
export const NAME_TAKEN = 'name_taken'
export const DEFAULT_GROUP = 'default_group'
export const GROUP_HAS_CATEGORIES = 'group_has_categories'
export const NO_DEFAULT_GROUP = 'no_default_group'

/** A category as GET /categories gives it, and its changes answer (CHAT-TASK-124). */
export interface WorkbenchCategory {
  id: number
  name: string
  // Null when there is none.
  description: string | null
  group: { id: number; name: string }
  position: number
}

function isCategory(value: unknown): value is WorkbenchCategory {
  return (
    isObject(value) &&
    isId(value.id) &&
    isString(value.name) &&
    isNullable(value.description, isString) &&
    isObject(value.group) &&
    isId(value.group.id) &&
    isString(value.group.name) &&
    typeof value.position === 'number' &&
    Number.isSafeInteger(value.position)
  )
}

/**
 * The categories, in the menu's order: read with the groups, which is no
 * operation. A failure is as the list's, UNREADABLE for an answer with a field
 * missing or of another type.
 */
export async function readCategories(waiting: Waiting = {}): Promise<WorkbenchCategory[]> {
  const { status, body } = await readBody(CATEGORIES_PATH, waiting)
  const categories = isObject(body) ? body.categories : undefined
  if (!isListOf(categories, isCategory)) throw new ApiError(status, UNREADABLE)
  return categories.map(categoryOf)
}

function categoryOf(category: WorkbenchCategory): WorkbenchCategory {
  return {
    id: category.id,
    name: category.name,
    description: category.description,
    group: { id: category.group.id, name: category.group.name },
    position: category.position,
  }
}

// A change of the groups, or since CHAT-TASK-124 the categories: `json` as its body, or none at all, and then no media
// type either. The status and body of a 2xx; else an ApiError with its status
// and code, a 5xx included; no answer within ANSWER_WAIT_MS, or none at all,
// one with status 0.
async function manage(
  csrfToken: string,
  method: string,
  path: string,
  json?: object,
): Promise<{ status: number; body: unknown }> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), ANSWER_WAIT_MS)
  try {
    let response: Response
    try {
      response = await fetch(path, {
        method,
        credentials: 'same-origin',
        cache: 'no-store',
        headers:
          json === undefined ? { [CSRF_HEADER]: csrfToken } : { 'Content-Type': 'application/json', [CSRF_HEADER]: csrfToken },
        ...(json === undefined ? {} : { body: JSON.stringify(json) }),
        signal: controller.signal,
      })
    } catch {
      throw new ApiError(NO_ANSWER, 'network_error')
    }
    if (response.status === 204) return { status: 204, body: undefined }
    const body: unknown = await response.json().catch(() => undefined)
    if (controller.signal.aborted) throw new ApiError(NO_ANSWER, 'network_error')
    if (!response.ok) {
      const detail = isObject(body) ? body.detail : undefined
      throw new ApiError(response.status, typeof detail === 'string' ? detail : '')
    }
    return { status: response.status, body }
  } finally {
    window.clearTimeout(timer)
  }
}

// A 2xx that is to be the group: it, or UNREADABLE.
function groupAnswer(status: number, body: unknown): WorkbenchGroup {
  if (!isGroup(body)) throw new ApiError(status, UNREADABLE)
  return groupOf(body)
}

/**
 * Create a group named `name`, the body that one field: the group, 201. A
 * refusal is an ApiError with its status and code, 409 name_taken and 422
 * among them; no answer, status 0. Nothing is sent again here.
 */
export async function createGroup(csrfToken: string, name: string): Promise<WorkbenchGroup> {
  const { status, body } = await manage(csrfToken, 'POST', GROUPS_PATH, { name })
  return groupAnswer(status, body)
}

/** Rename the group `id`: the group, 200; as creating one, and 404 not_found for one no longer there. */
export async function renameGroup(csrfToken: string, id: number, name: string): Promise<WorkbenchGroup> {
  const { status, body } = await manage(csrfToken, 'PATCH', `${GROUPS_PATH}/${id}`, { name })
  return groupAnswer(status, body)
}

/**
 * Delete the group `id`, without a body or a media type: 204. A refusal is an
 * ApiError with its status and code: 404 not_found, 409 default_group,
 * group_has_categories or no_default_group; no answer, status 0, and any other
 * 2xx UNREADABLE. Nothing is sent again here.
 */
export async function deleteGroup(csrfToken: string, id: number): Promise<void> {
  const { status } = await manage(csrfToken, 'DELETE', `${GROUPS_PATH}/${id}`)
  if (status !== 204) throw new ApiError(status, UNREADABLE)
}

// -- a group's members (CHAT-TASK-123) ----------------------------------------------

/** The code of members refused because one of the accounts is not there or not on. */
export const MEMBER_NOT_FOUND = 'member_not_found'

/**
 * Give the group `id` its members whole, `accountIds`, the body that one field:
 * the group, 200. A refusal is an ApiError with its status and code: 404
 * not_found for a group no longer there, 404 member_not_found, 422 for more
 * than 200; no answer, status 0, and a 2xx that is not the group UNREADABLE.
 * Nothing is sent again here.
 */
export async function setMembers(csrfToken: string, id: number, accountIds: number[]): Promise<WorkbenchGroup> {
  const { status, body } = await manage(csrfToken, 'PUT', `${GROUPS_PATH}/${id}/members`, { account_ids: [...accountIds] })
  return groupAnswer(status, body)
}

// -- the categories' changes (CHAT-TASK-124) ----------------------------------------

/** The code of a category refused because the company has ten already (D-13). */
export const TOO_MANY_CATEGORIES = 'too_many_categories'

/** What a new category is given: no position, so the backend puts it last. */
export interface NewCategory {
  name: string
  description: string | null
  group_id: number
}

/** What a category's change gives: at least one of these, the rest left as they are; a null description clears it. */
export type CategoryChange = Partial<NewCategory & { position: number }>

// A 2xx that is to be the category: it, or UNREADABLE.
function categoryAnswer(status: number, body: unknown): WorkbenchCategory {
  if (!isCategory(body)) throw new ApiError(status, UNREADABLE)
  return categoryOf(body)
}

/**
 * Create a category, the body exactly its three fields: the category, 201. A
 * refusal is an ApiError with its status and code: 409 name_taken or
 * too_many_categories, 404 group_not_found, 422; no answer, status 0, and a
 * 2xx that is not the category UNREADABLE. Nothing is sent again here.
 */
export async function createCategory(csrfToken: string, fields: NewCategory): Promise<WorkbenchCategory> {
  const { status, body } = await manage(csrfToken, 'POST', CATEGORIES_PATH, {
    name: fields.name,
    description: fields.description,
    group_id: fields.group_id,
  })
  return categoryAnswer(status, body)
}

/**
 * Change the category `id`, the body only the fields given: the category,
 * 200. As creating one, and 404 not_found for one no longer there.
 */
export async function updateCategory(csrfToken: string, id: number, fields: CategoryChange): Promise<WorkbenchCategory> {
  const sent: CategoryChange = {}
  if (fields.name !== undefined) sent.name = fields.name
  if (fields.description !== undefined) sent.description = fields.description
  if (fields.group_id !== undefined) sent.group_id = fields.group_id
  if (fields.position !== undefined) sent.position = fields.position
  const { status, body } = await manage(csrfToken, 'PATCH', `${CATEGORIES_PATH}/${id}`, sent)
  return categoryAnswer(status, body)
}

/** Delete the category `id`, without a body or a media type: 204; as deleting a group, 404 not_found among the refusals. */
export async function deleteCategory(csrfToken: string, id: number): Promise<void> {
  const { status } = await manage(csrfToken, 'DELETE', `${CATEGORIES_PATH}/${id}`)
  if (status !== 204) throw new ApiError(status, UNREADABLE)
}

// -- the assignment's settings (CHAT-TASK-121) ------------------------------------

const SETTINGS_PATH = '/api/workbench/settings'

/** The codes of a change of the settings refused that the page tells apart. */
export const SUPERVISOR_ONLY = 'supervisor_only'
export const DEFAULT_GROUP_REQUIRED = 'default_group_required'

/** The base way of choosing who gets a chat. */
export type WorkbenchStrategy = 'round_robin' | 'least_busy'

/** What a supervisor sets, as PUT /settings takes it: all six at once. */
export interface WorkbenchSettingsFields {
  strategy: WorkbenchStrategy
  // Null only while there is no default group.
  default_group_id: number | null
  menu_wait_seconds: number
  idle_away_seconds: number
  reply_timeout_seconds: number
  max_auto_assigned: number
}

/** The settings as GET /settings gives them, and PUT answers. */
export interface WorkbenchSettings {
  strategy: WorkbenchStrategy
  default_group: { id: number; name: string } | null
  menu_wait_seconds: number
  idle_away_seconds: number
  reply_timeout_seconds: number
  max_auto_assigned: number
  updated_at: string
}

function settingsOf(body: unknown): WorkbenchSettings | null {
  if (!isObject(body)) return null
  const { strategy, default_group, menu_wait_seconds, idle_away_seconds, reply_timeout_seconds, max_auto_assigned, updated_at } =
    body
  if (
    (strategy !== 'round_robin' && strategy !== 'least_busy') ||
    !isNullable(default_group, (value) => isObject(value) && isId(value.id) && isString(value.name)) ||
    !isCount(menu_wait_seconds) ||
    !isCount(idle_away_seconds) ||
    !isCount(reply_timeout_seconds) ||
    !isCount(max_auto_assigned) ||
    !isString(updated_at)
  ) {
    return null
  }
  const group = default_group as { id: number; name: string } | null
  return {
    strategy: strategy as WorkbenchStrategy,
    default_group: group && { id: group.id, name: group.name },
    menu_wait_seconds,
    idle_away_seconds,
    reply_timeout_seconds,
    max_auto_assigned,
    updated_at,
  }
}

/**
 * The settings, read each time the supervisor opens them, which is no
 * operation. A failure is as the list's; 404 when the company has none, and
 * UNREADABLE for an answer with a field missing or of another type.
 */
export async function readSettings(waiting: Waiting = {}): Promise<WorkbenchSettings> {
  const { status, body } = await readBody(SETTINGS_PATH, waiting)
  const settings = settingsOf(body)
  if (settings === null) throw new ApiError(status, UNREADABLE)
  return settings
}

/**
 * Save the settings: PUT /settings with all six, as JSON. A 200 is the
 * settings as they now are; a refusal is an ApiError with its status and code,
 * a 5xx included; no answer within ANSWER_WAIT_MS, or none at all, one with
 * status 0, and a 2xx that is not the settings one with UNREADABLE. Nothing is
 * sent again here.
 */
export async function saveSettings(csrfToken: string, fields: WorkbenchSettingsFields): Promise<WorkbenchSettings> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), ANSWER_WAIT_MS)
  try {
    let response: Response
    try {
      response = await fetch(SETTINGS_PATH, {
        method: 'PUT',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/json', [CSRF_HEADER]: csrfToken },
        body: JSON.stringify({
          strategy: fields.strategy,
          default_group_id: fields.default_group_id,
          menu_wait_seconds: fields.menu_wait_seconds,
          idle_away_seconds: fields.idle_away_seconds,
          reply_timeout_seconds: fields.reply_timeout_seconds,
          max_auto_assigned: fields.max_auto_assigned,
        }),
        signal: controller.signal,
      })
    } catch {
      throw new ApiError(NO_ANSWER, 'network_error')
    }
    const body: unknown = await response.json().catch(() => undefined)
    if (controller.signal.aborted) throw new ApiError(NO_ANSWER, 'network_error')
    if (!response.ok) {
      const detail = isObject(body) ? body.detail : undefined
      throw new ApiError(response.status, typeof detail === 'string' ? detail : '')
    }
    const settings = settingsOf(body)
    if (settings === null) throw new ApiError(response.status, UNREADABLE)
    return settings
  } finally {
    window.clearTimeout(timer)
  }
}

// -- what the inbox writes as the README says ------------------------------------

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** A number all of digits gets its `+`; anything else, a customer's hidden one say, is shown as it is. */
export function phoneNumber(text: string): string {
  return /^\d+$/.test(text) ? `+${text}` : text
}

function twoDigits(value: number): string {
  return String(value).padStart(2, '0')
}

/** In the browser's time zone, twelve hours: `2:05 pm`, `下午 2:05`. */
export function clockTime(moment: Date, lang: WorkbenchLang): string {
  const hours = moment.getHours()
  const time = `${hours % 12 || 12}:${twoDigits(moment.getMinutes())}`
  if (lang === 'zh') return `${hours < 12 ? '上午' : '下午'} ${time}`
  return `${time} ${hours < 12 ? 'am' : 'pm'}`
}

/** `Dec 16`, `12月16日`. */
export function dayOf(moment: Date, lang: WorkbenchLang): string {
  if (lang === 'zh') return `${moment.getMonth() + 1}月${moment.getDate()}日`
  return `${MONTHS[moment.getMonth()]} ${moment.getDate()}`
}

export function sameDay(one: Date, other: Date): boolean {
  return (
    one.getFullYear() === other.getFullYear() && one.getMonth() === other.getMonth() && one.getDate() === other.getDate()
  )
}

export function isToday(moment: Date): boolean {
  return sameDay(moment, new Date())
}

/** A moment put in a sentence: the time today, else the day before it: `Dec 16, 2:05 pm`, `12月16日 下午 2:05`. */
export function momentIn(moment: Date, lang: WorkbenchLang): string {
  const time = clockTime(moment, lang)
  if (isToday(moment)) return time
  return lang === 'zh' ? `${dayOf(moment, lang)} ${time}` : `${dayOf(moment, lang)}, ${time}`
}
