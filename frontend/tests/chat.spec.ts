import type { BotSummary, IdentifyResponse, SelectBotResponse, SendMessageResponse } from '../src/api'
import { CUSTOMER } from './data'
import { expect, test, TOKEN } from './fixtures'

const BOT: BotSummary = { id: 'hotel', name: 'Langkawi Breeze', description: 'Rooms and bookings', icon: '🏨' }

test('the web chat: a number, a demo, a question, an answer', async ({ page, backend }) => {
  backend.on('POST', '/api/chat/identify', { key: CUSTOMER.key, bot: null, history: [] } satisfies IdentifyResponse)
  backend.on('GET', '/api/bots', [BOT])
  backend.on('POST', `/api/chat/${CUSTOMER.key}/select`, { greeting: 'Welcome!', quick_questions: ['Any rooms?'] } satisfies SelectBotResponse)
  backend.on('POST', `/api/chat/${CUSTOMER.key}/message`, { reply: 'Two rooms are free.' } satisfies SendMessageResponse)

  await page.goto('/')
  await page.getByPlaceholder('console token').fill(TOKEN)
  await page.getByRole('button', { name: '进入' }).click()

  await page.getByPlaceholder('e.g. 60123456789').fill(CUSTOMER.key)
  await page.getByRole('button', { name: 'Continue' }).click()
  await page.getByRole('button', { name: BOT.name }).click()
  await expect(page.getByText('Welcome!')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Any rooms?' })).toBeVisible()

  await page.getByPlaceholder('Type a message...').fill('What is free on Friday?')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText('Two rooms are free.')).toBeVisible()

  expect(backend.sent('POST', '/api/chat/identify')).toEqual([{ phone: CUSTOMER.key, lang: 'en' }])
  expect(backend.sent('POST', `/api/chat/${CUSTOMER.key}/select`)).toEqual([{ bot_id: BOT.id, lang: 'en' }])
  expect(backend.sent('POST', `/api/chat/${CUSTOMER.key}/message`)).toEqual([{ message: 'What is free on Friday?' }])
})

test('a message that did not go through can be sent again', async ({ page, backend }) => {
  let up = false
  backend.on('POST', '/api/chat/identify', { key: CUSTOMER.key, bot: BOT, history: [] } satisfies IdentifyResponse)
  backend.on('POST', `/api/chat/${CUSTOMER.key}/message`, () =>
    up ? { status: 200, body: { reply: 'Here now.' } satisfies SendMessageResponse } : { status: 503, body: { detail: 'down' } },
  )

  await page.goto(`/?token=${TOKEN}`)
  await page.getByPlaceholder('e.g. 60123456789').fill(CUSTOMER.key)
  await page.getByRole('button', { name: 'Continue' }).click()
  await page.getByPlaceholder('Type a message...').fill('Hello?')
  await page.getByRole('button', { name: 'Send' }).click()

  const retry = page.getByRole('button', { name: 'Failed to send' })
  await expect(retry).toBeVisible()
  up = true
  await retry.click()
  await expect(page.getByText('Here now.')).toBeVisible()
  await expect(retry).toHaveCount(0)
})
