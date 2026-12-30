import type {
  AutoplayState,
  CustomerPage,
  FaultDrill,
  HandoverCustomer,
  HandoverList,
  HandoverReply,
  HistoryPage,
  ToolSwitch,
} from '../src/api'
import { describe, type Call } from '../src/consoleCards'
import { CONVERSATION, CUSTOMER, CUSTOMER_ROW, DETAIL } from './data'
import { expect, test, TOKEN, type FakeBackend } from './fixtures'

const HELD: HandoverCustomer = { key_id: CUSTOMER.key, display_name: CUSTOMER.name, bot_id: 'hotel', since: 1 }

/** A console with one conversation on it, which the bot is answering. */
function oneConversation(backend: FakeBackend) {
  let customers: HandoverCustomer[] = []
  backend.on('GET', '/console/tools', { enabled: true } satisfies ToolSwitch)
  backend.on('GET', '/console/fault-drill', { armed: false } satisfies FaultDrill)
  backend.on('GET', '/console/autoplay', {
    running: false, step: 0, total: 5, skipped: 0, stopped: false, error: null, key_id: '',
  } satisfies AutoplayState)
  backend.on('GET', '/console/history', { conversations: [CONVERSATION], limit: 1, offset: 0 } satisfies HistoryPage)
  backend.on('GET', `/console/history/${CONVERSATION.conversation_id}`, DETAIL)
  backend.on('GET', '/console/handover', () => ({ status: 200, body: { customers } satisfies HandoverList }))
  backend.on('POST', '/console/handover', (request) => {
    customers = request.postDataJSON().active ? [HELD] : []
    return { status: 200, body: { customers } satisfies HandoverList }
  })
}

test('the console shows the newest conversation', async ({ page, backend }) => {
  oneConversation(backend)
  await page.goto('/console')
  await page.getByPlaceholder('CONSOLE_TOKEN').fill(TOKEN)
  await page.getByRole('button', { name: 'Connect' }).click()

  await expect(page.getByText(CUSTOMER.name)).toBeVisible()
  await expect(page.getByText('Any room on Friday?')).toBeVisible()
  await expect(page.getByText('Yes, two are free.')).toBeVisible()
  await expect(page.getByText('Bot is replying')).toBeVisible()
})

test('a customer picked from the list is the one shown', async ({ page, backend }) => {
  oneConversation(backend)
  backend.on('GET', '/console/history/customers', { customers: [CUSTOMER_ROW], limit: 50, offset: 0 } satisfies CustomerPage)
  await page.goto(`/console?token=${TOKEN}`)
  await expect(page.getByText('Following latest')).toBeVisible()

  await page.getByRole('button', { name: 'Customers', exact: true }).click()
  await page.getByRole('button', { name: CUSTOMER.name }).click()
  await page.getByRole('button', { name: /^12-17 10:00/ }).click()
  await expect(page.getByText('Pinned')).toBeVisible()
  await expect(page.getByText('Any room on Friday?')).toBeVisible()

  // Their conversations, not everybody's: once for the list, once for the pick.
  const asked = () => backend.calls.filter((call) => call.path === '/console/history').map((call) => call.query)
  await expect.poll(asked).toContainEqual({ offset: '0', key: CUSTOMER.key, limit: '20' })
  await expect.poll(asked).toContainEqual({ offset: '0', key: CUSTOMER.key, limit: '1' })
})

test('a person takes over, replies, and hands back', async ({ page, backend }) => {
  oneConversation(backend)
  backend.on('POST', '/console/reply', { key_id: CUSTOMER.key, display_name: CUSTOMER.name, text: 'I can help.' } satisfies HandoverReply)
  // The link with the token in it, which must not stay in the address bar.
  await page.goto(`/console?token=${TOKEN}`)
  await expect(page).toHaveURL('/console')

  await page.getByRole('button', { name: 'Take over' }).click()
  await expect(page.getByText('Human has it · bot silent')).toBeVisible()

  const box = page.getByPlaceholder('Reply as a colleague, Enter to send')
  await box.fill('I can help.')
  await page.getByRole('button', { name: 'Send', exact: true }).click()
  await expect(box).toHaveValue('')
  expect(backend.sent('POST', '/console/reply')).toEqual([{ key_id: CUSTOMER.key, text: 'I can help.' }])

  await page.getByRole('button', { name: 'Hand back to bot' }).click()
  await expect(page.getByText('Bot is replying')).toBeVisible()
  expect(backend.sent('POST', '/console/handover')).toEqual([
    { key_id: CUSTOMER.key, active: true },
    { key_id: CUSTOMER.key, active: false },
  ])
})

test('a reply the backend refuses stays in the box', async ({ page, backend }) => {
  oneConversation(backend)
  backend.on('POST', '/console/reply', () => ({ status: 409, body: { detail: 'the window is closed' } }))
  await page.goto(`/console?token=${TOKEN}`)
  await page.getByRole('button', { name: 'Take over' }).click()

  const box = page.getByPlaceholder('Reply as a colleague, Enter to send')
  await box.fill('I can help.')
  await box.press('Enter')
  await expect(page.getByText('Not sent: the window is closed')).toBeVisible()
  await expect(box).toHaveValue('I can help.')
})

test('a product no order names is not shown as a customer with no orders', () => {
  const card = (output: string) =>
    describe({ tool: 'erp_find_order_by_sku', input: { sku: 'kipas' }, output, status: 'ok', durationMs: 1 } satisfies Call)

  // The bot goes on to find the fan in the orders under the sentence, so a card
  // saying there are none would contradict its next message.
  const read = card("None of this customer's recent orders contain a product by that name.\n[]")
  expect(read).toMatchObject({ kind: 'lookup', detail: 'No product by that name -- read their recent orders' })
  expect(card('This customer has no orders in the ERP system.')).toMatchObject({ kind: 'refused', detail: 'No orders found' })
})

test('browsing by category says what was on the shelves', () => {
  const card = (output: string) =>
    describe({ tool: 'erp_browse_products', input: {}, output, status: 'ok', durationMs: 1 } satisfies Call)

  const kinds = [{ category: 'Snacks', in_stock: 25 }, { category: 'Dairy', in_stock: 20 }]
  expect(card(JSON.stringify({ categories: kinds }))).toMatchObject({ title: 'Browsed the categories', detail: 'Snacks 25, Dairy 20' })
  expect(card(JSON.stringify({ category: 'Food', kinds }))).toMatchObject({ title: 'Browsed Food', detail: 'Snacks 25, Dairy 20' })
  const products = [{ name: 'Kettle', unit_price_incl_tax: '99.00' }]
  const read = card(JSON.stringify({ category: 'Small Appliances', in_stock: 10, products }))
  expect(read?.title).toBe('Browsed Small Appliances')
  expect(read?.detail).toContain('10 in stock')
  expect(read?.detail).toContain('Kettle')
  expect(card('The ERP system shows no category with anything in stock right now.')).toMatchObject({ kind: 'refused' })
  const search = (output: string) =>
    describe({ tool: 'erp_search_sku', input: { keyword: 'milk' }, output, status: 'ok', durationMs: 1 } satisfies Call)
  expect(search('{"total_matches": 12, "products": [{"name": "Dut')).toMatchObject({ kind: 'lookup' })
  expect(search('No matching product found in the ERP system.')).toMatchObject({ kind: 'refused', detail: 'No such product' })
  // Cut short on its way here, it is still a shelf with things on it.
  expect(card('{"category": "Snacks", "products": [{"name": "Ket')).toMatchObject({ kind: 'lookup' })
})
