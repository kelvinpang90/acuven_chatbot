import { readFileSync } from 'node:fs'
import type { Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import type { WorkbenchConversations, WorkbenchMessage, WorkbenchSummary } from '../src/workbenchApi'
import {
  WORKBENCH_CHANNELS,
  WORKBENCH_LIST,
  WORKBENCH_MESSAGES,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  workbenchDetail,
  workbenchMessage,
  workbenchMoment,
  workbenchSummary,
} from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// The signed-in header of the inbox, the account menu below 1000 pixels and the
// notices as a band under the header (CHAT-TASK-105), held to the boards
// inbox-phone, inbox-phone-menu and inbox-lost, and the words to COPY-INBOX.md.
// The list of conversations under it (CHAT-TASK-106), held to the boards
// inbox-none, inbox-empty, inbox-loading, inbox-failed, inbox-phone,
// inbox-phone-zh and inbox-filter-empty-phone, and to the README's rules. One
// conversation opened from it (CHAT-TASK-107), held to the boards
// inbox-desktop, inbox-desktop-zh, inbox-loading, chat-phone, chat-phone-zh,
// chat-ai, chat-waiting, chat-other, chat-phone-app, chat-failed and chat-gone.

const SESSION = '/api/workbench/session'
const PASSWORD = '/api/workbench/password'
const CONVERSATIONS = '/api/workbench/conversations'
const EN = WORKBENCH_TEXT.en
const ZH = WORKBENCH_TEXT.zh
const IN_EN = WORKBENCH_INBOX_TEXT.en
const IN_ZH = WORKBENCH_INBOX_TEXT.zh

const SIGNED_IN: Reply = { status: 200, body: WORKBENCH_SESSION }
const DONE: Reply = { status: 204, empty: true }
const USERNAME = WORKBENCH_SESSION.username
const LONG = 'w'.repeat(32)

const OLD = 'old-pass-word'
const NEW = 'new-pass-word-2026'

/** A file in the repository, by its path from the root. */
function repo(path: string): string {
  return readFileSync(new URL(`../../${path}`, import.meta.url), 'utf8')
}

/** The light theme's --wb-* variables in colors.css. */
function light(): Record<string, string> {
  const bare = repo('docs/design/workbench/colors.css').replace(/\/\*[\s\S]*?\*\//g, '')
  const block = /:root\[data-wb-theme='light'\]\s*\{([^}]*)\}/.exec(bare)![1]
  return Object.fromEntries([...block.matchAll(/(--wb-[\w-]+)\s*:\s*([^;]+);/g)].map(([, name, value]) => [name, value.trim()]))
}

const LIGHT = light()

/** `#rrggbb` as the browser reports a computed colour. */
function rgb(hex: string): string {
  const n = Number.parseInt(hex.slice(1), 16)
  return `rgb(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255})`
}

/** The table in COPY-INBOX.md, by language. */
function copyTable(): { en: Record<string, string>; zh: Record<string, string> } {
  const en: Record<string, string> = {}
  const zh: Record<string, string> = {}
  for (const line of repo('docs/design/workbench/COPY-INBOX.md').split(/\r?\n/)) {
    const key = /^\|\s*`(\w+)`\s*\|/.exec(line)?.[1]
    if (key === undefined) continue
    const cells = line.split('|').map((cell) => cell.trim())
    en[key] = cells[3]
    zh[key] = cells[4]
  }
  return { en, zh }
}

/** The `d` of every path a board draws that the page does not. */
async function missingPaths(page: Page, board: string): Promise<string[]> {
  const drawn = [...repo(`docs/design/workbench/boards/${board}.html`).matchAll(/\sd="([^"]+)"/g)].map(
    (match) => match[1],
  )
  expect(drawn.length).toBeGreaterThan(0)
  return page.evaluate((all) => all.filter((d) => !document.querySelector(`path[d="${d}"]`)), drawn)
}

/** Neither the document nor the page's own box scrolls sideways. */
async function fitsAcross(page: Page) {
  const widths = await page.evaluate(() => {
    const root = document.querySelector('.wb-page')
    const doc = document.documentElement
    return {
      doc: [doc.scrollWidth, doc.clientWidth],
      root: root ? [root.scrollWidth, root.clientWidth] : null,
    }
  })
  expect(widths.root).not.toBeNull()
  expect(widths.doc[0]).toBeLessThanOrEqual(widths.doc[1])
  expect(widths.root![0]).toBeLessThanOrEqual(widths.root![1])
}

/** The requests made, in order, the list's reads not counted. */
function paths(backend: FakeBackend): string[] {
  return backend.calls
    .filter((call) => !(call.method === 'GET' && call.path === CONVERSATIONS))
    .map((call) => `${call.method} ${call.path}`)
}

/** The list's reads, by their parameters. */
function reads(backend: FakeBackend): Record<string, string>[] {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === CONVERSATIONS).map((call) => call.query)
}

// The shell reads the list as it opens: an answer for it, over two numbers, in every test.
test.beforeEach(({ backend }) => {
  backend.on('GET', CONVERSATIONS, WORKBENCH_LIST)
})

/** The list is up: the inbox's filters, in the language given, and a row of the list. */
async function listed(page: Page, zh = false) {
  await expect(page.getByRole('group', { name: zh ? ZH.inbox : EN.inbox, exact: true })).toBeVisible()
  await expect(filterButton(page, 'all', zh)).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByText('+60100000103', { exact: true })).toBeVisible()
}

function signedInAs(username: string, role: 'agent' | 'supervisor' = 'agent'): Reply {
  return { status: 200, body: { ...WORKBENCH_SESSION, username, role } }
}

function accountButton(page: Page, username: string = USERNAME, zh = false) {
  const name = zh ? `${IN_ZH.account}：${username}` : `${IN_EN.account}: ${username}`
  return page.getByRole('button', { name, exact: true })
}

function menuOf(page: Page, zh = false) {
  return page.getByRole('dialog', { name: zh ? IN_ZH.account : IN_EN.account })
}

async function openMenu(page: Page, username: string = USERNAME) {
  await accountButton(page, username).click()
  const menu = menuOf(page)
  await expect(menu).toBeVisible()
  return menu
}

/** The notice is one band across the page, right under the header, in its colour. */
async function isStrip(page: Page, text: string, tone: string) {
  const alert = page.getByRole('alert')
  await expect(alert).toHaveText(text)
  await expect(alert).toHaveCSS('background-color', rgb(LIGHT[tone]))
  const header = (await page.locator('header').boundingBox())!
  const band = (await alert.boundingBox())!
  expect(band.x).toBe(header.x)
  expect(band.width).toBe(header.width)
  expect(Math.abs(band.y - (header.y + header.height))).toBeLessThan(1)
}

async function changePassword(page: Page) {
  await page.getByLabel(EN.cur, { exact: true }).fill(OLD)
  await page.getByLabel(EN.new, { exact: true }).fill(NEW)
  await page.getByLabel(EN.again, { exact: true }).fill(NEW)
  await page.getByRole('button', { name: EN.save, exact: true }).click()
}

// -- the words ----------------------------------------------------------------

test('the inbox words are COPY-INBOX.md, key for key and letter for letter', () => {
  const table = copyTable()
  expect(Object.keys(table.en).length).toBeGreaterThan(60)
  expect(WORKBENCH_INBOX_TEXT.en).toEqual(table.en)
  expect(WORKBENCH_INBOX_TEXT.zh).toEqual(table.zh)
})

// -- the header ---------------------------------------------------------------

for (const width of [375, 999]) {
  test(`at ${width} pixels the header is the mark and the account button, in either language`, async ({
    page,
    backend,
  }) => {
    backend.on('GET', SESSION, () => signedInAs(LONG, 'supervisor'))
    await page.setViewportSize({ width, height: 812 })
    await page.goto('/workbench')
    await listed(page)

    const header = page.locator('header')
    await expect(header).toHaveCount(1)
    await expect(header).toHaveText(`AI Chatbot${LONG}`)
    await expect(header.getByRole('button')).toHaveCount(1)
    await expect(accountButton(page, LONG)).toBeVisible()
    await expect(accountButton(page, LONG)).toHaveAttribute('aria-haspopup', 'dialog')
    for (const hidden of [EN.ch_h, 'Password', EN.out, 'English', '中文', EN.to_dark]) {
      await expect(page.getByRole('button', { name: hidden, exact: true })).toHaveCount(0)
    }
    await expect(page.getByText(EN.lead, { exact: true })).toHaveCount(0)
    await expect(page.getByText(EN.inbox, { exact: true })).toHaveCount(0)
    await expect(page.locator('dialog')).toHaveCount(0)

    // The username: one element of its own, cut, and whole in its title.
    const name = page.getByText(LONG, { exact: true })
    await expect(name).toHaveCount(1)
    await expect(name).toBeVisible()
    await expect(name).toHaveAttribute('title', LONG)
    await expect(name).toHaveCSS('text-overflow', 'ellipsis')
    expect(await name.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true)
    await fitsAcross(page)

    const menu = await openMenu(page, LONG)
    await fitsAcross(page)
    await menu.getByRole('button', { name: '中文', exact: true }).click()
    await expect(page.locator('html')).toHaveAttribute('lang', 'zh-CN')
    await menuOf(page, true).getByRole('button', { name: IN_ZH.close, exact: true }).click()
    await expect(page.locator('dialog')).toHaveCount(0)

    await listed(page, true)
    await expect(accountButton(page, LONG, true)).toBeVisible()
    await expect(header.getByRole('button')).toHaveCount(1)
    await expect(page.getByText(LONG, { exact: true })).toHaveCount(1)
    await fitsAcross(page)
    await accountButton(page, LONG, true).click()
    await expect(menuOf(page, true)).toBeVisible()
    await fitsAcross(page)
    expect(paths(backend)).toEqual([`GET ${SESSION}`])
  })
}

test('from 1000 pixels the header is as before, and it follows the window both ways', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  await page.setViewportSize({ width: 1000, height: 800 })
  await page.goto('/workbench')
  await listed(page)

  const wide = async () => {
    await expect(page.getByRole('button', { name: EN.ch_h, exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: EN.out, exact: true })).toBeVisible()
    await expect(page.getByRole('group', { name: EN.lang_label })).toBeVisible()
    await expect(page.getByRole('button', { name: EN.to_dark })).toBeVisible()
    await expect(page.getByText(EN.inbox, { exact: true })).toBeVisible()
    await expect(page.getByText(EN.agent, { exact: true })).toBeVisible()
    await expect(page.getByText(USERNAME, { exact: true })).toHaveCount(1)
    await expect(page.getByText(USERNAME, { exact: true })).toBeVisible()
    await expect(accountButton(page)).toHaveCount(0)
    await expect(page.locator('header')).toHaveCount(1)
    await fitsAcross(page)
  }
  const narrow = async () => {
    await expect(accountButton(page)).toBeVisible()
    await expect(page.getByRole('button', { name: EN.ch_h, exact: true })).toHaveCount(0)
    await expect(page.getByRole('button', { name: EN.out, exact: true })).toHaveCount(0)
    await expect(page.getByText(EN.agent, { exact: true })).toHaveCount(0)
    await expect(page.getByText(USERNAME, { exact: true })).toHaveCount(1)
    await expect(page.locator('header')).toHaveCount(1)
    await fitsAcross(page)
  }

  await wide()
  await page.setViewportSize({ width: 999, height: 800 })
  await narrow()
  await page.setViewportSize({ width: 1000, height: 800 })
  await wide()

  // A menu open when the window widens goes with the narrow header, and stays shut.
  await page.setViewportSize({ width: 999, height: 800 })
  await openMenu(page)
  await page.setViewportSize({ width: 1000, height: 800 })
  await wide()
  await expect(page.locator('dialog')).toHaveCount(0)
  await page.setViewportSize({ width: 999, height: 800 })
  await narrow()
  await expect(page.locator('dialog')).toHaveCount(0)
  expect(paths(backend)).toEqual([`GET ${SESSION}`])
})

// -- the account menu ---------------------------------------------------------

test.describe('on a 375-pixel phone', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('the account menu says who, switches language and theme, and is the board', async ({ page, backend }) => {
    backend.on('GET', SESSION, () => SIGNED_IN)
    await page.goto('/workbench')

    const menu = await openMenu(page)
    await expect(accountButton(page)).toHaveAttribute('aria-expanded', 'true')
    await expect(menu.getByText(USERNAME, { exact: true })).toBeVisible()
    await expect(menu.getByText(EN.agent, { exact: true })).toBeVisible()
    await expect(menu.getByRole('button', { name: EN.ch_h, exact: true })).toBeVisible()
    await expect(menu.getByRole('button', { name: EN.out, exact: true })).toBeVisible()
    await expect(menu.getByRole('button', { name: IN_EN.close, exact: true })).toBeVisible()
    expect(await missingPaths(page, 'inbox-phone-menu')).toEqual([])
    // Against the bottom edge.
    const box = (await menu.boundingBox())!
    expect(Math.abs(box.y + box.height - 812)).toBeLessThan(1)

    await menu.getByRole('button', { name: EN.to_dark }).click()
    await expect(page.locator('html')).toHaveAttribute('data-wb-theme', 'dark')
    await expect(menu.getByRole('button', { name: EN.to_light })).toBeVisible()

    await menu.getByRole('button', { name: '中文', exact: true }).click()
    const zh = menuOf(page, true)
    await expect(zh).toBeVisible()
    await expect(zh.getByRole('button', { name: '中文', exact: true })).toHaveAttribute('aria-pressed', 'true')
    await expect(zh.getByText(ZH.agent, { exact: true })).toBeVisible()
    await expect(zh.getByRole('button', { name: ZH.ch_h, exact: true })).toBeVisible()
    await expect(zh.getByRole('button', { name: ZH.out, exact: true })).toBeVisible()
    await expect(zh.getByRole('button', { name: IN_ZH.close, exact: true })).toBeVisible()
    await expect(accountButton(page, USERNAME, true)).toBeVisible()

    await page.reload()
    await expect(page.locator('html')).toHaveAttribute('data-wb-theme', 'dark')
    await expect(page.locator('html')).toHaveAttribute('lang', 'zh-CN')
    await expect(page.locator('dialog')).toHaveCount(0)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `GET ${SESSION}`])
  })

  for (const { how, close } of [
    {
      how: 'the close button',
      close: (page: Page) => menuOf(page).getByRole('button', { name: IN_EN.close, exact: true }).click(),
    },
    { how: 'Esc', close: (page: Page) => page.keyboard.press('Escape') },
    { how: 'a click outside', close: (page: Page) => page.mouse.click(8, 8) },
  ]) {
    test(`${how} closes the menu, leaves nothing of it, and gives the focus back`, async ({ page, backend }) => {
      backend.on('GET', SESSION, () => SIGNED_IN)
      await page.goto('/workbench')

      for (let round = 0; round < 2; round += 1) {
        const menu = await openMenu(page)
        // The focus stays in the menu.
        expect(await menu.evaluate((element) => element.contains(document.activeElement))).toBe(true)
        await close(page)
        await expect(page.locator('dialog')).toHaveCount(0)
        await expect(page.getByRole('button', { name: EN.out, exact: true })).toHaveCount(0)
        await expect(page.getByText(EN.agent, { exact: true })).toHaveCount(0)
        await expect(page.getByText(USERNAME, { exact: true })).toHaveCount(1)
        await expect(accountButton(page)).toBeFocused()
        await expect(accountButton(page)).toHaveAttribute('aria-expanded', 'false')
      }
      await listed(page)
      expect(paths(backend)).toEqual([`GET ${SESSION}`])
    })
  }

  test('a click inside the menu does not close it', async ({ page, backend }) => {
    backend.on('GET', SESSION, () => SIGNED_IN)
    await page.goto('/workbench')

    const menu = await openMenu(page)
    await menu.getByText(USERNAME, { exact: true }).click()
    await expect(menu).toBeVisible()
  })

  test('changing the password from the menu, then the band under the header says so', async ({ page, backend }) => {
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('POST', PASSWORD, () => DONE)
    await page.goto('/workbench')

    const menu = await openMenu(page)
    await menu.getByRole('button', { name: EN.ch_h, exact: true }).click()
    await expect(page.getByRole('heading', { name: EN.ch_h })).toBeVisible()
    await changePassword(page)

    await listed(page)
    await expect(page.locator('dialog')).toHaveCount(0)
    await isStrip(page, EN.changed, '--wb-ok-bg')
    await fitsAcross(page)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${PASSWORD}`, `GET ${SESSION}`])
  })

  test('signing out from the menu: a failure closes it and shows the band; a 204 goes to the sign-in', async ({
    page,
    backend,
  }) => {
    let out: Reply = { status: 503, body: { detail: 'database_unreachable' } }
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('DELETE', SESSION, () => out)
    await page.goto('/workbench')

    const menu = await openMenu(page)
    await menu.getByRole('button', { name: EN.out, exact: true }).click()
    await expect(page.locator('dialog')).toHaveCount(0)
    await isStrip(page, EN.not_out, '--wb-err-bg')
    await expect(page.getByRole('alert')).toBeVisible()
    await expect(accountButton(page)).toBeFocused()
    await fitsAcross(page)

    out = DONE
    const again = await openMenu(page)
    await expect(again.getByRole('button', { name: EN.out, exact: true })).toBeEnabled()
    await again.getByRole('button', { name: EN.out, exact: true }).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    const sent = backend.calls.filter((call) => call.method === 'DELETE')
    expect(sent).toHaveLength(2)
    for (const call of sent) expect(call.headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `DELETE ${SESSION}`, `DELETE ${SESSION}`])
  })

  test('signing out from the menu with a session swapped in another tab: the yellow band', async ({
    page,
    backend,
  }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => reading)
    await page.goto('/workbench')
    await listed(page)

    backend.csrfToken = 'another-tab-token'
    reading = { status: 200, body: { ...WORKBENCH_SESSION, username: 'someone-else', csrf_token: 'another-tab-token' } }
    const menu = await openMenu(page)
    await menu.getByRole('button', { name: EN.out, exact: true }).click()

    await expect(accountButton(page, 'someone-else')).toBeVisible()
    await expect(page.locator('dialog')).toHaveCount(0)
    await isStrip(page, EN.out_tab, '--wb-warn-bg')
    await fitsAcross(page)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `DELETE ${SESSION}`, `GET ${SESSION}`])
  })
})

// -- the notices on the wide header -------------------------------------------

test('from 1000 pixels a sign-out not confirmed is the red band under the header', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('DELETE', SESSION, () => ({ offline: true }))
  await page.goto('/workbench')

  await page.getByRole('button', { name: EN.out, exact: true }).click()
  await isStrip(page, EN.not_out, '--wb-err-bg')
  await expect(page.getByRole('button', { name: EN.out, exact: true })).toBeEnabled()
  await fitsAcross(page)
  expect(paths(backend)).toEqual([`GET ${SESSION}`, `DELETE ${SESSION}`])
})

test('from 1000 pixels a password changed is the green band under the header', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('POST', PASSWORD, () => DONE)
  await page.goto('/workbench')

  await page.getByRole('button', { name: EN.ch_h, exact: true }).click()
  await changePassword(page)
  await listed(page)
  await isStrip(page, EN.changed, '--wb-ok-bg')
  expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${PASSWORD}`, `GET ${SESSION}`])
})

test('from 1000 pixels a session changed in another tab is the yellow band under the header', async ({
  page,
  backend,
}) => {
  const other = { ...WORKBENCH_SESSION, username: 'someone-else', csrf_token: 'another-tab-token' }
  let reading: Reply = SIGNED_IN
  backend.on('GET', SESSION, () => reading)
  backend.on('POST', PASSWORD, () => DONE)
  await page.goto('/workbench')

  await page.getByRole('button', { name: EN.ch_h, exact: true }).click()
  backend.csrfToken = other.csrf_token
  reading = { status: 200, body: other }
  await changePassword(page)
  await listed(page)
  await expect(page.getByText(other.username, { exact: true })).toBeVisible()
  await isStrip(page, EN.other_tab, '--wb-warn-bg')
  expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${PASSWORD}`, `GET ${SESSION}`])
})

// -- the list of conversations (CHAT-TASK-106) --------------------------------

type FilterKey = 'all' | 'waiting' | 'team' | 'mine'

// The afternoon the made-up list is of, where it is written.
const NOW = workbenchMoment('15:00')
const SIGNED_OUT: Reply = { status: 401, body: { detail: 'not_authenticated' } }
const TEMPORARY: Reply = { status: 200, body: { ...WORKBENCH_SESSION, must_change_password: true } }

/** WORKBENCH_ROWS as the README says to show them. */
const NUMBERS = [
  '+60100000101',
  '+60100000102',
  '+60100000103',
  '+60100000104',
  'MY.00000000000106',
  '+60100000107',
  '+60100000105',
]
const TIMES = {
  en: ['2:21 pm', '2:14 pm', '2:09 pm', '1:47 pm', '11:30 am', '10:05 am', 'Dec 16'],
  zh: ['下午 2:21', '下午 2:14', '下午 2:09', '下午 1:47', '上午 11:30', '上午 10:05', '12月16日'],
}
const GROUPS = ['Bookings', 'Bookings', null, 'Billing', null, null, null]

function tags(words: typeof IN_EN): string[] {
  return [words.t_you, words.waiting, words.t_ai, words.t_who.replace('{name}', 'alex'), words.t_phone, words.t_team, words.t_ai]
}

function filterButton(page: Page, key: FilterKey, zh = false) {
  return page.getByRole('button', { name: (zh ? IN_ZH : IN_EN)[key], exact: true })
}

function numbersBox(page: Page, zh = false) {
  return page.getByRole('combobox', { name: (zh ? IN_ZH : IN_EN).numbers, exact: true })
}

/** The rows of the list; the skeleton's while it reads. */
function rows(page: Page) {
  return page.locator('.wb-list li')
}

function skeleton(page: Page) {
  return page.locator('.wb-list [aria-busy="true"]')
}

/** A page of the list: WORKBENCH_LIST with some of it changed. */
function list(changed: Partial<WorkbenchConversations>): Reply {
  return { status: 200, body: { ...WORKBENCH_LIST, ...changed } }
}

function only(...conversations: WorkbenchSummary[]): Reply {
  return list({ conversations })
}

function viewOf(request: { url(): string }): string | null {
  return new URL(request.url()).searchParams.get('view')
}

/** A reply the test lets go of when it is ready. */
function held() {
  let release!: (reply: Reply) => void
  const reply = new Promise<Reply>((resolve) => {
    release = resolve
  })
  return { reply, release: (answer: Reply) => release(answer) }
}

/** Waits for the list's answer to a view to reach the page, and the page to have had a turn at it. */
async function answered(page: Page, view: string, release: () => void) {
  const response = page.waitForResponse((each) => each.url().includes(CONVERSATIONS) && each.url().includes(`view=${view}`))
  release()
  await response
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 100)))
}

/** Neither the page nor the list scrolls sideways. */
async function listFitsAcross(page: Page) {
  await fitsAcross(page)
  const scroller = page.locator('.wb-rows')
  await expect(scroller).toHaveCount(1)
  expect(await scroller.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
}

test.describe('the list', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  test.beforeEach(async ({ page, backend }) => {
    await page.clock.setFixedTime(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
  })

  test('each row is number, moment, tag and group as the README says, in English and in Chinese', async ({
    page,
    backend,
  }) => {
    await page.goto('/workbench')
    await listed(page)

    const each = rows(page)
    await expect(each).toHaveCount(NUMBERS.length)
    await expect(each.locator('.wb-num')).toHaveText(NUMBERS)
    await expect(each.locator('.wb-when')).toHaveText(TIMES.en)
    await expect(each.locator('.wb-badge')).toHaveText(tags(IN_EN))
    for (const [index, group] of GROUPS.entries()) {
      const meta = each.nth(index).locator('.wb-meta')
      if (group === null) await expect(meta).toHaveCount(0)
      else await expect(meta).toHaveText(group)
    }
    // The tags' colours: mine blue, waiting yellow, AI outlined.
    await expect(each.nth(0).locator('.wb-badge')).toHaveCSS('background-color', rgb(LIGHT['--wb-chip']))
    await expect(each.nth(1).locator('.wb-badge')).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
    await expect(each.nth(2).locator('.wb-badge')).toHaveCSS('color', rgb(LIGHT['--wb-tool']))
    // Each row is one button, which opens its chat (CHAT-TASK-107); none is open yet.
    await expect(each.first().getByRole('button')).toHaveCount(1)
    await expect(each.first().getByRole('link')).toHaveCount(0)
    await expect(page.locator('[aria-current]')).toHaveCount(0)

    await expect(numbersBox(page).locator('option')).toHaveText([IN_EN.numbers, '+60100000001', '+60100000002'])
    await expect(numbersBox(page)).toHaveCSS('appearance', 'none')
    expect(await missingPaths(page, 'inbox-none')).toEqual([])

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await listed(page, true)
    await expect(each.locator('.wb-num')).toHaveText(NUMBERS)
    await expect(each.locator('.wb-when')).toHaveText(TIMES.zh)
    await expect(each.locator('.wb-badge')).toHaveText(tags(IN_ZH))
    await expect(numbersBox(page, true).locator('option')).toHaveText([IN_ZH.numbers, '+60100000001', '+60100000002'])
    for (const key of ['all', 'waiting', 'team', 'mine'] as const) await expect(filterButton(page, key, true)).toBeVisible()
    // Switching language reads nothing again.
    expect(reads(backend)).toEqual([{ view: 'all' }])
  })

  test('the four filters and the numbers each ask with their own parameters, the number kept across filters', async ({
    page,
    backend,
  }) => {
    await page.goto('/workbench')
    await listed(page)

    const asked = async (key: FilterKey, query: Record<string, string>) => {
      await expect.poll(() => reads(backend).at(-1)).toEqual(query)
      await expect(filterButton(page, key)).toHaveAttribute('aria-pressed', 'true')
      await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS)
    }
    await asked('all', { view: 'all' })
    await filterButton(page, 'waiting').click()
    await asked('waiting', { view: 'requested' })
    await expect(filterButton(page, 'all')).toHaveAttribute('aria-pressed', 'false')
    await filterButton(page, 'team').click()
    await asked('team', { view: 'human' })
    await filterButton(page, 'mine').click()
    await asked('mine', { view: 'mine' })

    await numbersBox(page).selectOption({ label: '+60100000002' })
    await asked('mine', { view: 'mine', channel: '2' })
    await filterButton(page, 'all').click()
    await asked('all', { view: 'all', channel: '2' })
    await expect(numbersBox(page)).toHaveValue('2')
    await numbersBox(page).selectOption({ label: IN_EN.numbers })
    await asked('all', { view: 'all' })
    expect(reads(backend)).toHaveLength(7)
  })

  test('with only one number there is no drop-down for it', async ({ page, backend }) => {
    backend.on('GET', CONVERSATIONS, () => list({ channels: [WORKBENCH_CHANNELS[0]] }))
    await page.goto('/workbench')
    await listed(page)
    await expect(page.getByRole('combobox')).toHaveCount(0)
    await expect(page.getByText(IN_EN.numbers)).toHaveCount(0)
  })

  test('Show more adds the next page after the rows, each once; one not read keeps the rows and the button', async ({
    page,
    backend,
  }) => {
    let second: Reply = { status: 503, body: { detail: 'database_unreachable' } }
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.get('cursor') === 'page-2'
        ? second
        : list({ conversations: WORKBENCH_ROWS.slice(0, 3), next_page: 'page-2' }),
    )
    await page.goto('/workbench')
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS.slice(0, 3))

    const more = page.getByRole('button', { name: IN_EN.more, exact: true })
    await more.click()
    await expect(page.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(more).toBeEnabled()
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS.slice(0, 3))
    await expect(page.getByRole('heading', { name: IN_EN.list_bad })).toHaveCount(0)

    // The third row again, as a page boundary can give it: shown once.
    second = list({ conversations: WORKBENCH_ROWS.slice(2, 5), next_page: null })
    await more.click()
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS.slice(0, 5))
    await expect(more).toHaveCount(0)
    await expect(page.getByText(IN_EN.bad_sub, { exact: true })).toHaveCount(0)
    expect(reads(backend)).toEqual([
      { view: 'all' },
      { view: 'all', cursor: 'page-2' },
      { view: 'all', cursor: 'page-2' },
    ])
  })

  test('while a filter is read the skeleton shows, and an answer to an earlier filter is dropped', async ({
    page,
    backend,
  }) => {
    const waiting = held()
    backend.on('GET', CONVERSATIONS, (request) => {
      const view = viewOf(request)
      if (view === 'requested') return waiting.reply
      if (view === 'human') return only(workbenchSummary(201, { state: 'human', assignee: { id: 8, name: 'alex' } }))
      return list({})
    })
    await page.goto('/workbench')
    await listed(page)

    await filterButton(page, 'waiting').click()
    await expect(skeleton(page)).toBeVisible()
    await expect(page.getByText('+60100000103', { exact: true })).toHaveCount(0)
    // The number picked earlier is still there to pick from.
    await expect(numbersBox(page)).toBeVisible()

    await filterButton(page, 'team').click()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000201'])
    await answered(page, 'requested', () => waiting.release(only(workbenchSummary(301))))
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000201'])
    await expect(filterButton(page, 'team')).toHaveAttribute('aria-pressed', 'true')
    await expect(page.getByText('+60100000301', { exact: true })).toHaveCount(0)
  })

  test('the first read shows the skeleton under the filters, which stops moving when motion is reduced', async ({
    page,
    backend,
  }) => {
    const first = held()
    backend.on('GET', CONVERSATIONS, () => first.reply)
    await page.goto('/workbench')

    await expect(skeleton(page)).toBeVisible()
    await expect(skeleton(page).locator('li')).toHaveCount(5)
    const bone = skeleton(page).locator('.wb-bone').first()
    await expect(bone).toHaveCSS('animation-name', 'wb-bone')
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await expect(bone).toHaveCSS('animation-name', 'none')
    await expect(page.getByRole('group', { name: EN.inbox, exact: true })).toBeVisible()

    first.release(list({}))
    await expect(skeleton(page)).toHaveCount(0)
    await expect(rows(page)).toHaveCount(NUMBERS.length)
  })

  test('nothing in a filter: Waiting says no one is waiting, the others that there is nothing', async ({
    page,
    backend,
  }) => {
    backend.on('GET', CONVERSATIONS, () => only())
    await page.goto('/workbench')

    const says = async (heading: string, sub: string) => {
      await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible()
      await expect(page.getByText(sub, { exact: true })).toBeVisible()
      await expect(rows(page)).toHaveCount(0)
    }
    await says(IN_EN.empty_h, IN_EN.empty_sub)
    expect(await missingPaths(page, 'inbox-empty')).toEqual([])
    await filterButton(page, 'waiting').click()
    await says(IN_EN.empty_f, IN_EN.empty_f_sub)
    await filterButton(page, 'team').click()
    await says(IN_EN.empty_h, IN_EN.empty_sub)
    await filterButton(page, 'mine').click()
    await says(IN_EN.empty_h, IN_EN.empty_sub)

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await filterButton(page, 'waiting', true).click()
    await says(IN_ZH.empty_f, IN_ZH.empty_f_sub)
    await filterButton(page, 'all', true).click()
    await says(IN_ZH.empty_h, IN_ZH.empty_sub)
  })

  const UNREAD: { name: string; reply: Reply }[] = [
    { name: 'a 503', reply: { status: 503, body: { detail: 'database_unreachable' } } },
    { name: 'no network', reply: { offline: true } },
    { name: 'a 200 that is not JSON', reply: { status: 200, text: '<!doctype html><title>Not the API</title>' } },
    { name: 'a 200 missing a field', reply: { status: 200, body: { ...WORKBENCH_LIST, next_page: undefined } } },
    {
      name: 'a 200 with a row of the wrong type',
      reply: list({ conversations: [{ ...workbenchSummary(101), id: '101' } as unknown as WorkbenchSummary] }),
    },
    {
      name: 'a 200 with a row missing a field',
      reply: list({ conversations: [{ ...workbenchSummary(101), assigning: undefined } as unknown as WorkbenchSummary] }),
    },
  ]

  for (const { name, reply } of UNREAD) {
    test(`a list answered with ${name} is not read, and trying again reads it`, async ({ page, backend }) => {
      let answer = reply
      backend.on('GET', CONVERSATIONS, () => answer)
      await page.goto('/workbench')

      await expect(page.getByRole('heading', { name: IN_EN.list_bad, exact: true })).toBeVisible()
      await expect(page.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
      await expect(rows(page)).toHaveCount(0)
      // No number to pick yet: they come with the list.
      await expect(page.getByRole('combobox')).toHaveCount(0)

      answer = list({})
      await page.getByRole('button', { name: EN.retry, exact: true }).click()
      await listed(page)
      await expect(page.getByRole('heading', { name: IN_EN.list_bad })).toHaveCount(0)
      expect(reads(backend)).toEqual([{ view: 'all' }, { view: 'all' }])
      expect(paths(backend)).toEqual([`GET ${SESSION}`])
    })
  }

  test('a filter not read says so, keeps the filter and the number, and tries that again', async ({ page, backend }) => {
    let failing = true
    backend.on('GET', CONVERSATIONS, (request) =>
      failing && viewOf(request) === 'mine' ? { status: 503, body: { detail: 'database_unreachable' } } : list({}),
    )
    await page.goto('/workbench')
    await listed(page)
    await numbersBox(page).selectOption({ label: '+60100000001' })
    await filterButton(page, 'mine').click()
    await expect(page.getByRole('heading', { name: IN_EN.list_bad, exact: true })).toBeVisible()
    await expect(page.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(filterButton(page, 'mine')).toHaveAttribute('aria-pressed', 'true')
    await expect(numbersBox(page)).toHaveValue('1')
    expect(await missingPaths(page, 'inbox-failed')).toEqual([])

    failing = false
    await page.getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS)
    expect(reads(backend).at(-1)).toEqual({ view: 'mine', channel: '1' })
  })

  // -- the session, through the list's reads --------------------------------------

  test('a 401 goes to the sign-in, told the session has ended', async ({ page, backend }) => {
    backend.on('GET', CONVERSATIONS, () => SIGNED_OUT)
    await page.goto('/workbench')

    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(EN.expired)
    await expect(page.getByRole('alert')).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
    expect(paths(backend)).toEqual([`GET ${SESSION}`])
  })

  test('a 401 to Show more goes to the sign-in too', async ({ page, backend }) => {
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.has('cursor') ? SIGNED_OUT : list({ next_page: 'page-2' }),
    )
    await page.goto('/workbench')
    await page.getByRole('button', { name: IN_EN.more, exact: true }).click()

    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(EN.expired)
  })

  test('a 403 password_change_required reads the session again and goes where it says', async ({ page, backend }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => {
      const now = reading
      reading = TEMPORARY
      return now
    })
    backend.on('GET', CONVERSATIONS, () => ({ status: 403, body: { detail: 'password_change_required' } }))
    await page.goto('/workbench')

    await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
    await expect(page.getByRole('group', { name: EN.inbox, exact: true })).toHaveCount(0)
    await expect(page.getByRole('alert')).toHaveCount(0)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `GET ${SESSION}`])
    expect(reads(backend)).toHaveLength(1)
  })

  test('another 403 is only "not read"', async ({ page, backend }) => {
    backend.on('GET', CONVERSATIONS, () => ({ status: 403, body: { detail: 'csrf_failed' } }))
    await page.goto('/workbench')
    await expect(page.getByRole('heading', { name: IN_EN.list_bad, exact: true })).toBeVisible()
    expect(paths(backend)).toEqual([`GET ${SESSION}`])
  })

  test('an answer that comes after going to change the password does nothing', async ({ page, backend }) => {
    const late = held()
    backend.on('GET', CONVERSATIONS, () => late.reply)
    await page.goto('/workbench')
    await expect.poll(() => reads(backend).length).toBe(1)

    await page.getByRole('button', { name: EN.ch_h, exact: true }).click()
    await expect(page.getByRole('heading', { name: EN.ch_h })).toBeVisible()
    await answered(page, 'all', () => late.release(SIGNED_OUT))
    await expect(page.getByRole('heading', { name: EN.ch_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
    expect(paths(backend)).toEqual([`GET ${SESSION}`])
  })

  for (const { name, reply } of [
    { name: 'a 401', reply: SIGNED_OUT },
    { name: 'a 403 password_change_required', reply: { status: 403, body: { detail: 'password_change_required' } } as Reply },
  ]) {
    test(`${name} that comes after signing out does nothing`, async ({ page, backend }) => {
      const late = held()
      backend.on('GET', CONVERSATIONS, () => late.reply)
      backend.on('DELETE', SESSION, () => DONE)
      await page.goto('/workbench')
      await expect.poll(() => reads(backend).length).toBe(1)

      await page.getByRole('button', { name: EN.out, exact: true }).click()
      await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
      await answered(page, 'all', () => late.release(reply))
      await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
      await expect(page.getByRole('alert')).toHaveCount(0)
      expect(paths(backend)).toEqual([`GET ${SESSION}`, `DELETE ${SESSION}`])
    })
  }

  // -- the layout -------------------------------------------------------------------

  test('two columns from 1000 pixels, the right one asking to pick a chat over the grid and the company; one at 999', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1000, height: 800 })
    await page.goto('/workbench')
    await listed(page)

    const column = page.locator('.wb-list')
    const pane = page.locator('.wb-pane')
    await expect(pane).toBeVisible()
    const left = (await column.boundingBox())!
    const right = (await pane.boundingBox())!
    expect(left.x).toBe(0)
    expect(left.width).toBe(372)
    expect(left.x + left.width).toBeLessThanOrEqual(right.x)
    expect(right.y).toBeLessThan(left.y + left.height)
    expect(right.x + right.width).toBeLessThanOrEqual(1000)
    await expect(pane.getByText('Acuven Technology', { exact: true })).toBeVisible()
    // inbox-none: nothing open yet.
    await expect(pane.getByRole('heading', { name: IN_EN.none_h, exact: true })).toBeVisible()
    await expect(pane.getByText(IN_EN.none_sub, { exact: true })).toBeVisible()
    // The page is the window's height; the list scrolls inside it.
    const whole = (await page.locator('.wb-page').boundingBox())!
    expect(whole.height).toBe(800)

    await page.setViewportSize({ width: 999, height: 800 })
    await expect(pane).toHaveCount(0)
    await expect(page.getByText('Acuven Technology', { exact: true })).toHaveCount(0)
    await expect(page.getByText(IN_EN.none_h)).toHaveCount(0)
    const alone = (await column.boundingBox())!
    expect(alone.x).toBe(0)
    expect(alone.width).toBe(999)
    await listed(page)
    await fitsAcross(page)
  })

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('the list does not scroll sideways, long names and all, in either language', async ({ page, backend }) => {
      const long = [
        ...WORKBENCH_ROWS,
        workbenchSummary(108, {
          customer_ref: `MY.${'0'.repeat(48)}`,
          state: 'human',
          assignee: { id: 9, name: 'a-colleague-whose-username-goes-on-and-on' },
          group: { id: 3, name: 'A group whose name goes on and on and on and on' },
        }),
      ]
      backend.on('GET', CONVERSATIONS, () => only(...long))
      await page.goto('/workbench')
      await listed(page)
      await expect(rows(page)).toHaveCount(long.length)
      await listFitsAcross(page)
      expect(await missingPaths(page, 'inbox-phone')).toEqual([])

      const menu = await openMenu(page)
      await menu.getByRole('button', { name: '中文', exact: true }).click()
      await menuOf(page, true).getByRole('button', { name: IN_ZH.close, exact: true }).click()
      await listed(page, true)
      await expect(rows(page).locator('.wb-when').first()).toHaveText(TIMES.zh[0])
      await listFitsAcross(page)
      expect(await missingPaths(page, 'inbox-phone-zh')).toEqual([])
    })

    test('a filter with nothing in it is the board', async ({ page, backend }) => {
      backend.on('GET', CONVERSATIONS, (request) => (viewOf(request) === 'requested' ? only() : list({})))
      await page.goto('/workbench')
      await listed(page)
      await filterButton(page, 'waiting').click()
      await expect(page.getByRole('heading', { name: IN_EN.empty_f, exact: true })).toBeVisible()
      await fitsAcross(page)
      expect(await missingPaths(page, 'inbox-filter-empty-phone')).toEqual([])
    })
  })

  // -- what is asked and what is kept -------------------------------------------------

  test('only the session, the password and the list are asked; no number or token kept anywhere', async ({
    page,
    backend,
  }) => {
    let reading: Reply = SIGNED_OUT
    backend.on('GET', SESSION, () => reading)
    backend.on('POST', SESSION, () => SIGNED_IN)
    backend.on('POST', PASSWORD, () => {
      reading = SIGNED_IN
      return DONE
    })
    backend.on('DELETE', SESSION, () => DONE)
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.has('cursor')
        ? only(workbenchSummary(109))
        : list({ next_page: 'page-2' }),
    )
    await page.goto('/workbench')

    await page.getByLabel(EN.company, { exact: true }).fill('demo-shop')
    await page.getByLabel(EN.user, { exact: true }).fill(USERNAME)
    await page.getByLabel(EN.pw, { exact: true }).fill(OLD)
    await page.getByRole('button', { name: EN.in_b, exact: true }).click()
    await listed(page)
    await filterButton(page, 'waiting').click()
    await numbersBox(page).selectOption({ label: '+60100000002' })
    await filterButton(page, 'all').click()
    await page.getByRole('button', { name: IN_EN.more, exact: true }).click()
    await expect(page.getByText('+60100000109', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: EN.ch_h, exact: true }).click()
    await changePassword(page)
    await listed(page)
    await page.getByRole('button', { name: EN.out, exact: true }).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()

    const allowed = [`GET ${SESSION}`, `POST ${SESSION}`, `POST ${PASSWORD}`, `DELETE ${SESSION}`, `GET ${CONVERSATIONS}`]
    for (const call of backend.calls) expect(allowed).toContain(`${call.method} ${call.path}`)
    const changing = backend.calls.filter((call) => call.method !== 'GET').map((call) => `${call.method} ${call.path}`)
    expect(changing).toEqual([`POST ${SESSION}`, `POST ${PASSWORD}`, `DELETE ${SESSION}`])
    for (const query of reads(backend)) {
      expect(Object.keys(query).every((key) => ['view', 'channel', 'cursor'].includes(key))).toBe(true)
      expect(Object.values(query).join(' ')).not.toContain(WORKBENCH_SESSION.csrf_token)
    }
    expect(reads(backend).length).toBeGreaterThanOrEqual(5)

    const kept = await page.evaluate(() =>
      JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage), window.location.href]),
    )
    for (const secret of ['60100000101', '60100000109', '00000000000106', '60100000002', WORKBENCH_SESSION.csrf_token]) {
      expect(kept).not.toContain(secret)
    }
    expect(page.url()).toMatch(/\/workbench$/)
  })
})

// -- one conversation (CHAT-TASK-107) ------------------------------------------

const NOT_FOUND: Reply = { status: 404, body: { detail: 'not_found' } }
const UNREACHABLE: Reply = { status: 503, body: { detail: 'database_unreachable' } }

function chatPath(id: number): string {
  return `${CONVERSATIONS}/${id}`
}

/** The reads of one conversation, by their parameters. */
function chatReads(backend: FakeBackend, id: number): Record<string, string>[] {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === chatPath(id)).map((call) => call.query)
}

/** A first page of a conversation, as the backend answers it. */
function opened(summary: WorkbenchSummary, messages: WorkbenchMessage[] = [workbenchMessage(1)], hasOlder = false): Reply {
  return { status: 200, body: workbenchDetail(summary, messages, hasOlder) }
}

function pagingBack(request: { url(): string }): boolean {
  return new URL(request.url()).searchParams.has('before')
}

/** The button of the row that shows `number`. */
function rowOf(page: Page, number: string) {
  return rows(page)
    .filter({ has: page.getByText(number, { exact: true }) })
    .getByRole('button')
}

function chat(page: Page) {
  return page.locator('.wb-conversation')
}

function heading(page: Page) {
  return chat(page).locator('.wb-chat-heads h1')
}

function handledBy(page: Page) {
  return chat(page).locator('.wb-chat-heads p')
}

function thread(page: Page) {
  return chat(page).locator('.wb-thread')
}

function olderButton(page: Page, zh = false) {
  return chat(page).getByRole('button', { name: (zh ? IN_ZH : IN_EN).older, exact: true })
}

function backButton(page: Page, zh = false) {
  return chat(page).getByRole('button', { name: (zh ? IN_ZH : IN_EN).back, exact: true })
}

/** The messages as they read, top to bottom: `# day` where a day starts, else who sent each and when. */
function threadLines(page: Page): Promise<string[]> {
  return thread(page).evaluate((element) =>
    [...element.querySelectorAll('.wb-day, .wb-msg')].map((child) =>
      child.classList.contains('wb-day') ? `# ${child.textContent}` : (child.querySelector('.wb-by')?.textContent ?? ''),
    ),
  )
}

function atBottom(page: Page): Promise<boolean> {
  return thread(page).evaluate((element) => Math.abs(element.scrollHeight - element.clientHeight - element.scrollTop) <= 1)
}

/** Waits for the answer to a conversation's read to reach the page, and the page to have had a turn at it. */
async function chatAnswered(page: Page, id: number, release: () => void) {
  const response = page.waitForResponse((each) => new URL(each.url()).pathname === chatPath(id))
  release()
  await response
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 100)))
}

/** None of `secrets` is in the browser's storage or the address. */
async function nothingKept(page: Page, secrets: string[]) {
  const kept = await page.evaluate(() =>
    JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage), window.location.href]),
  )
  for (const secret of secrets) expect(kept).not.toContain(secret)
  expect(page.url()).toMatch(/\/workbench$/)
}

test.describe('a conversation', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  test.beforeEach(async ({ page, backend }) => {
    await page.clock.setFixedTime(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
  })

  test('from 1000 pixels a row opens its chat beside the list, marked, read as the person’s own, as the board', async ({
    page,
    backend,
  }) => {
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()

    await expect(heading(page)).toHaveText('+60100000101')
    await expect(handledBy(page)).toHaveText(IN_EN.s_you)
    const bubbles = chat(page).locator('.wb-bubble')
    await expect(bubbles).toHaveText(WORKBENCH_MESSAGES.map((message) => message.body))
    expect(await threadLines(page)).toEqual(['# Today', '2:09 pm', 'AI · 2:09 pm', '2:14 pm', 'You · 2:19 pm', '2:21 pm'])
    await expect(bubbles.nth(0)).toHaveCSS('background-color', rgb(LIGHT['--wb-ask']))
    await expect(bubbles.nth(1)).toHaveCSS('background-color', rgb(LIGHT['--wb-reply']))
    await expect(bubbles.nth(3)).toHaveCSS('background-color', rgb(LIGHT['--wb-chip']))
    await expect(thread(page)).toHaveAttribute('tabindex', '0')

    // The row open is marked, and only it.
    await expect(rowOf(page, '+60100000101')).toHaveAttribute('aria-current', 'true')
    await expect(page.locator('[aria-current]')).toHaveCount(1)

    // Side by side: the list on the left, as wide as before, the chat to its right; no way back, nothing to pick.
    const left = (await page.locator('.wb-list').boundingBox())!
    const right = (await chat(page).boundingBox())!
    expect(left.x).toBe(0)
    expect(left.width).toBe(372)
    expect(right.x).toBeGreaterThanOrEqual(left.x + left.width)
    expect(right.x + right.width).toBeLessThanOrEqual(1440)
    expect(right.y).toBeLessThan(left.y + left.height)
    await expect(page.locator('.wb-list')).toBeVisible()
    await expect(backButton(page)).toHaveCount(0)
    await expect(page.getByText(IN_EN.none_h)).toHaveCount(0)
    await expect(page.getByRole('button', { name: EN.out, exact: true })).toBeVisible()
    expect(await missingPaths(page, 'inbox-desktop')).toEqual([])

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await expect(handledBy(page)).toHaveText(IN_ZH.s_you)
    expect(await threadLines(page)).toEqual(['# 今天', '下午 2:09', 'AI · 下午 2:09', '下午 2:14', '我 · 下午 2:19', '下午 2:21'])
    expect(await missingPaths(page, 'inbox-desktop-zh')).toEqual([])

    // Opened once, without `background` or anything else; switching language read nothing again.
    expect(chatReads(backend, 101)).toEqual([{}])
  })

  test('the header is the number and who has the chat, by the README’s table, in English and in Chinese', async ({
    page,
    backend,
  }) => {
    const byApp = workbenchSummary(108, { state: 'human', via: 'phone_app' })
    // Waiting since another day: the day goes before the time.
    const sinceMonday = { ...WORKBENCH_ROWS[6], state: 'requested', since: workbenchMoment('09:00', '2026-12-16') }
    const who = (words: typeof IN_EN) => words.s_who.replace('{name}', 'alex')
    const cases: { number: string; summary: WorkbenchSummary; en: string; zh: string; board?: string }[] = [
      { number: '+60100000103', summary: WORKBENCH_ROWS[2], en: IN_EN.s_ai, zh: IN_ZH.s_ai, board: 'chat-ai' },
      { number: '+60100000101', summary: WORKBENCH_ROWS[0], en: IN_EN.s_you, zh: IN_ZH.s_you },
      { number: '+60100000104', summary: WORKBENCH_ROWS[3], en: who(IN_EN), zh: who(IN_ZH), board: 'chat-other' },
      {
        number: '+60100000102',
        summary: WORKBENCH_ROWS[1],
        en: 'Asked for a person at 2:12 pm',
        zh: '下午 2:12 要找真人',
        board: 'chat-waiting',
      },
      {
        number: 'MY.00000000000106',
        summary: WORKBENCH_ROWS[4],
        en: IN_EN.t_phone,
        zh: IN_ZH.t_phone,
        board: 'chat-phone-app',
      },
      { number: '+60100000108', summary: byApp, en: IN_EN.t_phone, zh: IN_ZH.t_phone },
      { number: '+60100000107', summary: WORKBENCH_ROWS[5], en: IN_EN.t_team, zh: IN_ZH.t_team },
      {
        number: '+60100000105',
        summary: sinceMonday,
        en: 'Asked for a person at Dec 16, 9:00 am',
        zh: '12月16日 上午 9:00 要找真人',
      },
    ]
    backend.on('GET', CONVERSATIONS, () => only(...WORKBENCH_ROWS, byApp))
    for (const { summary } of cases) backend.on('GET', chatPath(summary.id), () => opened(summary))
    await page.goto('/workbench')
    await listed(page)

    for (const each of cases) {
      await rowOf(page, each.number).click()
      await expect(heading(page)).toHaveText(each.number)
      await expect(handledBy(page)).toHaveText(each.en)
      if (each.board) expect(await missingPaths(page, each.board)).toEqual([])
    }
    await page.getByRole('button', { name: '中文', exact: true }).click()
    for (const each of cases) {
      await rowOf(page, each.number).click()
      await expect(heading(page)).toHaveText(each.number)
      await expect(handledBy(page)).toHaveText(each.zh)
    }
  })

  test('each kind of message is on its side, in its colour, saying who sent it, by day, and as written', async ({
    page,
    backend,
  }) => {
    const written = '<b>Bold?</b> <a href="https://example.com/">a link</a>\nsecond line\n\n  <img src=x onerror=alert(1)> *not bold*'
    const messages = [
      workbenchMessage(11, { body: written, created_at: workbenchMoment('09:00', '2026-12-16') }),
      workbenchMessage(12, { role: 'assistant', created_at: workbenchMoment('09:01', '2026-12-16') }),
      workbenchMessage(13, { created_at: workbenchMoment('18:30', '2026-12-19') }),
      workbenchMessage(14, {
        role: 'assistant',
        source: 'workbench',
        agent: { id: 7, name: USERNAME },
        created_at: workbenchMoment('18:40', '2026-12-19'),
      }),
      workbenchMessage(15, {
        role: 'assistant',
        source: 'workbench',
        agent: { id: 8, name: 'alex' },
        created_at: workbenchMoment('14:00'),
      }),
      workbenchMessage(16, { role: 'assistant', source: 'human', created_at: workbenchMoment('14:05') }),
      workbenchMessage(17, { role: 'assistant', source: 'crm_agent', created_at: workbenchMoment('14:06') }),
      workbenchMessage(18, { created_at: workbenchMoment('14:10') }),
    ]
    // Given out of order: shown smallest id first.
    const shuffled = [3, 0, 7, 1, 6, 2, 5, 4].map((index) => messages[index])
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], shuffled))
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()

    const each = chat(page).locator('.wb-msg')
    await expect(each).toHaveCount(messages.length)
    await expect(each.locator('.wb-bubble')).toHaveText(messages.map((message) => message.body))
    expect(await threadLines(page)).toEqual([
      '# Wednesday, Dec 16',
      '9:00 am',
      'AI · 9:01 am',
      '# Saturday, Dec 19',
      '6:30 pm',
      'You · 6:40 pm',
      '# Today',
      'alex · 2:00 pm',
      'Sent from phone · 2:05 pm',
      '2:06 pm',
      '2:10 pm',
    ])

    // The customer on the left in white; the AI on the right in dark blue; people on the right in light blue.
    const sides = ['in', 'ai', 'in', 'person', 'person', 'person', 'person', 'in'] as const
    const colour = { in: '--wb-ask', ai: '--wb-reply', person: '--wb-chip' }
    const area = (await thread(page).boundingBox())!
    for (const [index, side] of sides.entries()) {
      await expect(each.nth(index).locator('.wb-bubble')).toHaveCSS('background-color', rgb(LIGHT[colour[side]]))
      const box = (await each.nth(index).boundingBox())!
      if (side === 'in') expect(box.x - area.x).toBeLessThan(60)
      else expect(area.x + area.width - (box.x + box.width)).toBeLessThan(60)
    }

    // As written: every character, the line breaks kept, nothing made an element.
    const first = each.nth(0).locator('.wb-bubble')
    expect(await first.evaluate((element) => [element.textContent, element.childElementCount])).toEqual([written, 0])
    expect(await first.innerText()).toBe(written)
    await expect(first).toHaveCSS('white-space', 'pre-wrap')
    await expect(chat(page).locator('b, a, img')).toHaveCount(0)

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await expect(chat(page).locator('.wb-day').first()).toHaveText('12月16日 星期三')
    expect(await threadLines(page)).toEqual([
      '# 12月16日 星期三',
      '上午 9:00',
      'AI · 上午 9:01',
      '# 12月19日 星期六',
      '下午 6:30',
      '我 · 下午 6:40',
      '# 今天',
      'alex · 下午 2:00',
      '手机上发的 · 下午 2:05',
      '下午 2:06',
      '下午 2:10',
    ])
  })

  test('it opens scrolled to the bottom, and the messages scroll from the keyboard', async ({ page, backend }) => {
    const many = Array.from({ length: 30 }, (_, index) => workbenchMessage(index + 1))
    backend.on('GET', chatPath(103), () => opened(WORKBENCH_ROWS[2], many, true))
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000103').click()

    await expect(chat(page).locator('.wb-msg')).toHaveCount(30)
    expect(await thread(page).evaluate((element) => element.scrollHeight > element.clientHeight)).toBe(true)
    expect(await atBottom(page)).toBe(true)
    await expect(chat(page).getByText('Message number 30', { exact: true })).toBeInViewport()

    await thread(page).focus()
    await page.keyboard.press('Home')
    await expect.poll(() => thread(page).evaluate((element) => element.scrollTop)).toBe(0)
    await expect(olderButton(page)).toBeInViewport()
    await page.keyboard.press('End')
    await expect.poll(() => atBottom(page)).toBe(true)
  })

  test('earlier messages: the page before the first shown, as the person’s own, put above it, the place kept', async ({
    page,
    backend,
  }) => {
    const latest = Array.from({ length: 30 }, (_, index) => workbenchMessage(index + 31))
    const earlier = Array.from({ length: 30 }, (_, index) => workbenchMessage(index + 1))
    let further: Reply = UNREACHABLE
    backend.on('GET', chatPath(101), (request) =>
      pagingBack(request) ? further : opened(WORKBENCH_ROWS[0], latest, true),
    )
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(30)

    // Up to where the button is, and the message under it.
    await thread(page).evaluate((element) => {
      element.scrollTop = 0
    })
    const place = async () => (await chat(page).getByText('Message number 31', { exact: true }).boundingBox())!.y
    const before = await place()

    // Not read: the button stays, with the reason beside it, and the messages as they were.
    await olderButton(page).click()
    await expect(chat(page).getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(olderButton(page)).toBeEnabled()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(30)
    await expect(chat(page).getByRole('heading', { name: IN_EN.chat_bad })).toHaveCount(0)
    expect(Math.abs((await place()) - before)).toBeLessThan(2)

    // Read: above, in order, where the reading was still on the screen. Of that page only the messages count.
    further = {
      status: 200,
      body: workbenchDetail({ ...WORKBENCH_ROWS[0], state: 'ai', assignee: null }, earlier, false, true),
    }
    await olderButton(page).click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(60)
    await expect(chat(page).locator('.wb-bubble')).toHaveText(
      Array.from({ length: 60 }, (_, index) => `Message number ${index + 1}`),
    )
    expect(Math.abs((await place()) - before)).toBeLessThan(2)
    await expect(olderButton(page)).toHaveCount(0)
    await expect(chat(page).getByText(IN_EN.bad_sub)).toHaveCount(0)
    await expect(handledBy(page)).toHaveText(IN_EN.s_you)
    expect(await threadLines(page)).toEqual(['# Today', ...Array.from({ length: 60 }, () => '2:09 pm')])

    expect(chatReads(backend, 101)).toEqual([{}, { before: '31' }, { before: '31' }])
  })

  test('while a chat is read its skeleton shows, and opening another drops the first one’s answer', async ({
    page,
    backend,
  }) => {
    const first = held()
    backend.on('GET', chatPath(101), () => first.reply)
    backend.on('GET', chatPath(103), () =>
      opened(WORKBENCH_ROWS[2], [workbenchMessage(1, { body: 'The one opened last' })]),
    )
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()

    const skeleton = chat(page).locator('[aria-busy="true"]')
    await expect(skeleton).toBeVisible()
    await expect(skeleton.locator('.wb-bone')).toHaveCount(3)
    await expect(chat(page).locator('.wb-chat-head .wb-bone')).toBeVisible()
    await expect(heading(page)).toHaveCount(0)
    await expect(rowOf(page, '+60100000101')).toHaveAttribute('aria-current', 'true')
    expect(await missingPaths(page, 'inbox-loading')).toEqual([])

    await rowOf(page, '+60100000103').click()
    await expect(handledBy(page)).toHaveText(IN_EN.s_ai)
    await chatAnswered(page, 101, () =>
      first.release(opened(WORKBENCH_ROWS[0], [workbenchMessage(1, { body: 'Too late to be shown' })])),
    )
    await expect(heading(page)).toHaveText('+60100000103')
    await expect(handledBy(page)).toHaveText(IN_EN.s_ai)
    await expect(chat(page).locator('.wb-bubble')).toHaveText(['The one opened last'])
    await expect(page.getByText('Too late to be shown')).toHaveCount(0)
    await expect(rowOf(page, '+60100000103')).toHaveAttribute('aria-current', 'true')
    await expect(page.locator('[aria-current]')).toHaveCount(1)
  })

  test('a 404, opening or paging back, says the chat is no longer to be seen, and its row leaves the list', async ({
    page,
    backend,
  }) => {
    backend.on('GET', chatPath(104), () => NOT_FOUND)
    backend.on('GET', chatPath(101), (request) =>
      pagingBack(request) ? NOT_FOUND : opened(WORKBENCH_ROWS[0], [workbenchMessage(2)], true),
    )
    await page.goto('/workbench')
    await listed(page)

    await rowOf(page, '+60100000104').click()
    await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    await expect(chat(page).getByText(IN_EN.gone_sub, { exact: true })).toBeVisible()
    await expect(chat(page).getByRole('button')).toHaveCount(0)
    await expect(rows(page)).toHaveCount(NUMBERS.length - 1)
    await expect(page.getByText('+60100000104', { exact: true })).toHaveCount(0)
    await expect(page.locator('[aria-current]')).toHaveCount(0)
    expect(await missingPaths(page, 'chat-gone')).toEqual([])

    await rowOf(page, '+60100000101').click()
    await olderButton(page).click()
    await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(0)
    await expect(rows(page)).toHaveCount(NUMBERS.length - 2)
    await expect(page.getByText('+60100000101', { exact: true })).toHaveCount(0)

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await expect(chat(page).getByRole('heading', { name: IN_ZH.gone_h, exact: true })).toBeVisible()
    await expect(chat(page).getByText(IN_ZH.gone_sub, { exact: true })).toBeVisible()
    expect(chatReads(backend, 104)).toEqual([{}])
    expect(chatReads(backend, 101)).toEqual([{}, { before: '2' }])
  })

  const UNOPENED: { name: string; reply: Reply }[] = [
    { name: 'a 503', reply: UNREACHABLE },
    { name: 'no network', reply: { offline: true } },
    { name: 'a 200 that is not JSON', reply: { status: 200, text: '<!doctype html><title>Not the API</title>' } },
    {
      name: 'a 200 missing the messages',
      reply: { status: 200, body: { ...workbenchDetail(WORKBENCH_ROWS[0], []), messages: undefined } },
    },
    {
      name: 'a 200 with a message of the wrong type',
      reply: opened(WORKBENCH_ROWS[0], [{ ...workbenchMessage(1), body: 7 } as unknown as WorkbenchMessage]),
    },
    { name: 'a 403 other than for the password', reply: { status: 403, body: { detail: 'csrf_failed' } } },
  ]

  for (const { name, reply } of UNOPENED) {
    test(`a chat answered with ${name} is not opened, and trying again opens it`, async ({ page, backend }) => {
      let answer = reply
      backend.on('GET', chatPath(101), () => answer)
      await page.goto('/workbench')
      await listed(page)
      await rowOf(page, '+60100000101').click()

      await expect(chat(page).getByRole('heading', { name: IN_EN.chat_bad, exact: true })).toBeVisible()
      await expect(chat(page).getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
      await expect(rows(page)).toHaveCount(NUMBERS.length)
      await expect(rowOf(page, '+60100000101')).toHaveAttribute('aria-current', 'true')
      expect(await missingPaths(page, 'chat-failed')).toEqual([])

      answer = opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES)
      await chat(page).getByRole('button', { name: EN.retry, exact: true }).click()
      await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
      await expect(chat(page).getByRole('heading', { name: IN_EN.chat_bad })).toHaveCount(0)
      expect(chatReads(backend, 101)).toEqual([{}, {}])
      expect(paths(backend)).toEqual([`GET ${SESSION}`, `GET ${chatPath(101)}`, `GET ${chatPath(101)}`])
    })
  }

  for (const when of ['opening', 'paging back']) {
    test(`a 401 ${when} goes to the sign-in, told the session has ended`, async ({ page, backend }) => {
      backend.on('GET', chatPath(101), (request) =>
        when === 'opening' || pagingBack(request) ? SIGNED_OUT : opened(WORKBENCH_ROWS[0], [workbenchMessage(2)], true),
      )
      await page.goto('/workbench')
      await listed(page)
      await rowOf(page, '+60100000101').click()
      if (when === 'paging back') await olderButton(page).click()

      await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
      await expect(page.getByRole('alert')).toHaveText(EN.expired)
      await expect(chat(page)).toHaveCount(0)
    })
  }

  test('a 403 password_change_required opening a chat reads the session again and goes where it says', async ({
    page,
    backend,
  }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => {
      const now = reading
      reading = TEMPORARY
      return now
    })
    backend.on('GET', chatPath(101), () => ({ status: 403, body: { detail: 'password_change_required' } }))
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()

    await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
    await expect(chat(page)).toHaveCount(0)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `GET ${chatPath(101)}`, `GET ${SESSION}`])
  })

  test('no number or message is kept in storage or the address, and no read of a chat says background', async ({
    page,
    backend,
  }) => {
    const secret = workbenchMessage(400, { body: 'An earlier line nobody should keep' })
    backend.on('GET', chatPath(101), (request) =>
      pagingBack(request)
        ? { status: 200, body: workbenchDetail(WORKBENCH_ROWS[0], [secret], false, true) }
        : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES, true),
    )
    backend.on('GET', chatPath(106), () =>
      opened(WORKBENCH_ROWS[4], [workbenchMessage(600, { body: 'Could we get a cot for the baby?' })]),
    )
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await olderButton(page).click()
    await expect(chat(page).getByText(secret.body, { exact: true })).toBeVisible()
    await rowOf(page, 'MY.00000000000106').click()
    await expect(chat(page).getByText('Could we get a cot for the baby?', { exact: true })).toBeVisible()

    await nothingKept(page, [
      '60100000101',
      '00000000000106',
      secret.body,
      'cot for the baby',
      ...WORKBENCH_MESSAGES.map((message) => message.body),
    ])
    const chats = backend.calls.filter((call) => call.path.startsWith(`${CONVERSATIONS}/`))
    expect(chats.map((call) => `${call.method} ${call.path}`)).toEqual([
      `GET ${chatPath(101)}`,
      `GET ${chatPath(101)}`,
      `GET ${chatPath(106)}`,
    ])
    for (const call of chats) expect(Object.keys(call.query).every((key) => key === 'before')).toBe(true)
  })

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('a chat covers the list and its header, and Back finds the list where it was, the focus on the row', async ({
      page,
      backend,
    }) => {
      const many = Array.from({ length: 30 }, (_, index) => workbenchSummary(1101 + index))
      backend.on('GET', CONVERSATIONS, () => only(...many))
      backend.on('GET', chatPath(1115), () => opened(many[14], WORKBENCH_MESSAGES))
      backend.on('GET', chatPath(1120), () => NOT_FOUND)
      await page.goto('/workbench')
      await expect(rows(page)).toHaveCount(30)
      const scroller = page.locator('.wb-rows')
      const scrolled = () => scroller.evaluate((element) => element.scrollTop)

      const row = rowOf(page, '+601000001115')
      await row.scrollIntoViewIfNeeded()
      const there = await scrolled()
      expect(there).toBeGreaterThan(0)
      await row.click()

      await expect(heading(page)).toHaveText('+601000001115')
      await expect(handledBy(page)).toHaveText(IN_EN.s_ai)
      await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
      await expect(backButton(page)).toBeFocused()
      // The chat's header and no other: the list and the product's header are under it, out of sight.
      await expect(page.locator('.wb-list')).toBeHidden()
      await expect(accountButton(page)).toBeHidden()
      expect(await chat(page).boundingBox()).toEqual({ x: 0, y: 0, width: 375, height: 812 })
      await fitsAcross(page)
      expect(await missingPaths(page, 'chat-phone')).toEqual([])

      await backButton(page).click()
      await expect(chat(page)).toHaveCount(0)
      await expect(page.locator('.wb-list')).toBeVisible()
      await expect(accountButton(page)).toBeVisible()
      await expect(row).toBeFocused()
      expect(await scrolled()).toBe(there)
      await expect(page.locator('[aria-current]')).toHaveCount(0)

      // One no longer to be seen leaves the list: back, the scroll is where it was and the focus on the filter.
      const gone = rowOf(page, '+601000001120')
      await gone.scrollIntoViewIfNeeded()
      const before = await scrolled()
      await gone.click()
      await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
      await expect(backButton(page)).toBeFocused()
      await backButton(page).click()
      await expect(rows(page)).toHaveCount(29)
      await expect(filterButton(page, 'all')).toBeFocused()
      expect(await scrolled()).toBe(before)
      expect(chatReads(backend, 1115)).toEqual([{}])
    })

    test('nothing scrolls sideways, long words and names and all, in either language, and nothing is kept', async ({
      page,
      backend,
    }) => {
      const colleague = 'a-colleague-whose-username-goes-on-and-on-and-on'
      const hidden = `MY.${'0'.repeat(48)}`
      const long = workbenchSummary(108, {
        customer_ref: hidden,
        state: 'human',
        assignee: { id: 9, name: colleague },
      })
      const messages = [
        workbenchMessage(1, { body: 'x'.repeat(600) }),
        workbenchMessage(2, {
          role: 'assistant',
          source: 'workbench',
          agent: { id: 9, name: colleague },
          body: `https://example.com/${'a'.repeat(300)}`,
        }),
        workbenchMessage(3, { role: 'assistant', body: '长'.repeat(300) }),
      ]
      backend.on('GET', CONVERSATIONS, () => only(long, ...WORKBENCH_ROWS))
      backend.on('GET', chatPath(108), () => opened(long, messages))
      backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
      await page.goto('/workbench')
      await listed(page)

      const across = async () => {
        await fitsAcross(page)
        for (const box of [thread(page), chat(page).locator('.wb-chat-head')]) {
          expect(await box.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
        }
        for (const message of await chat(page).locator('.wb-msg').all()) {
          const box = (await message.boundingBox())!
          expect(box.x).toBeGreaterThanOrEqual(0)
          expect(box.x + box.width).toBeLessThanOrEqual(375)
        }
      }

      await rowOf(page, hidden).click()
      await expect(chat(page).locator('.wb-msg')).toHaveCount(messages.length)
      await expect(handledBy(page)).toHaveText(IN_EN.s_who.replace('{name}', colleague))
      await expect(heading(page)).toHaveCSS('text-overflow', 'ellipsis')
      await across()

      await backButton(page).click()
      const menu = await openMenu(page)
      await menu.getByRole('button', { name: '中文', exact: true }).click()
      await menuOf(page, true).getByRole('button', { name: IN_ZH.close, exact: true }).click()
      await listed(page, true)

      await rowOf(page, hidden).click()
      await expect(handledBy(page)).toHaveText(IN_ZH.s_who.replace('{name}', colleague))
      await expect(chat(page).locator('.wb-by').nth(1)).toHaveText(`${colleague} · 下午 2:09`)
      await across()
      await backButton(page, true).click()

      await rowOf(page, '+60100000101').click()
      await expect(handledBy(page)).toHaveText(IN_ZH.s_you)
      await expect(chat(page).locator('.wb-day')).toHaveText([IN_ZH.today])
      await across()
      expect(await missingPaths(page, 'chat-phone-zh')).toEqual([])

      await nothingKept(page, [hidden, '60100000101', 'x'.repeat(40), '长'.repeat(10), WORKBENCH_MESSAGES[0].body])
    })
  })
})
