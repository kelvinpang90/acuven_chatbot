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
import type { WorkbenchSession } from '../src/workbenchApi'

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
}
