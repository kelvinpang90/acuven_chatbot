import { readFileSync } from 'node:fs'
import type { Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import type { WorkbenchConversations, WorkbenchSummary } from '../src/workbenchApi'
import {
  WORKBENCH_CHANNELS,
  WORKBENCH_LIST,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  workbenchMoment,
  workbenchSummary,
} from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// The signed-in header of the inbox, the account menu below 1000 pixels and the
// notices as a band under the header (CHAT-TASK-105), held to the boards
// inbox-phone, inbox-phone-menu and inbox-lost, and the words to COPY-INBOX.md.
// The list of conversations under it (CHAT-TASK-106), held to the boards
// inbox-none, inbox-empty, inbox-loading, inbox-failed, inbox-phone,
// inbox-phone-zh and inbox-filter-empty-phone, and to the README's rules.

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
    for (const hidden of [EN.ch_h, EN.ch_short, EN.out, 'English', '中文', EN.to_dark]) {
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
    // A row only shows until a chat can be opened.
    await expect(each.first().getByRole('button')).toHaveCount(0)
    await expect(each.first().getByRole('link')).toHaveCount(0)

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

  test('two columns from 1000 pixels, the right one empty but for the grid and the company; one at 999', async ({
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
    await expect(page.getByText(IN_EN.none_h)).toHaveCount(0)
    // The page is the window's height; the list scrolls inside it.
    const whole = (await page.locator('.wb-page').boundingBox())!
    expect(whole.height).toBe(800)

    await page.setViewportSize({ width: 999, height: 800 })
    await expect(pane).toHaveCount(0)
    await expect(page.getByText('Acuven Technology', { exact: true })).toHaveCount(0)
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
