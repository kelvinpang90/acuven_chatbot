// Made-up answers, typed by the same interfaces the pages read them with, so a
// field renamed in src/api.ts breaks the build here too.
import type {
  ConversationDetail,
  ConversationSummary,
  CustomerSummary,
  FoodOrder,
  HotelBooking,
  Listing,
  SupportTicket,
  Viewing,
} from '../src/api'
import type {
  WorkbenchCategory,
  WorkbenchChanges,
  WorkbenchChannel,
  WorkbenchConversations,
  WorkbenchDetail,
  WorkbenchGroup,
  WorkbenchGroupMember,
  WorkbenchMedia,
  WorkbenchMember,
  WorkbenchMessage,
  WorkbenchNotice,
  WorkbenchSession,
  WorkbenchSettings,
  WorkbenchSummary,
  WorkbenchUnsent,
} from '../src/workbenchApi'

export const CUSTOMER = { key: '60120000001', name: 'Test Customer' }

export const CONVERSATION: ConversationSummary = {
  conversation_id: 'conversation-1',
  key_id: CUSTOMER.key,
  display_name: CUSTOMER.name,
  channel: 'whatsapp',
  bot_id: 'hotel',
  messages: 2,
  tool_calls: 0,
  input_tokens: 100,
  output_tokens: 20,
  api_turns: 1,
  cost_myr: 0.05,
  started_at: '2026-12-17 10:00:00.000',
  last_at: '2026-12-17 10:00:05.000',
}

export const CUSTOMER_ROW: CustomerSummary = {
  key_id: CUSTOMER.key,
  display_name: CUSTOMER.name,
  conversations: 1,
  messages: 2,
  tool_calls: 0,
  cost_myr: 0.05,
  bots: ['hotel'],
  channels: ['whatsapp'],
  last_at: CONVERSATION.last_at,
}

export const DETAIL: ConversationDetail = {
  conversation_id: CONVERSATION.conversation_id,
  key_id: CUSTOMER.key,
  display_name: CUSTOMER.name,
  channel: 'whatsapp',
  bot_id: 'hotel',
  messages: [
    { id: 1, role: 'user', content: 'Any room on Friday?', source: 'text', at: '2026-12-17 10:00:00.000', tool_calls: [] },
    { id: 2, role: 'assistant', content: 'Yes, two are free.', source: 'text', at: '2026-12-17 10:00:05.000', tool_calls: [] },
  ],
  input_tokens: 100,
  output_tokens: 20,
  cache_write_tokens: 0,
  cache_read_tokens: 0,
  api_turns: 1,
  cost_myr: 0.05,
}

export const FOOD_ORDER: FoodOrder = {
  id: 1,
  order_no: 'FOOD-TEST-1',
  customer_key: CUSTOMER.key,
  customer_name: CUSTOMER.name,
  phone: CUSTOMER.key,
  delivery_address: '1 Test Street',
  lines: [{ item_id: 'nasi', name: 'Nasi Lemak', unit_price_rm: 12, quantity: 2 }],
  subtotal_rm: 24,
  delivery_fee_rm: 5,
  total_rm: 29,
  status: 'preparing',
  placed_at: '2026-12-17 10:00:00.000',
  preparing_at: '2026-12-17 10:01:00.000',
  ready_at: '2026-12-17 10:15:00.000',
  delivered_at: '2026-12-17 10:40:00.000',
}

export const VIEWING: Viewing = {
  id: 1,
  listing_id: 'HOME-TEST-1',
  customer_name: CUSTOMER.name,
  phone: CUSTOMER.key,
  viewing_date: '2026-12-20',
  preferred_time: 'Morning',
  created_at: '2026-12-17 10:00:00.000',
  area: 'Test Area',
  property_type: 'Condo',
  price_rm: 650000,
}

export const LISTING: Listing = {
  listing_id: 'HOME-TEST-2',
  property_type: 'Terrace',
  area: 'Test Area',
  size_sqft: 1400,
  bedrooms: 3,
  price_rm: 820000,
  status: 'Available',
}

export const BOOKING: HotelBooking = {
  id: 1,
  booking_id: 'HOTEL-TEST-1',
  customer_key: CUSTOMER.key,
  customer_name: CUSTOMER.name,
  phone: CUSTOMER.key,
  location: 'Test Beach',
  room_type: 'Sea View',
  check_in: '2026-12-20',
  check_out: '2026-12-22',
  nights: 2,
  guests: 2,
  rate_per_night_rm: 300,
  total_rm: 600,
  status: 'Confirmed',
  booked_at: '2026-12-17 10:00:00.000',
  updated_at: null,
}

export const TICKET: SupportTicket = {
  id: 1,
  ticket_id: 'TICKET-TEST-1',
  customer_key: CUSTOMER.key,
  customer_name: CUSTOMER.name,
  phone: CUSTOMER.key,
  subject: 'Cannot sign in',
  description: 'The page says the password is wrong.',
  priority: 'high',
  status: 'open',
  opened_at: '2026-12-17 10:00:00.000',
}

/** Someone signed in to the workbench. The anti-forgery token is only text. */
export const WORKBENCH_SESSION: WorkbenchSession = {
  username: 'meiling',
  role: 'agent',
  must_change_password: false,
  expires_at: '2026-12-19T22:00:00.000+08:00',
  csrf_token: 'made-up-csrf-token',
  // Signed in with a password, not from the CRM (CHAT-TASK-126).
  crm_user_ref: null,
}

/** A moment as the workbench writes it, in Kuala Lumpur, on the day the list tests take for today: `workbenchMoment('14:09')`. */
export function workbenchMoment(time: string, day = '2026-12-20'): string {
  return `${day}T${time.padStart(5, '0')}:00.000+08:00`
}

/** One conversation in the workbench's list: with AI, nobody's, written to at 2:09 pm. */
export function workbenchSummary(id: number, fields: Partial<WorkbenchSummary> = {}): WorkbenchSummary {
  return {
    id,
    channel_id: 1,
    customer_ref: `60100000${id}`,
    state: 'ai',
    via: null,
    since: null,
    hold: false,
    last_message_at: workbenchMoment('14:09'),
    updated_at: workbenchMoment('14:09'),
    assignee: null,
    assigned_at: null,
    group: null,
    waiting_for_group: false,
    queued_at: null,
    reply_due_at: null,
    phone_touched: false,
    assigning: false,
    ...fields,
  }
}

/**
 * Two numbers, neither assigning chats by itself, so the inbox is as the
 * boards inbox-* draw it; workbenchAssign.spec.ts turns one on (CHAT-TASK-113).
 */
export const WORKBENCH_CHANNELS: WorkbenchChannel[] = [
  { id: 1, display_number: '60100000001', assignment_enabled: false },
  { id: 2, display_number: '60100000002', assignment_enabled: false },
]

const BOOKINGS = { id: 1, name: 'Bookings' }
const BILLING = { id: 2, name: 'Billing' }

/**
 * The boards' list (inbox-none, inbox-phone), latest first, and a row for
 * each of the six tags: mine, waiting, with AI, a colleague's, answered by
 * phone from a hidden number, the team's with no message, and one from days ago.
 */
export const WORKBENCH_ROWS: WorkbenchSummary[] = [
  workbenchSummary(101, {
    state: 'human',
    assignee: { id: 7, name: WORKBENCH_SESSION.username },
    group: BOOKINGS,
    last_message_at: workbenchMoment('14:21'),
  }),
  workbenchSummary(102, {
    state: 'requested',
    since: workbenchMoment('14:12'),
    group: BOOKINGS,
    last_message_at: workbenchMoment('14:14'),
  }),
  workbenchSummary(103),
  workbenchSummary(104, {
    channel_id: 2,
    state: 'human',
    assignee: { id: 8, name: 'alex' },
    group: BILLING,
    last_message_at: workbenchMoment('13:47'),
  }),
  workbenchSummary(106, {
    customer_ref: 'MY.00000000000106',
    state: 'human',
    phone_touched: true,
    last_message_at: workbenchMoment('11:30'),
  }),
  workbenchSummary(107, {
    state: 'human',
    last_message_at: null,
    updated_at: workbenchMoment('10:05'),
  }),
  workbenchSummary(105, { last_message_at: workbenchMoment('09:00', '2026-12-16') }),
]

/** The first and only page of the list, over two numbers. */
export const WORKBENCH_LIST: WorkbenchConversations = {
  read_at: workbenchMoment('15:00'),
  conversations: WORKBENCH_ROWS,
  next_page: null,
  channels: WORKBENCH_CHANNELS,
  groups: [BOOKINGS, BILLING],
}

/** One message of a conversation: the customer's, a text, at 2:09 pm. */
export function workbenchMessage(id: number, fields: Partial<WorkbenchMessage> = {}): WorkbenchMessage {
  return {
    id,
    role: 'user',
    body: `Message number ${id}`,
    source: 'text',
    created_at: workbenchMoment('14:09'),
    agent: null,
    ...fields,
  }
}

/** A message's original as the conversation gives it (CHAT-TASK-150): stored, shown in place, no file name or size unless said. */
export function workbenchMedia(kind: WorkbenchMedia['kind'], fields: Partial<WorkbenchMedia> = {}): WorkbenchMedia {
  return { kind, filename: null, bytes: null, status: 'stored', inline: kind !== 'document', ...fields }
}

/**
 * A sound made here (CHAT-TASK-151): `seconds` of silence as a WAV file, 8000
 * 8-bit samples a second, mono, which any browser plays without a codec of its own.
 */
export function workbenchSound(seconds: number): Uint8Array {
  const rate = 8000
  const samples = rate * seconds
  const file = new Uint8Array(44 + samples)
  const view = new DataView(file.buffer)
  const write = (at: number, word: string) => [...word].forEach((letter, index) => view.setUint8(at + index, letter.charCodeAt(0)))
  write(0, 'RIFF')
  view.setUint32(4, 36 + samples, true)
  write(8, 'WAVE')
  write(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, rate, true)
  view.setUint32(28, rate, true)
  view.setUint16(32, 1, true)
  view.setUint16(34, 8, true)
  write(36, 'data')
  view.setUint32(40, samples, true)
  // Silence, in 8-bit samples, is the middle.
  file.fill(128, 44)
  return file
}

/** The chat with +60100000101 on the boards inbox-desktop and chat-phone: the customer, the AI, and the one signed in. */
export const WORKBENCH_MESSAGES: WorkbenchMessage[] = [
  workbenchMessage(501, { body: 'Hi, do you have a room for two tomorrow night?' }),
  workbenchMessage(502, {
    role: 'assistant',
    body: 'We do! There’s a sea-view double left at RM 320 a night. Shall I book it for you?',
  }),
  workbenchMessage(503, {
    body: 'Could I talk to someone first? We’re bringing a wheelchair.',
    created_at: workbenchMoment('14:14'),
  }),
  workbenchMessage(504, {
    role: 'assistant',
    source: 'workbench',
    agent: { id: 7, name: WORKBENCH_SESSION.username },
    body: 'Hi, this is Mei Ling. That room has step-free access and a wide bathroom door.',
    created_at: workbenchMoment('14:19'),
  }),
  workbenchMessage(505, { body: 'Perfect. What time can we check in?', created_at: workbenchMoment('14:21') }),
]

/** GET /conversations/{id} as the backend answers it: on the first page the records too, every field of them. */
export type WorkbenchDetailAnswer = Omit<WorkbenchDetail, 'events'> & {
  events: WorkbenchEventAnswer[] | null
}

type Named = { id: number; name: string | null } | null

/** One assignment record as the backend gives it (`Event` in app/workbench/views.py). */
export interface WorkbenchEventAnswer {
  id: number
  round_no: number
  kind: string
  from_account: Named
  to_account: Named
  from_group: Named
  to_group: Named
  actor_kind: string
  actor_account: Named
  reason: string | null
  category: Named
  created_at: string
}

/** One record of a conversation: by default the one signed in taken back for want of a reply, at 2:30 pm. */
export function workbenchEvent(id: number, fields: Partial<WorkbenchEventAnswer> = {}): WorkbenchEventAnswer {
  return {
    id,
    round_no: 1,
    kind: 'reclaimed',
    from_account: { id: 7, name: WORKBENCH_SESSION.username },
    to_account: null,
    from_group: null,
    to_group: null,
    actor_kind: 'timeout',
    actor_account: null,
    reason: 'reply_timeout',
    category: null,
    created_at: workbenchMoment('14:30'),
    ...fields,
  }
}

/** One of the replies not sent a first page gives: the one signed in's, failed, written at 2:30 pm. */
export function workbenchUnsent(id: number, fields: Partial<WorkbenchUnsent> = {}): WorkbenchUnsent {
  return {
    id,
    idempotency_key: `00000000-0000-4000-8000-${String(id).padStart(12, '0')}`,
    body: `Reply number ${id}`,
    status: 'failed',
    created_at: workbenchMoment('14:30'),
    ...fields,
  }
}

/** GET /changes as the backend answers it: `marked_seen` too, which the inbox does not show yet; `gone` it reads since CHAT-TASK-129. */
export type WorkbenchChangesAnswer = WorkbenchChanges & {
  colleagues: { id: number; username: string; presence: string; in_hand: number }[]
  unread_notices: number
  marked_seen: boolean
  gone: number[]
}

/** One notice, every field as GET /notices gives it: unread, about no conversation, written at 2:16 pm on the list's day. */
export function workbenchNotice(id: number, kind: string, fields: Partial<WorkbenchNotice> = {}): WorkbenchNotice {
  return {
    id,
    kind,
    conversation_id: null,
    group: null,
    subject: null,
    created_at: workbenchMoment('14:16'),
    read_at: null,
    ...fields,
  }
}

/** The changes read at 3 pm on the list's day: by default nothing changed, and one colleague online. */
export function workbenchChanges(fields: Partial<WorkbenchChangesAnswer> = {}): WorkbenchChangesAnswer {
  return {
    read_at: workbenchMoment('15:00'),
    conversations: [],
    too_many: false,
    colleagues: [{ id: 7, username: WORKBENCH_SESSION.username, presence: 'online', in_hand: 1 }],
    unread_notices: 0,
    marked_seen: true,
    gone: [],
    ...fields,
  }
}

/** A member of a group as GET /groups gives it: the account on unless said. */
export function workbenchGroupMember(id: number, username: string, enabled = true): WorkbenchGroupMember {
  return { id, username, enabled }
}

/** A group as GET /groups gives it: not the default group, and no one in it, unless said. */
export function workbenchGroup(id: number, name: string, fields: Partial<WorkbenchGroup> = {}): WorkbenchGroup {
  return { id, name, default: false, members: [], ...fields }
}

/**
 * The groups of the boards groups-desktop and groups-phone, in that order: the
 * default one, with an account off among its members; two more; and one whose
 * only member's account is off, so no one is in it.
 */
export const WORKBENCH_GROUPS: WorkbenchGroup[] = [
  workbenchGroup(1, 'Bookings', {
    default: true,
    members: [
      workbenchGroupMember(8, 'alex'),
      workbenchGroupMember(12, 'farah'),
      workbenchGroupMember(13, 'left-in-june', false),
      workbenchGroupMember(7, WORKBENCH_SESSION.username),
      workbenchGroupMember(10, 'priya'),
    ],
  }),
  workbenchGroup(2, 'Billing', { members: [workbenchGroupMember(9, 'acuven-jo'), workbenchGroupMember(8, 'alex')] }),
  workbenchGroup(3, 'Events', { members: [workbenchGroupMember(11, 'sam')] }),
  workbenchGroup(4, 'Weekend team', { members: [workbenchGroupMember(13, 'left-in-june', false)] }),
]

/** A colleague as GET /team gives them: an agent online with no chats, in no group, not Acuven's, unless said. */
export function workbenchTeamMember(id: number, username: string, fields: Partial<WorkbenchMember> = {}): WorkbenchMember {
  return { id, username, role: 'agent', platform_staff: false, presence: 'online', in_hand: 0, groups: [], ...fields }
}

/**
 * The team of the boards groups-people and groups-people-phone, as WORKBENCH_GROUPS
 * has them, not in the order of their usernames: every account on, so not
 * left-in-june's; acuven-jo Acuven's own.
 */
export const WORKBENCH_TEAM: WorkbenchMember[] = [
  workbenchTeamMember(11, 'sam'),
  workbenchTeamMember(7, WORKBENCH_SESSION.username, { role: 'supervisor' }),
  workbenchTeamMember(9, 'acuven-jo', { platform_staff: true }),
  workbenchTeamMember(10, 'priya'),
  workbenchTeamMember(8, 'alex'),
  workbenchTeamMember(12, 'farah'),
]

/** A category as GET /categories gives it, all its fields: going to `group`, at `position`, with no description unless given. */
export function workbenchCategory(
  id: number,
  name: string,
  group: { id: number; name: string },
  position = id,
  description: string | null = null,
): WorkbenchCategory {
  return { id, name, description, group, position }
}

/**
 * The topics of the boards topics-desktop and topics-phone, in the menu's
 * order, their positions 0 to 3 as the backend numbers them; the last without
 * a description.
 */
export const WORKBENCH_TOPICS: WorkbenchCategory[] = [
  workbenchCategory(11, 'Room bookings', { id: 1, name: 'Bookings' }, 0, 'New bookings, changes, cancellations and check-in times'),
  workbenchCategory(12, 'Bills and refunds', { id: 2, name: 'Billing' }, 1, 'Invoices, deposits, refunds and failed payments'),
  workbenchCategory(13, 'Weddings and events', { id: 3, name: 'Events' }, 2, 'Venue hire, catering and groups of 10 or more'),
  workbenchCategory(14, 'Airport pick-up', { id: 1, name: 'Bookings' }, 3),
]

/**
 * The settings as GET /settings gives them, those of the board settings-desktop
 * unless said: take turns, 5 chats, 5 minutes to reply, away after 30 minutes,
 * Bookings the default group, 120 seconds to wait for a topic.
 */
export function workbenchSettings(fields: Partial<WorkbenchSettings> = {}): WorkbenchSettings {
  return {
    strategy: 'round_robin',
    default_group: { id: 1, name: 'Bookings' },
    menu_wait_seconds: 120,
    idle_away_seconds: 1800,
    reply_timeout_seconds: 300,
    max_auto_assigned: 5,
    updated_at: '2026-12-21T10:00:00.000',
    ...fields,
  }
}

/** A first page of a conversation; `older` for one further back, which has none of the first page's extras. */
export function workbenchDetail(
  summary: WorkbenchSummary,
  messages: WorkbenchMessage[],
  has_older = false,
  older = false,
): WorkbenchDetailAnswer {
  if (older) return { summary, messages, has_older, events: null, window_closes_at: null, unsent: null }
  return { summary, messages, has_older, events: [], window_closes_at: workbenchMoment('14:21', '2026-12-21'), unsent: [] }
}
