import { expect, test } from './fixtures'

// What a stranger gets: a box asking for the token, and the one page that must
// open without it.

const GATES = [
  { path: '/', heading: '💬 Web chat', box: 'console token' },
  { path: '/console', heading: "Director's console", box: 'CONSOLE_TOKEN' },
  { path: '/admin', heading: '🗂️ Demo back office', box: 'console token' },
]

for (const { path, heading, box } of GATES) {
  test(`${path} asks for the token and reads nothing before it has one`, async ({ page, backend }) => {
    await page.goto(path)
    await expect(page.getByRole('heading', { name: heading })).toBeVisible()
    await expect(page.getByPlaceholder(box, { exact: true })).toBeVisible()
    expect(backend.calls).toEqual([])
  })
}

test('the privacy notice opens for anyone, in English and in Chinese', async ({ page, backend }) => {
  await page.goto('/privacy')
  await expect(page.getByRole('heading', { name: 'Privacy and Personal Data Notice' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Access, correction and deletion of your data' })).toBeVisible()
  await expect(page.getByText('Your data is stored on servers in Malaysia')).toBeVisible()
  await expect(page.getByRole('definition').filter({ hasText: 'The number WhatsApp gives us' })).toBeVisible()

  await page.getByRole('button', { name: '中文' }).click()
  await expect(page.getByRole('heading', { name: '隐私与个人资料说明' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '查阅、更正、删除您的资料' })).toBeVisible()
  await expect(page.getByText('您的资料存放在')).toBeVisible()
  await expect(page.getByRole('definition').filter({ hasText: 'WhatsApp 在您发消息时告诉我们的号码' })).toBeVisible()
  expect(backend.calls).toEqual([])
})
