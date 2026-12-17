import { BOOKING, FOOD_ORDER, LISTING, TICKET, VIEWING } from './data'
import { expect, test, TOKEN } from './fixtures'

test('the back office lists every demo, a tab each', async ({ page, backend }) => {
  backend.on('GET', '/api/verticals/food/orders', [FOOD_ORDER])
  backend.on('GET', '/api/verticals/realestate/viewings', [VIEWING])
  backend.on('GET', '/api/verticals/realestate/listings', [LISTING])
  backend.on('GET', '/api/verticals/hotel/bookings', [BOOKING])
  backend.on('GET', '/api/verticals/saas/tickets', [TICKET])

  await page.goto('/admin')
  await page.getByPlaceholder('console token').fill(TOKEN)
  await page.getByRole('button', { name: 'Enter' }).click()

  const food = page.getByRole('row').filter({ hasText: FOOD_ORDER.order_no })
  await expect(food).toContainText('2 × Nasi Lemak')
  await expect(food).toContainText('RM 29.00')
  await expect(food).toContainText('Preparing')

  await page.getByRole('link', { name: 'Property viewings' }).click()
  await expect(page.getByRole('row').filter({ hasText: VIEWING.listing_id })).toContainText('RM 650,000')
  await expect(page.getByRole('row').filter({ hasText: LISTING.listing_id })).toContainText('Available')

  await page.getByRole('link', { name: 'Hotel bookings' }).click()
  await expect(page.getByRole('row').filter({ hasText: BOOKING.booking_id })).toContainText('2 nights · 2 guests')

  await page.getByRole('link', { name: 'SaaS tickets' }).click()
  await expect(page.getByRole('row').filter({ hasText: TICKET.ticket_id })).toContainText(TICKET.subject)

  expect(backend.calls.map((call) => call.token)).toEqual(backend.calls.map(() => TOKEN))
})

test('a token the backend refuses brings the box back, saying why', async ({ page, backend }) => {
  backend.on('GET', '/api/verticals/food/orders', () => ({ status: 401, body: { detail: 'no' } }))

  await page.goto('/admin')
  await page.getByPlaceholder('console token').fill('wrong')
  await page.getByRole('button', { name: 'Enter' }).click()

  await expect(page.getByText('Wrong token.')).toBeVisible()
  await expect(page.getByPlaceholder('console token')).toBeVisible()
})
