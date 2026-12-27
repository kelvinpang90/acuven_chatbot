import { readFileSync } from 'node:fs'
import type { Locator, Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../src/i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import type {
  WorkbenchConversations,
  WorkbenchMessage,
  WorkbenchSummary,
  WorkbenchTemplate,
  WorkbenchUnsent,
} from '../src/workbenchApi'
import {
  WORKBENCH_CHANNELS,
  WORKBENCH_LIST,
  WORKBENCH_MESSAGES,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  workbenchChanges,
  workbenchDetail,
  workbenchMessage,
  workbenchMoment,
  workbenchSummary,
  workbenchUnsent,
  type WorkbenchChangesAnswer,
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
// The list and the chat following the changes (CHAT-TASK-108), held to the
// board inbox-lost, the time moved by Playwright's clock. Replying to the
// customer (CHAT-TASK-109), what came of a reply (CHAT-TASK-110), handing back
// to the AI (CHAT-TASK-111) and sending a template (CHAT-TASK-112), at the end;
// last, the browser's back on a phone (CHAT-TASK-174).

const SESSION = '/api/workbench/session'
const PASSWORD = '/api/workbench/password'
const CONVERSATIONS = '/api/workbench/conversations'
const CHANGES = '/api/workbench/changes'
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

/** The requests made, in order, the list's reads and the changes not counted. */
function paths(backend: FakeBackend): string[] {
  return backend.calls
    .filter((call) => !(call.method === 'GET' && [CONVERSATIONS, CHANGES].includes(call.path)))
    .map((call) => `${call.method} ${call.path}`)
}

/** The list's reads, by their parameters. */
function reads(backend: FakeBackend): Record<string, string>[] {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === CONVERSATIONS).map((call) => call.query)
}

// The shell reads the list as it opens, over two numbers, and then the changes,
// by default none: an answer for each, in every test.
test.beforeEach(({ backend }) => {
  backend.on('GET', CONVERSATIONS, WORKBENCH_LIST)
  backend.on('GET', CHANGES, workbenchChanges())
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
    // Since CHAT-TASK-119 the alerts' bell too, and nothing else.
    await expect(header.getByRole('button')).toHaveCount(2)
    await expect(header.getByRole('button').nth(0)).toHaveAccessibleName(WORKBENCH_ASSIGN_TEXT.en.alerts)
    await expect(header.getByRole('button').nth(1)).toHaveAccessibleName(`${IN_EN.account}: ${LONG}`)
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
    await expect(header.getByRole('button')).toHaveCount(2)
    await expect(header.getByRole('button').nth(0)).toHaveAccessibleName(WORKBENCH_ASSIGN_TEXT.zh.alerts)
    await expect(header.getByRole('button').nth(1)).toHaveAccessibleName(`${IN_ZH.account}：${LONG}`)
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

    // The changes not counted: CHAT-TASK-108's tests below hold them to their own rules.
    const allowed = [`GET ${SESSION}`, `POST ${SESSION}`, `POST ${PASSWORD}`, `DELETE ${SESSION}`, `GET ${CONVERSATIONS}`]
    for (const call of backend.calls.filter((each) => each.path !== CHANGES)) {
      expect(allowed).toContain(`${call.method} ${call.path}`)
    }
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

  test('a chat no longer to be seen whose row comes back opens again when its row is clicked', async ({
    page,
    backend,
  }) => {
    let answer: Reply = NOT_FOUND
    backend.on('GET', chatPath(104), () => answer)
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000104').click()
    await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    await expect(rows(page)).toHaveCount(NUMBERS.length - 1)

    // Asked for after it was found gone, the list has it again: the viewer's once more.
    answer = opened(WORKBENCH_ROWS[3], WORKBENCH_MESSAGES)
    await filterButton(page, 'waiting').click()
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS)
    await rowOf(page, '+60100000104').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
    await expect(heading(page)).toHaveText('+60100000104')
    // Open, a click on its row reads nothing.
    await rowOf(page, '+60100000104').click()
    await settle()
    expect(chatReads(backend, 104)).toEqual([{}, {}])
  })

  test('a list asked for before a chat was found gone does not bring its row back', async ({ page, backend }) => {
    const chatAnswer = held()
    const listAnswer = held()
    backend.on('GET', chatPath(104), () => chatAnswer.reply)
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.get('view') === 'requested' ? listAnswer.reply : list({}),
    )
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000104').click()
    await filterButton(page, 'waiting').click()
    await expect(skeleton(page)).toBeVisible()
    chatAnswer.release(NOT_FOUND)
    await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    listAnswer.release(list({}))
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS.filter((number) => number !== '+60100000104'))
  })

  test('from the keyboard, earlier messages and Show more keep the focus, and pass it on when they go', async ({
    page,
    backend,
  }) => {
    const waits = [held(), held()]
    let asked = 0
    backend.on('GET', chatPath(101), (request) =>
      pagingBack(request)
        ? waits[asked++].reply
        : opened(WORKBENCH_ROWS[0], Array.from({ length: 30 }, (_, index) => workbenchMessage(index + 61)), true),
    )
    const more = held()
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.get('cursor') === 'page-2'
        ? more.reply
        : list({ conversations: WORKBENCH_ROWS.slice(0, 3), next_page: 'page-2' }),
    )
    await page.goto('/workbench')
    await expect(rows(page)).toHaveCount(3)
    await rowOf(page, '+60100000101').click()

    await olderButton(page).focus()
    await page.keyboard.press('Enter')
    await expect(olderButton(page)).toBeDisabled()
    await expect(olderButton(page)).toBeFocused()
    // Pressed again while it waits: nothing more is asked.
    await page.keyboard.press('Enter')
    waits[0].release(opened(WORKBENCH_ROWS[0], Array.from({ length: 30 }, (_, index) => workbenchMessage(index + 31)), true))
    await expect(chat(page).locator('.wb-msg')).toHaveCount(60)
    await expect(olderButton(page)).toBeEnabled()
    await expect(olderButton(page)).toBeFocused()
    await page.keyboard.press('Enter')
    waits[1].release(opened(WORKBENCH_ROWS[0], Array.from({ length: 30 }, (_, index) => workbenchMessage(index + 1)), false))
    await expect(chat(page).locator('.wb-msg')).toHaveCount(90)
    await expect(thread(page)).toBeFocused()
    expect(asked).toBe(2)

    const button = page.getByRole('button', { name: IN_EN.more, exact: true })
    await button.focus()
    await page.keyboard.press('Enter')
    await expect(button).toBeDisabled()
    await expect(button).toBeFocused()
    more.release(list({ conversations: WORKBENCH_ROWS.slice(2, 5), next_page: null }))
    await expect(rows(page)).toHaveCount(5)
    await expect(rowOf(page, '+60100000104')).toBeFocused()
  })

  test.describe('in a window of 320 by 256', () => {
    test.use({ viewport: { width: 320, height: 256 } })

    test('with a notice up the page scrolls to the list, and a row can be clicked', async ({ page, backend }) => {
      backend.on('DELETE', SESSION, () => UNREACHABLE)
      backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
      await page.goto('/workbench')
      await listed(page)
      await accountButton(page).click()
      await menuOf(page).getByRole('button', { name: EN.out, exact: true }).click()
      await expect(page.getByRole('alert')).toHaveText(EN.not_out)
      expect((await page.locator('.wb-rows').boundingBox())!.height).toBeGreaterThan(80)
      await rowOf(page, '+60100000101').click()
      await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
      await fitsAcross(page)
    })
  })

  // The page scrolled down a way, a row clicked from within the page: Playwright's
  // click would first scroll the row into sight, and the page with it.
  async function openScrolled(page: Page, number: string): Promise<number> {
    const there = await page.evaluate(() => {
      const most = document.documentElement.scrollHeight - window.innerHeight
      window.scrollTo(0, Math.ceil(most / 2))
      return window.scrollY
    })
    expect(there).toBeGreaterThan(0)
    await rowOf(page, number).evaluate((element) => (element as HTMLElement).click())
    return there
  }

  function pageScroll(page: Page): Promise<number> {
    return page.evaluate(() => window.scrollY)
  }

  for (const size of [
    { width: 667, height: 300 },
    { width: 320, height: 256 },
  ]) {
    test.describe(`in a window of ${size.width} by ${size.height}`, () => {
      test.use({ viewport: size })

      for (const how of ['the mouse', 'the keyboard']) {
        test(`back from a chat with ${how}, the page is scrolled where it was and the focus on the row`, async ({
          page,
          backend,
        }) => {
          backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
          await page.goto('/workbench')
          await listed(page)
          const there = await openScrolled(page, '+60100000101')

          await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
          await expect(backButton(page)).toBeFocused()
          // Open, the page is the window's height and does not scroll.
          expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBe(size.height)
          expect(await pageScroll(page)).toBe(0)

          if (how === 'the mouse') await backButton(page).click()
          else await page.keyboard.press('Enter')
          await expect(chat(page)).toHaveCount(0)
          await expect(rowOf(page, '+60100000101')).toBeFocused()
          expect(await pageScroll(page)).toBe(there)
        })
      }

      // The browser restores no scroll position of its own over it (CHAT-TASK-174).
      test('back from a chat with the browser’s back, the page is scrolled where it was and the focus on the row', async ({
        page,
        backend,
      }) => {
        backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
        await page.goto('/workbench')
        await listed(page)
        const there = await openScrolled(page, '+60100000101')
        await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
        expect(await pageScroll(page)).toBe(0)

        await page.goBack()
        await expect(chat(page)).toHaveCount(0)
        await expect(rowOf(page, '+60100000101')).toBeFocused()
        await settle()
        expect(await pageScroll(page)).toBe(there)
        await expect(page).toHaveURL(/\/workbench$/)
      })

      test('back from a chat once the window is 667 high, the page is at the top and the focus on the row', async ({
        page,
        backend,
      }) => {
        const errors: Error[] = []
        page.on('pageerror', (error) => errors.push(error))
        backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
        await page.goto('/workbench')
        await listed(page)
        await openScrolled(page, '+60100000101')
        await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)

        await page.setViewportSize({ width: size.width, height: 667 })
        await backButton(page).click()
        await expect(chat(page)).toHaveCount(0)
        await expect(rowOf(page, '+60100000101')).toBeFocused()
        expect(await pageScroll(page)).toBe(0)
        expect(errors).toEqual([])
      })
    })
  }

  for (const size of [
    { width: 667, height: 320 },
    { width: 320, height: 256 },
    { width: 1280, height: 300 },
  ]) {
    test.describe(`in a window of ${size.width} by ${size.height}`, () => {
      test.use({ viewport: size })

      test('a chat opened shows its header and its latest message whole', async ({ page, backend }) => {
        const many = Array.from({ length: 30 }, (_, index) => workbenchMessage(index + 1))
        backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], many))
        await page.goto('/workbench')
        await listed(page)
        await rowOf(page, '+60100000101').click()
        await expect(chat(page).locator('.wb-msg')).toHaveCount(30)
        await expect(chat(page).locator('.wb-msg').last()).toBeInViewport({ ratio: 1 })
        await expect(heading(page)).toBeInViewport({ ratio: 1 })
        expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBe(size.height)
      })
    })
  }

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

// -- following the changes (CHAT-TASK-108) --------------------------------------

const ROUND = 3_000
const WHOLE = 5 * 60_000
const ANSWER_WAIT = 15_000

/** A moment the changes were read at, `minute` minutes past 3 pm, to the millisecond and with its offset. */
function readAt(minute: number): string {
  return `2026-12-20T15:${String(minute).padStart(2, '0')}:00.250+08:00`
}

/** A conversation's last message and last change, both at `time` today. */
function at(time: string): Pick<WorkbenchSummary, 'last_message_at' | 'updated_at'> {
  return { last_message_at: workbenchMoment(time), updated_at: workbenchMoment(time) }
}

function moved(row: WorkbenchSummary, time: string): WorkbenchSummary {
  return { ...row, ...at(time) }
}

function changed(fields: Partial<WorkbenchChangesAnswer> = {}): Reply {
  return { status: 200, body: workbenchChanges(fields) }
}

/** The changes asked, by their parameters. */
function asks(backend: FakeBackend): Record<string, string>[] {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === CHANGES).map((call) => call.query)
}

/** A query of the changes without its `held`, which CHAT-TASK-129 may add: ids joined by commas, when given. */
function sinceOnly(query: Record<string, string>): Record<string, string> {
  const { held, ...rest } = query
  if (held !== undefined) expect(held).toMatch(/^[1-9]\d*(,[1-9]\d*)*$/)
  return rest
}

/** A query as it was written, without its `held`: the ids encoded, joined by %2C. */
function writtenSince(search: string): string {
  const [since, ...rest] = search.split('&')
  for (const each of rest) expect(each).toMatch(/^held=[1-9]\d*(%2C[1-9]\d*)*$/)
  expect(rest.length).toBeLessThanOrEqual(1)
  return since
}

/** The changes answered with what `now` is when each is asked; `sent`, the query of each as it was written. */
function answering(backend: FakeBackend, first: Reply | Promise<Reply> = changed()) {
  const answer = { now: first, sent: [] as string[] }
  backend.on('GET', CHANGES, (request) => {
    answer.sent.push(new URL(request.url()).search)
    return answer.now
  })
  return answer
}

function inBackground(request: { url(): string }): boolean {
  return new URL(request.url()).searchParams.get('background') === '1'
}

/** Real time enough for a request the page might have made to reach the test. */
function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 300))
}

/** The page's clock moved on half a second at a time until the changes have been asked `count` times. */
async function untilAsked(page: Page, backend: FakeBackend, count: number) {
  await expect
    .poll(
      async () => {
        if (asks(backend).length < count) await page.clock.runFor(500)
        return asks(backend).length
      },
      { timeout: 20_000, intervals: [50] },
    )
    .toBe(count)
}

async function nextAsk(page: Page, backend: FakeBackend) {
  await untilAsked(page, backend, asks(backend).length + 1)
}

/** The connection-lost band: said politely, yellow, one band across the page right under the header. */
async function isBand(page: Page, text: string) {
  const band = page.getByRole('status')
  await expect(band).toHaveText(text)
  await expect(band).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
  const header = (await page.locator('header').first().boundingBox())!
  const box = (await band.boundingBox())!
  expect(box.x).toBe(header.x)
  expect(box.width).toBe(header.width)
  expect(Math.abs(box.y - (header.y + header.height))).toBeLessThan(1)
}

/** `count` messages of the customer's, from id `from` on. */
function messagesFrom(from: number, count = 30): WorkbenchMessage[] {
  return Array.from({ length: count }, (_, index) => workbenchMessage(from + index))
}

function numbered(from: number, count: number): string[] {
  return Array.from({ length: count }, (_, index) => `Message number ${from + index}`)
}

test.describe('following the changes', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  // The clock stands at 3 pm, and moves only when a test moves it.
  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
  })

  // -- asking ---------------------------------------------------------------------

  test('asked once the list is read, since as last given, 3 seconds after each answer, one at a time', async ({
    page,
    backend,
  }) => {
    const first = held()
    backend.on('GET', CONVERSATIONS, () => first.reply)
    const waiting = held()
    const answer = answering(backend, waiting.reply)
    await page.goto('/workbench')
    await expect(skeleton(page)).toBeVisible()
    await page.clock.runFor(10_000)
    await settle()
    expect(asks(backend)).toEqual([])

    first.release(list({}))
    await listed(page)
    await page.clock.runFor(ROUND - 1)
    await settle()
    expect(asks(backend)).toEqual([])
    await page.clock.runFor(1)
    await expect.poll(() => asks(backend).map(sinceOnly)).toEqual([{ since: WORKBENCH_LIST.read_at }])

    // No other while it has no answer, short of the 15 seconds it is given.
    await page.clock.runFor(ANSWER_WAIT - 1_000)
    await settle()
    expect(asks(backend)).toHaveLength(1)

    // Its answer moves +60100000103 to the top; 3 seconds after it the next, since its read_at to the letter.
    answer.now = changed({ read_at: readAt(2) })
    waiting.release(changed({ read_at: readAt(1), conversations: [moved(WORKBENCH_ROWS[2], '14:40')] }))
    await expect(rows(page).locator('.wb-num').first()).toHaveText('+60100000103')
    await page.clock.runFor(ROUND - 1)
    await settle()
    expect(asks(backend)).toHaveLength(1)
    await page.clock.runFor(1)
    await expect.poll(() => asks(backend).length).toBe(2)
    expect(sinceOnly(asks(backend)[1])).toEqual({ since: readAt(1) })
    // The + encoded, so that it is not taken for a space.
    expect(writtenSince(answer.sent[0])).toBe(`?since=${encodeURIComponent(WORKBENCH_LIST.read_at)}`)
    expect(writtenSince(answer.sent[1])).toBe('?since=2026-12-20T15%3A01%3A00.250%2B08%3A00')

    // A failure leaves since where it was; the next answer moves it on.
    answer.now = UNREACHABLE
    await untilAsked(page, backend, 3)
    answer.now = changed({ read_at: readAt(3) })
    await untilAsked(page, backend, 4)
    answer.now = changed()
    await untilAsked(page, backend, 5)
    expect(asks(backend).map((query) => query.since)).toEqual([
      WORKBENCH_LIST.read_at,
      readAt(1),
      readAt(2),
      readAt(2),
      readAt(3),
    ])
    for (const query of asks(backend)) expect(Object.keys(sinceOnly(query))).toEqual(['since'])
    await expect(page.getByRole('status')).toHaveCount(0)
  })

  // -- the list -------------------------------------------------------------------

  test('what changed goes into the rows: in its place, moved, replaced, or out of the filter and the number', async ({
    page,
    backend,
  }) => {
    const alex = { id: 8, name: 'alex' }
    const mine = (id: number, time: string, fields: Partial<WorkbenchSummary> = {}) =>
      workbenchSummary(id, { state: 'human', assignee: { id: 7, name: USERNAME }, ...at(time), ...fields })
    backend.on('GET', CONVERSATIONS, (request) => {
      const params = new URL(request.url()).searchParams
      if (params.get('view') === 'mine') return params.get('channel') === '1' ? only(mine(112, '14:50')) : only(WORKBENCH_ROWS[0])
      if (params.get('view') === 'requested') return only(WORKBENCH_ROWS[1])
      return list({})
    })
    const answer = answering(backend)
    await page.goto('/workbench')
    await listed(page)

    // New ones in their places (at one moment the larger id first), one moved, one repeated as it was, one
    // changed earlier than the row shown left as it is, and one changed at the same moment taken as given.
    answer.now = changed({
      conversations: [
        workbenchSummary(110, { state: 'human', assignee: alex, ...at('14:30') }),
        workbenchSummary(111, at('14:21')),
        moved(WORKBENCH_ROWS[2], '14:15'),
        WORKBENCH_ROWS[3],
        { ...WORKBENCH_ROWS[4], state: 'ai', updated_at: workbenchMoment('13:00') },
        { ...WORKBENCH_ROWS[1], state: 'human', assignee: alex },
      ],
    })
    await untilAsked(page, backend, 1)
    const merged = [
      '+60100000110',
      '+60100000111',
      '+60100000101',
      '+60100000103',
      '+60100000102',
      '+60100000104',
      'MY.00000000000106',
      '+60100000107',
      '+60100000105',
    ]
    const who = IN_EN.t_who.replace('{name}', 'alex')
    await expect(rows(page).locator('.wb-num')).toHaveText(merged)
    await expect(rows(page).locator('.wb-badge')).toHaveText([
      who,
      IN_EN.t_ai,
      IN_EN.t_you,
      IN_EN.t_ai,
      who,
      who,
      IN_EN.t_phone,
      IN_EN.t_team,
      IN_EN.t_ai,
    ])
    await expect(rows(page).locator('.wb-when').nth(3)).toHaveText('2:15 pm')

    // The same again, as the backend gives the last five minutes again: nothing shown changes, nor is drawn anew.
    await rows(page).first().evaluate((element) => element.setAttribute('data-seen', 'yes'))
    await untilAsked(page, backend, 3)
    await expect(rows(page).locator('.wb-num')).toHaveText(merged)
    await expect(rows(page).first()).toHaveAttribute('data-seen', 'yes')

    // Mine: one given to me comes in, one given to someone else goes, whatever the number.
    answer.now = changed()
    await filterButton(page, 'mine').click()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000101'])
    answer.now = changed({
      conversations: [
        mine(112, '14:50'),
        { ...WORKBENCH_ROWS[0], assignee: alex, updated_at: workbenchMoment('14:25') },
        workbenchSummary(113, { state: 'human', assignee: alex, ...at('14:55') }),
        mine(114, '14:00', { channel_id: 2 }),
      ],
    })
    await untilAsked(page, backend, 4)
    answer.now = changed()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000112', '+60100000114'])

    // A number picked: one of another number does not come in.
    await numbersBox(page).selectOption({ label: '+60100000001' })
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000112'])
    answer.now = changed({ conversations: [mine(115, '14:58', { channel_id: 2 }), mine(116, '14:55')] })
    await untilAsked(page, backend, 5)
    answer.now = changed()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000116', '+60100000112'])

    // Waiting, by the state: one no longer waiting goes, one now waiting comes, one with the team does not.
    await filterButton(page, 'waiting').click()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000102'])
    answer.now = changed({
      conversations: [
        { ...WORKBENCH_ROWS[1], state: 'human', updated_at: workbenchMoment('14:30') },
        workbenchSummary(117, { state: 'requested', since: workbenchMoment('14:40'), ...at('14:40') }),
        workbenchSummary(118, { state: 'human', ...at('14:45') }),
      ],
    })
    await untilAsked(page, backend, 6)
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000117'])
    await expect(rows(page).locator('.wb-badge')).toHaveText([IN_EN.waiting])
  })

  test('with pages to come, one that goes past the last row read waits for its page, that row’s place kept', async ({
    page,
    backend,
  }) => {
    const pastIt = { ...WORKBENCH_ROWS[0], last_message_at: workbenchMoment('13:00'), updated_at: workbenchMoment('14:25') }
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.get('cursor') === 'page-2'
        ? list({ conversations: [WORKBENCH_ROWS[3], pastIt, ...WORKBENCH_ROWS.slice(4)], next_page: null })
        : list({ conversations: WORKBENCH_ROWS.slice(0, 3), next_page: 'page-2' }),
    )
    const answer = answering(backend)
    await page.goto('/workbench')
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS.slice(0, 3))

    // The last row read is +60100000103, at 2:09 pm: before it, in; after it, not in, and out if it was.
    answer.now = changed({
      conversations: [
        workbenchSummary(120, at('14:30')),
        workbenchSummary(121, at('14:09')),
        { ...WORKBENCH_ROWS[3], updated_at: workbenchMoment('14:20'), last_message_at: workbenchMoment('13:50') },
        pastIt,
        moved(WORKBENCH_ROWS[2], '14:45'),
      ],
    })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    const before = ['+60100000103', '+60100000120', '+60100000102', '+60100000121']
    await expect(rows(page).locator('.wb-num')).toHaveText(before)

    // +60100000103 has moved, but the place it was read at stays the end: at 2:09 pm a larger id than
    // 103 is in, a smaller one not, whatever row is now the last.
    answer.now = changed({ conversations: [workbenchSummary(119, at('14:09')), workbenchSummary(99, at('14:09'))] })
    await untilAsked(page, backend, 2)
    answer.now = changed()
    await expect(rows(page).locator('.wb-num')).toHaveText([...before, '+60100000119'])

    // Its page shows what waited; with nothing more to come, one goes in wherever it falls.
    await page.getByRole('button', { name: IN_EN.more, exact: true }).click()
    const all = [...before, '+60100000119', '+60100000104', '+60100000101', 'MY.00000000000106', '+60100000107', '+60100000105']
    await expect(rows(page).locator('.wb-num')).toHaveText(all)
    answer.now = changed({
      conversations: [
        workbenchSummary(124, at('12:00')),
        workbenchSummary(125, { last_message_at: workbenchMoment('09:00', '2026-12-15'), updated_at: workbenchMoment('14:50') }),
      ],
    })
    await untilAsked(page, backend, 3)
    await expect(rows(page).locator('.wb-num')).toHaveText([...all.slice(0, 7), '+60100000124', ...all.slice(7), '+60100000125'])
  })

  test('too_many reads the list whole, as far as it was read, the scroll kept; since waits for it to work', async ({
    page,
    backend,
  }) => {
    const early = Array.from({ length: 20 }, (_, index) => workbenchSummary(1201 + index, at(`14:${40 - index}`)))
    const late = Array.from({ length: 20 }, (_, index) => workbenchSummary(1221 + index, at(`13:${40 - index}`)))
    const taken = { ...early[0], state: 'human', assignee: { id: 8, name: 'alex' } }
    let first: () => Reply | Promise<Reply> = () => list({ conversations: early, next_page: 'page-2' })
    let second: () => Reply | Promise<Reply> = () => list({ conversations: late, next_page: 'page-3' })
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.get('cursor') === 'page-2' ? second() : first(),
    )
    const answer = answering(backend)
    await page.goto('/workbench')
    await expect(rows(page)).toHaveCount(20)
    const more = page.getByRole('button', { name: IN_EN.more, exact: true })
    await more.click()
    await expect(rows(page)).toHaveCount(40)
    const scroller = page.locator('.wb-rows')
    await scroller.evaluate((element) => {
      element.scrollTop = 600
    })
    const scrolled = () => scroller.evaluate((element) => element.scrollTop)
    const there = await scrolled()
    expect(there).toBeGreaterThan(0)

    // Read whole: the first page, then the second, held. Show more is disabled, and the changes are not asked.
    const rest = held()
    first = () => list({ conversations: [taken, ...early.slice(1)], next_page: 'page-2' })
    second = () => rest.reply
    answer.now = changed({ read_at: readAt(1), too_many: true })
    await untilAsked(page, backend, 1)
    answer.now = changed({ read_at: readAt(2) })
    await expect
      .poll(() => reads(backend))
      .toEqual([{ view: 'all' }, { view: 'all', cursor: 'page-2' }, { view: 'all' }, { view: 'all', cursor: 'page-2' }])
    await expect(more).toBeDisabled()
    await page.clock.runFor(ANSWER_WAIT - 5_000)
    await settle()
    expect(asks(backend)).toHaveLength(1)

    rest.release(list({ conversations: late, next_page: 'page-3' }))
    await expect(rows(page).first().locator('.wb-badge')).toHaveText(IN_EN.t_who.replace('{name}', 'alex'))
    await expect(more).toBeEnabled()
    await expect(rows(page)).toHaveCount(40)
    expect(await scrolled()).toBe(there)
    await untilAsked(page, backend, 2)
    expect(sinceOnly(asks(backend)[1])).toEqual({ since: readAt(1) })

    // Not read whole: the rows stay, and since stays where it was.
    first = () => UNREACHABLE
    answer.now = changed({ read_at: readAt(3), too_many: true })
    await untilAsked(page, backend, 3)
    answer.now = changed({ read_at: readAt(4) })
    await expect.poll(() => reads(backend).length).toBe(5)
    await expect(more).toBeEnabled()
    await expect(rows(page)).toHaveCount(40)
    expect(await scrolled()).toBe(there)

    // The next round asks first, then reads whole again, its answer not too many; all of it in place of the rows.
    first = () => list({ conversations: early, next_page: 'page-2' })
    second = () => list({ conversations: late.slice(0, 10), next_page: null })
    await untilAsked(page, backend, 4)
    await expect.poll(() => reads(backend).length).toBe(7)
    await expect(rows(page)).toHaveCount(30)
    await expect(more).toHaveCount(0)
    answer.now = changed()
    await untilAsked(page, backend, 5)
    expect(asks(backend).map((query) => query.since)).toEqual([
      WORKBENCH_LIST.read_at,
      readAt(1),
      readAt(2),
      readAt(2),
      readAt(4),
    ])
  })

  test('five minutes after it was last read whole the list is read whole again; one not read, the next round', async ({
    page,
    backend,
  }) => {
    let first: Reply = list({})
    backend.on('GET', CONVERSATIONS, () => first)
    answering(backend)
    await page.goto('/workbench')
    await listed(page)

    await page.clock.fastForward(WHOLE - ROUND)
    await expect.poll(() => asks(backend).length).toBe(1)
    await settle()
    expect(reads(backend)).toHaveLength(1)

    first = only(WORKBENCH_ROWS[3], WORKBENCH_ROWS[6])
    await untilAsked(page, backend, 2)
    await expect.poll(() => reads(backend).length).toBe(2)
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000104', '+60100000105'])
    // Counted again from there.
    await untilAsked(page, backend, 3)
    await settle()
    expect(reads(backend)).toHaveLength(2)

    first = UNREACHABLE
    await page.clock.fastForward(WHOLE)
    await expect.poll(() => reads(backend).length).toBe(3)
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000104', '+60100000105'])
    first = list({})
    await untilAsked(page, backend, 5)
    await expect.poll(() => reads(backend).length).toBe(4)
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS)
    await untilAsked(page, backend, 6)
    await settle()
    expect(reads(backend)).toHaveLength(4)
    for (const query of reads(backend)) expect(query).toEqual({ view: 'all' })
  })

  test('a next page, changes and a list read whole, asked for before a chat was found gone, do not bring its row back', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    const chats = { 102: held(), 103: held(), 104: held() }
    for (const id of [102, 103, 104] as const) backend.on('GET', chatPath(id), () => chats[id].reply)
    const next = held()
    let whole: Promise<Reply> | null = null
    const first = list({ conversations: WORKBENCH_ROWS.slice(0, 5), next_page: 'page-2' })
    const second = list({ conversations: WORKBENCH_ROWS.slice(3), next_page: null })
    let asked = false
    backend.on('GET', CONVERSATIONS, (request) => {
      if (new URL(request.url()).searchParams.get('cursor') !== 'page-2') return whole ?? first
      if (asked) return second
      asked = true
      return next.reply
    })
    const gone = async (id: 102 | 103 | 104) => {
      chats[id].release(NOT_FOUND)
      await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
      await expect(rowOf(page, `+60100000${id}`)).toHaveCount(0)
    }
    await page.goto('/workbench')
    await expect(rows(page)).toHaveCount(5)

    await rowOf(page, '+60100000104').click()
    await page.getByRole('button', { name: IN_EN.more, exact: true }).click()
    await expect.poll(() => asked).toBe(true)
    await gone(104)
    next.release(second)
    await expect(rows(page)).toHaveCount(NUMBERS.length - 1)
    await expect(rowOf(page, '+60100000104')).toHaveCount(0)

    await rowOf(page, '+60100000103').click()
    const changes = held()
    answer.now = changes.reply
    await untilAsked(page, backend, 1)
    await gone(103)
    // With it, one that does move, to see the answer land.
    changes.release(changed({ conversations: [moved(WORKBENCH_ROWS[2], '14:50'), moved(WORKBENCH_ROWS[4], '14:51')] }))
    await expect(rows(page).locator('.wb-num').first()).toHaveText(NUMBERS[4])
    await expect(rowOf(page, '+60100000103')).toHaveCount(0)

    await rowOf(page, '+60100000102').click()
    const again = held()
    whole = again.reply
    const before = reads(backend).length
    answer.now = changed({ too_many: true })
    await untilAsked(page, backend, 2)
    answer.now = changed()
    await expect.poll(() => reads(backend).length).toBe(before + 1)
    await gone(102)
    again.release(first)
    // The two found gone before it was asked for are there again, being in it.
    await expect(rowOf(page, '+60100000104')).toHaveCount(1)
    await expect(rowOf(page, '+60100000103')).toHaveCount(1)
    await expect(rowOf(page, '+60100000102')).toHaveCount(0)
  })

  // -- the connection -------------------------------------------------------------

  test('two failed rounds in a row put up the connection-lost band, and a round that works takes it down', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend, UNREACHABLE)
    await page.goto('/workbench')
    await listed(page)
    const band = page.getByRole('status')

    await untilAsked(page, backend, 1)
    // One failure alone is not lost: seen before the second round is asked.
    await settle()
    await expect(band).toHaveCount(0)
    answer.now = { offline: true }
    await untilAsked(page, backend, 2)
    answer.now = changed({ read_at: readAt(1) })
    await isBand(page, IN_EN.lost)
    expect(await missingPaths(page, 'inbox-lost')).toEqual([])
    await page.getByRole('button', { name: '中文', exact: true }).click()
    await expect(band).toHaveText(IN_ZH.lost)
    await untilAsked(page, backend, 3)
    await expect(band).toHaveCount(0)
    await page.getByRole('button', { name: 'English', exact: true }).click()

    // Answers that cannot be read: a field missing, a colleague of the wrong type.
    answer.now = { status: 200, body: { ...workbenchChanges(), too_many: undefined } }
    await untilAsked(page, backend, 4)
    answer.now = {
      status: 200,
      body: { ...workbenchChanges(), colleagues: [{ id: 7, username: USERNAME, presence: 'online', in_hand: '1' }] },
    }
    await untilAsked(page, backend, 5)
    await expect(band).toHaveText(IN_EN.lost)
    answer.now = changed()
    await untilAsked(page, backend, 6)
    await expect(band).toHaveCount(0)

    // No answer in 15 seconds, then a 403 other than for the password.
    answer.now = new Promise<Reply>(() => {})
    await untilAsked(page, backend, 7)
    answer.now = { status: 403, body: { detail: 'csrf_failed' } }
    await page.clock.runFor(ANSWER_WAIT)
    await untilAsked(page, backend, 8)
    await expect(band).toHaveText(IN_EN.lost)
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS)
    expect(asks(backend).slice(0, 6).map((query) => query.since)).toEqual([
      WORKBENCH_LIST.read_at,
      WORKBENCH_LIST.read_at,
      WORKBENCH_LIST.read_at,
      readAt(1),
      readAt(1),
      readAt(1),
    ])
    expect(paths(backend)).toEqual([`GET ${SESSION}`])
  })

  test('a reading whole that keeps failing puts the band up too, the changes answered all along', async ({
    page,
    backend,
  }) => {
    let reading = 0
    backend.on('GET', CONVERSATIONS, () => {
      reading += 1
      return reading === 1 ? list({}) : UNREACHABLE
    })
    answering(backend, changed({ read_at: readAt(1), too_many: true }))
    await page.goto('/workbench')
    await listed(page)

    await untilAsked(page, backend, 2)
    await expect(page.getByRole('status')).toHaveText(IN_EN.lost)
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS)
    expect(asks(backend).map((query) => query.since)).toEqual([WORKBENCH_LIST.read_at, WORKBENCH_LIST.read_at])
  })

  for (const { name, reply, whole } of [
    { name: 'a 401 to the changes', reply: SIGNED_OUT, whole: false },
    { name: 'a 401 to a reading whole', reply: SIGNED_OUT, whole: true },
  ]) {
    test(`${name} goes to the sign-in, told the session has ended, and nothing is asked after`, async ({
      page,
      backend,
    }) => {
      let reading = 0
      backend.on('GET', CONVERSATIONS, () => {
        reading += 1
        return reading === 1 ? list({}) : reply
      })
      answering(backend, whole ? changed({ too_many: true }) : reply)
      await page.goto('/workbench')
      await listed(page)

      await untilAsked(page, backend, 1)
      await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
      await expect(page.getByRole('alert')).toHaveText(EN.expired)
      await page.clock.runFor(60_000)
      await settle()
      expect(asks(backend)).toHaveLength(1)
      expect(reads(backend)).toHaveLength(whole ? 2 : 1)
      expect(paths(backend)).toEqual([`GET ${SESSION}`])
    })
  }

  test('a 403 password_change_required to the changes reads the session again, and nothing is asked after', async ({
    page,
    backend,
  }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => {
      const now = reading
      reading = TEMPORARY
      return now
    })
    answering(backend, { status: 403, body: { detail: 'password_change_required' } })
    await page.goto('/workbench')
    await listed(page)

    await untilAsked(page, backend, 1)
    await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
    await page.clock.runFor(60_000)
    await settle()
    expect(asks(backend)).toHaveLength(1)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `GET ${SESSION}`])
  })

  for (const { leave, button, heading: there } of [
    { leave: 'changing the password', button: EN.ch_h, heading: EN.ch_h },
    { leave: 'signing out', button: EN.out, heading: EN.in_h },
  ]) {
    test(`${leave} stops the rounds, the one on its way included`, async ({ page, backend }) => {
      backend.on('DELETE', SESSION, () => DONE)
      const answer = answering(backend)
      await page.goto('/workbench')
      await listed(page)
      await untilAsked(page, backend, 1)
      answer.now = new Promise<Reply>(() => {})
      await untilAsked(page, backend, 2)

      await page.getByRole('button', { name: button, exact: true }).click()
      await expect(page.getByRole('heading', { name: there })).toBeVisible()
      await page.clock.runFor(60_000)
      await settle()
      expect(asks(backend)).toHaveLength(2)
      expect(reads(backend)).toHaveLength(1)
    })
  }

  // -- the chat open --------------------------------------------------------------

  test('the chat open is read again in the background when it changes, and 10 seconds after; not when it does not', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    const now101 = { ...WORKBENCH_ROWS[0], state: 'ai', assignee: null, ...at('14:30') }
    const came = workbenchMessage(506, { body: 'Is breakfast included?', created_at: workbenchMoment('14:30') })
    let latest: Reply | Promise<Reply> = opened(now101, [...WORKBENCH_MESSAGES, came])
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request) ? latest : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)

    // Not in the answer, then given as it was: nothing read.
    await untilAsked(page, backend, 1)
    answer.now = changed({ conversations: [WORKBENCH_ROWS[0]] })
    await untilAsked(page, backend, 3)
    await settle()
    expect(chatReads(backend, 101)).toEqual([{}])

    // Changed: read at once, in the background, and the header follows the summary.
    answer.now = changed({ conversations: [now101] })
    await untilAsked(page, backend, 4)
    answer.now = changed()
    await expect(handledBy(page)).toHaveText(IN_EN.s_ai)
    await expect(chat(page).locator('.wb-bubble').last()).toHaveText(came.body)
    expect(chatReads(backend, 101)).toEqual([{}, { background: '1' }])
    await page.clock.runFor(9_000)
    await settle()
    expect(chatReads(backend, 101)).toHaveLength(2)
    await page.clock.runFor(1_000)
    await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }, { background: '1' }])
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length + 1)

    // In a filter it does not fit, the header still follows; one read at a time, then one more for what changed meanwhile.
    await filterButton(page, 'waiting').click()
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS)
    const slow = held()
    latest = slow.reply
    const again = { ...now101, ...at('14:35') }
    answer.now = changed({ conversations: [again] })
    await nextAsk(page, backend)
    await expect.poll(() => chatReads(backend, 101).length).toBe(4)
    const alex = { ...now101, state: 'human', assignee: { id: 8, name: 'alex' }, ...at('14:40') }
    answer.now = changed({ conversations: [alex] })
    await nextAsk(page, backend)
    answer.now = changed()
    await expect(handledBy(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
    await settle()
    expect(chatReads(backend, 101)).toHaveLength(4)
    latest = opened(alex, [...WORKBENCH_MESSAGES, came])
    // The slow one's summary changed earlier than the one kept: the header stays.
    slow.release(opened(again, [...WORKBENCH_MESSAGES, came]))
    await expect.poll(() => chatReads(backend, 101).length).toBe(5)
    await settle()
    await expect(handledBy(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
    await expect(rowOf(page, '+60100000101')).toHaveCount(0)
    for (const query of chatReads(backend, 101).slice(1)) expect(query).toEqual({ background: '1' })
  })

  test('a message written after a read that already had its change is read 10 seconds after that read', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    const first = moved(WORKBENCH_ROWS[0], '14:30')
    const second = moved(WORKBENCH_ROWS[0], '14:31')
    const came = workbenchMessage(506, { body: 'Is breakfast included?', created_at: workbenchMoment('14:31') })
    let latest: Reply = opened(first, WORKBENCH_MESSAGES)
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request) ? latest : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
    answer.now = changed({ conversations: [first] })
    await untilAsked(page, backend, 1)
    await expect.poll(() => chatReads(backend, 101).length).toBe(2)

    // The read 10 seconds after finds it changed again, the message for that not written yet;
    // from then on the changes give it as that read did.
    answer.now = changed()
    latest = opened(second, WORKBENCH_MESSAGES)
    await page.clock.runFor(10_000)
    await expect.poll(() => chatReads(backend, 101).length).toBe(3)
    answer.now = changed({ conversations: [second] })
    await nextAsk(page, backend)
    await settle()
    latest = opened(second, [...WORKBENCH_MESSAGES, came])
    await page.clock.runFor(10_000)
    await expect(chat(page).locator('.wb-bubble').last()).toHaveText(came.body)
    await page.clock.runFor(30_000)
    await settle()
    expect(chatReads(backend, 101)).toEqual([{}, ...Array.from({ length: 3 }, () => ({ background: '1' }))])
  })

  test('a chat opened just after it changed is read once more 10 seconds later; one that had not, is not', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    // By the server's clock: the list was read at 3 pm.
    const just = { ...WORKBENCH_ROWS[0], ...at('15:00') }
    const quiet = { ...WORKBENCH_ROWS[2], updated_at: '2026-12-20T14:59:50+08:00' }
    const came = workbenchMessage(506, { body: 'Is breakfast included?', created_at: workbenchMoment('15:00') })
    backend.on('GET', chatPath(103), () => opened(quiet, WORKBENCH_MESSAGES))
    backend.on('GET', chatPath(101), (request) =>
      opened(just, inBackground(request) ? [...WORKBENCH_MESSAGES, came] : WORKBENCH_MESSAGES),
    )
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000103').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
    await page.clock.runFor(20_000)
    await settle()
    expect(chatReads(backend, 103)).toEqual([{}])

    // The changes give it as it was opened, so only the opening tells.
    answer.now = changed({ conversations: [just] })
    await rowOf(page, '+60100000101').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
    await page.clock.runFor(9_000)
    await settle()
    expect(chatReads(backend, 101)).toEqual([{}])
    await page.clock.runFor(1_000)
    await expect(chat(page).locator('.wb-bubble').last()).toHaveText(came.body)
    await page.clock.runFor(30_000)
    await settle()
    expect(chatReads(backend, 101)).toEqual([{}, { background: '1' }])
  })

  test('a chat not read again stays as it was and is read after the next answer; a 404 says it can no longer be seen', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    let latest: Reply = UNREACHABLE
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request) ? latest : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)

    answer.now = changed({ conversations: [moved(WORKBENCH_ROWS[0], '14:30')] })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect.poll(() => chatReads(backend, 101).length).toBe(2)
    await settle()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
    await expect(chat(page).getByRole('heading', { name: IN_EN.chat_bad })).toHaveCount(0)
    await expect(handledBy(page)).toHaveText(IN_EN.s_you)

    latest = NOT_FOUND
    await untilAsked(page, backend, 2)
    await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    await expect(rows(page)).toHaveCount(NUMBERS.length - 1)
    await expect(page.getByText('+60100000101', { exact: true })).toHaveCount(0)
    await page.clock.runFor(20_000)
    await settle()
    expect(chatReads(backend, 101)).toEqual([{}, { background: '1' }, { background: '1' }])
  })

  test('too_many reads the chat open again, though it is not in the filter and the list read whole cannot show it', async ({
    page,
    backend,
  }) => {
    backend.on('GET', CONVERSATIONS, (request) => (viewOf(request) === 'requested' ? only(WORKBENCH_ROWS[1]) : list({})))
    const answer = answering(backend)
    const taken = { ...WORKBENCH_ROWS[2], state: 'human', assignee: { id: 7, name: USERNAME }, ...at('14:30') }
    backend.on('GET', chatPath(103), (request) =>
      inBackground(request) ? opened(taken, [workbenchMessage(1)]) : opened(WORKBENCH_ROWS[2], [workbenchMessage(1)]),
    )
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000103').click()
    await expect(handledBy(page)).toHaveText(IN_EN.s_ai)
    await filterButton(page, 'waiting').click()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000102'])

    answer.now = changed({ read_at: readAt(1), too_many: true })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect(handledBy(page)).toHaveText(IN_EN.s_you)
    expect(chatReads(backend, 103)).toEqual([{}, { background: '1' }])
    await expect.poll(() => reads(backend).at(-1)).toEqual({ view: 'requested' })
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000102'])
  })

  test('the latest page joins what is shown: the bottom followed, a place further up kept, each new message said', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    let latest: Reply = opened(WORKBENCH_ROWS[2], messagesFrom(32), true)
    backend.on('GET', chatPath(103), (request) => {
      if (inBackground(request)) return latest
      if (pagingBack(request)) return { status: 200, body: workbenchDetail(WORKBENCH_ROWS[2], messagesFrom(1), false, true) }
      return opened(WORKBENCH_ROWS[2], messagesFrom(31), true)
    })
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000103').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(30)
    const said = chat(page).locator('[aria-live="polite"]')
    await expect(said).toHaveCount(1)
    await expect(said.locator('p')).toHaveCount(0)

    // Reading at the top: the new one comes below, and the place stays.
    await thread(page).evaluate((element) => {
      element.scrollTop = 0
    })
    answer.now = changed({ conversations: [moved(WORKBENCH_ROWS[2], '14:30')] })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect(chat(page).locator('.wb-bubble')).toHaveText(numbered(31, 31))
    expect(await thread(page).evaluate((element) => element.scrollTop)).toBe(0)
    await expect(said.locator('p')).toHaveText(['Message number 61 2:09 pm'])

    // Within 80 pixels of the bottom: taken to it.
    await thread(page).evaluate((element) => {
      element.scrollTop = element.scrollHeight - element.clientHeight - 50
    })
    latest = opened(WORKBENCH_ROWS[2], [...messagesFrom(33), workbenchMessage(63, { role: 'assistant' })], true)
    answer.now = changed({ conversations: [moved(WORKBENCH_ROWS[2], '14:31')] })
    await nextAsk(page, backend)
    answer.now = changed()
    await expect(chat(page).locator('.wb-bubble')).toHaveText(numbered(31, 33))
    await expect.poll(() => atBottom(page)).toBe(true)
    await expect(said.locator('p')).toHaveText(['Message number 62 2:09 pm', 'Message number 63 AI · 2:09 pm'])

    // Earlier pages stay, and are not said.
    await olderButton(page).click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(63)
    await expect(olderButton(page)).toHaveCount(0)
    await expect(said.locator('p')).toHaveText(['Message number 62 2:09 pm', 'Message number 63 AI · 2:09 pm'])
    latest = opened(WORKBENCH_ROWS[2], messagesFrom(35, 30), true)
    answer.now = changed({ conversations: [moved(WORKBENCH_ROWS[2], '14:32')] })
    await nextAsk(page, backend)
    answer.now = changed()
    await expect(chat(page).locator('.wb-bubble')).toHaveText(numbered(1, 64))
    await expect(olderButton(page)).toHaveCount(0)
    await expect(said.locator('p')).toHaveText(['Message number 64 2:09 pm'])
    expect(chatReads(backend, 103).filter((query) => 'before' in query)).toEqual([{ before: '31' }])
  })

  test('a latest page that does not join on is shown alone, at the bottom and unsaid; an earlier page on its way is dropped', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    const earlier = held()
    backend.on('GET', chatPath(103), (request) => {
      if (inBackground(request)) return opened(WORKBENCH_ROWS[2], messagesFrom(100), true)
      if (pagingBack(request)) return earlier.reply
      return opened(WORKBENCH_ROWS[2], messagesFrom(31), true)
    })
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000103').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(30)
    await thread(page).evaluate((element) => {
      element.scrollTop = 0
    })
    await olderButton(page).click()
    await expect(olderButton(page)).toBeDisabled()

    answer.now = changed({ conversations: [moved(WORKBENCH_ROWS[2], '14:30')] })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect(chat(page).locator('.wb-bubble')).toHaveText(numbered(100, 30))
    await expect.poll(() => atBottom(page)).toBe(true)
    await expect(olderButton(page)).toBeEnabled()
    await expect(chat(page).locator('[aria-live="polite"] p')).toHaveCount(0)

    const response = page.waitForResponse((each) => new URL(each.url()).searchParams.get('before') === '31')
    earlier.release({ status: 200, body: workbenchDetail(WORKBENCH_ROWS[2], messagesFrom(1), false, true) })
    await response
    await settle()
    await expect(chat(page).locator('.wb-bubble')).toHaveText(numbered(100, 30))
    await expect(olderButton(page)).toBeEnabled()
  })

  // -- CHAT-TASK-138 --------------------------------------------------------------

  test('a reading whole without an answer is stopped by another filter: the next round 3 seconds on, not a failure', async ({
    page,
    backend,
  }) => {
    let whole: Reply | Promise<Reply> = list({})
    backend.on('GET', CONVERSATIONS, (request) => (viewOf(request) === 'requested' ? only(WORKBENCH_ROWS[1]) : whole))
    const answer = answering(backend, UNREACHABLE)
    await page.goto('/workbench')
    await listed(page)

    // One round failed, then one whose reading whole is never answered.
    await untilAsked(page, backend, 1)
    whole = new Promise<Reply>(() => {})
    answer.now = changed({ read_at: readAt(1), too_many: true })
    await untilAsked(page, backend, 2)
    await expect.poll(() => reads(backend).length).toBe(2)
    answer.now = changed({ read_at: readAt(2) })

    await filterButton(page, 'waiting').click()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000102'])
    await page.clock.runFor(ROUND)
    await expect.poll(() => asks(backend).length).toBe(3)
    await settle()
    await expect(page.getByRole('status')).toHaveCount(0)
    expect(asks(backend).map((query) => query.since)).toEqual([
      WORKBENCH_LIST.read_at,
      WORKBENCH_LIST.read_at,
      WORKBENCH_LIST.read_at,
    ])
    expect(reads(backend)).toEqual([{ view: 'all' }, { view: 'all' }, { view: 'requested' }])
  })

  test('every row read gone with pages to come: the skeleton and the first page again, filter and number kept', async ({
    page,
    backend,
  }) => {
    const asking = (id: number, time: string) =>
      workbenchSummary(id, { state: 'requested', since: workbenchMoment(time), ...at(time) })
    const left = (row: WorkbenchSummary): WorkbenchSummary => ({ ...row, state: 'human', updated_at: workbenchMoment('14:55') })
    const first = [asking(131, '14:40'), asking(132, '14:30')]
    const again = held()
    let firsts = 0
    backend.on('GET', CONVERSATIONS, (request) => {
      if (viewOf(request) !== 'requested') return list({})
      firsts += 1
      return firsts === 1 ? list({ conversations: first, next_page: 'page-2' }) : again.reply
    })
    const answer = answering(backend)
    await page.goto('/workbench')
    await listed(page)
    await numbersBox(page).selectOption({ label: '+60100000001' })
    await filterButton(page, 'waiting').click()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000131', '+60100000132'])

    answer.now = changed({ conversations: first.map(left) })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect(skeleton(page)).toBeVisible()
    await expect.poll(() => firsts).toBe(2)
    await expect(page.getByText(IN_EN.empty_f, { exact: true })).toHaveCount(0)
    await expect(filterButton(page, 'waiting')).toHaveAttribute('aria-pressed', 'true')
    await expect(numbersBox(page)).toHaveValue('1')
    again.release(only(asking(133, '14:00')))
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000133'])

    // With no page to come, the last row gone is nothing, as ever, and nothing more is read.
    answer.now = changed({ conversations: [left(asking(133, '14:00'))] })
    await nextAsk(page, backend)
    await expect(page.getByText(IN_EN.empty_f, { exact: true })).toBeVisible()
    await settle()
    expect(reads(backend)).toEqual([
      { view: 'all' },
      { view: 'all', channel: '1' },
      { view: 'requested', channel: '1' },
      { view: 'requested', channel: '1' },
    ])
  })

  test('every row gone: a page of Show more on its way is not waited for, and its answer dropped; a reading whole is', async ({
    page,
    backend,
  }) => {
    const rest = held()
    let first: () => Reply | Promise<Reply> = () => list({ conversations: WORKBENCH_ROWS.slice(0, 2), next_page: 'page-2' })
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.get('cursor') === 'page-2' ? rest.reply : first(),
    )
    const answer = answering(backend)
    await page.goto('/workbench')
    await expect(rows(page)).toHaveCount(2)
    const more = page.getByRole('button', { name: IN_EN.more, exact: true })
    await more.click()
    await expect.poll(() => reads(backend).length).toBe(2)

    // Show more on its way: read again at once.
    const again = held()
    first = () => again.reply
    answer.now = changed({ gone: [101, 102] })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect(skeleton(page)).toBeVisible()
    await expect.poll(() => reads(backend).length).toBe(3)
    again.release(list({ conversations: WORKBENCH_ROWS.slice(2, 4), next_page: 'page-2' }))
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000103', '+60100000104'])
    const late = page.waitForResponse((each) => each.url().includes('cursor=page-2'))
    rest.release(list({ conversations: WORKBENCH_ROWS.slice(5), next_page: null }))
    await late
    await settle()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000103', '+60100000104'])
    await expect(more).toBeVisible()

    // A reading whole on its way: waited for, and, not read, the first page read again.
    const slow = held()
    first = () => slow.reply
    answer.now = changed({ too_many: true, gone: [103, 104] })
    await nextAsk(page, backend)
    answer.now = changed()
    await expect(skeleton(page)).toBeVisible()
    await expect.poll(() => reads(backend).length).toBe(4)
    await settle()
    expect(reads(backend)).toHaveLength(4)
    first = () => only(...WORKBENCH_ROWS.slice(0, 3))
    slow.release(UNREACHABLE)
    await expect(rows(page).locator('.wb-num')).toHaveText(NUMBERS.slice(0, 3))
    expect(reads(backend)).toHaveLength(5)
    for (const query of reads(backend).filter((each) => each.cursor === undefined)) expect(query).toEqual({ view: 'all' })
  })

  test('a reading whole not read is tried again next round on that list, and not once another filter is read', async ({
    page,
    backend,
  }) => {
    let all: Reply = list({})
    let waiting: Reply = only(WORKBENCH_ROWS[1])
    backend.on('GET', CONVERSATIONS, (request) => (viewOf(request) === 'requested' ? waiting : all))
    const answer = answering(backend, changed({ read_at: readAt(1), too_many: true }))
    await page.goto('/workbench')
    await listed(page)

    all = UNREACHABLE
    await untilAsked(page, backend, 1)
    await expect.poll(() => reads(backend).length).toBe(2)
    answer.now = changed({ read_at: readAt(2) })
    await filterButton(page, 'waiting').click()
    await expect(rows(page).locator('.wb-num')).toHaveText(['+60100000102'])
    await untilAsked(page, backend, 2)
    await settle()
    expect(reads(backend)).toEqual([{ view: 'all' }, { view: 'all' }, { view: 'requested' }])

    // On the same list, the next round reads it whole again.
    waiting = UNREACHABLE
    answer.now = changed({ read_at: readAt(3), too_many: true })
    await nextAsk(page, backend)
    await expect.poll(() => reads(backend).length).toBe(4)
    answer.now = changed({ read_at: readAt(4) })
    waiting = only(WORKBENCH_ROWS[1])
    await nextAsk(page, backend)
    await expect.poll(() => reads(backend).length).toBe(5)
    await nextAsk(page, backend)
    await settle()
    expect(reads(backend)).toHaveLength(5)
  })

  test('an answer moves on the read_at a chat opened is judged by: one changed 5 seconds before the list is not read again', async ({
    page,
    backend,
  }) => {
    answering(backend, changed({ read_at: readAt(1) }))
    // By the server's clock: the list was read at 3 pm, the round a minute later, without it.
    const quiet = { ...WORKBENCH_ROWS[2], updated_at: '2026-12-20T14:59:55+08:00' }
    backend.on('GET', chatPath(103), () => opened(quiet, WORKBENCH_MESSAGES))
    await page.goto('/workbench')
    await listed(page)
    await untilAsked(page, backend, 1)
    await rowOf(page, '+60100000103').click()
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length)
    await page.clock.runFor(20_000)
    await settle()
    expect(chatReads(backend, 103)).toEqual([{}])
  })

  test('Show more gone as a reading whole comes: the focus to the last row, with none to the filter; elsewhere it stays', async ({
    page,
    backend,
  }) => {
    const paged = list({ conversations: WORKBENCH_ROWS.slice(0, 3), next_page: 'page-2' })
    let first: Reply = paged
    backend.on('GET', CONVERSATIONS, () => first)
    answering(backend, changed({ too_many: true }))
    await page.goto('/workbench')
    await expect(rows(page)).toHaveCount(3)
    const more = page.getByRole('button', { name: IN_EN.more, exact: true })

    await more.focus()
    first = list({ conversations: WORKBENCH_ROWS.slice(0, 4), next_page: null })
    await untilAsked(page, backend, 1)
    await expect(more).toHaveCount(0)
    await expect(rowOf(page, '+60100000104')).toBeFocused()

    // The focus on a row stays there.
    first = paged
    await nextAsk(page, backend)
    await expect(more).toBeVisible()
    await rowOf(page, '+60100000102').focus()
    first = list({ conversations: WORKBENCH_ROWS.slice(0, 3), next_page: null })
    await nextAsk(page, backend)
    await expect(more).toHaveCount(0)
    await expect(rowOf(page, '+60100000102')).toBeFocused()

    // No row left: the filter picked.
    first = paged
    await nextAsk(page, backend)
    await expect(more).toBeVisible()
    await more.focus()
    first = list({ conversations: [], next_page: null })
    await nextAsk(page, backend)
    await expect(page.getByText(IN_EN.empty_h, { exact: true })).toBeVisible()
    await expect(filterButton(page, 'all')).toBeFocused()
  })

  test('a 401 while signing out goes to the sign-in saying nothing, nor once the sign-out is answered', async ({
    page,
    backend,
  }) => {
    const out = held()
    backend.on('DELETE', SESSION, () => out.reply)
    const answer = answering(backend)
    await page.goto('/workbench')
    await listed(page)

    answer.now = SIGNED_OUT
    await page.getByRole('button', { name: EN.out, exact: true }).click()
    await expect.poll(() => backend.calls.some((call) => call.method === 'DELETE')).toBe(true)
    await untilAsked(page, backend, 1)
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
    const done = page.waitForResponse((each) => each.request().method() === 'DELETE')
    out.release(DONE)
    await done
    await settle()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
  })

  test('a 401 after a sign-out not confirmed goes to the sign-in, told the session has ended', async ({ page, backend }) => {
    backend.on('DELETE', SESSION, () => UNREACHABLE)
    const answer = answering(backend)
    await page.goto('/workbench')
    await listed(page)

    await page.getByRole('button', { name: EN.out, exact: true }).click()
    await expect(page.getByRole('alert')).toHaveText(EN.not_out)
    answer.now = SIGNED_OUT
    await untilAsked(page, backend, 1)
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(EN.expired)
  })
})

// -- replying (CHAT-TASK-109) -----------------------------------------------------

// The reply box, sending and the 24-hour window, held to the boards
// inbox-desktop, chat-phone, chat-ai, chat-waiting, chat-waiting-phone,
// chat-other, chat-closed, chat-closed-phone and chat-unsent, the time moved by
// Playwright's clock. The chats' window closes at 2:21 pm tomorrow unless a test says otherwise.

const REPLY_WAIT = 30_000
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
const ALEX = { id: 8, name: 'alex' }
const OTHERS = IN_EN.others.replaceAll('{name}', 'alex')
const TAKEN = IN_EN.taken.replaceAll('{name}', 'alex')

interface ReplyBody {
  text: string
  key: string
}

function replyPath(id: number): string {
  return `${chatPath(id)}/reply`
}

function replyCalls(backend: FakeBackend, id = 101) {
  return backend.calls.filter((call) => call.method === 'POST' && call.path === replyPath(id))
}

function sentBodies(backend: FakeBackend, id = 101): ReplyBody[] {
  return replyCalls(backend, id).map((call) => call.body as ReplyBody)
}

/** A 200 to a reply, as the backend gives it. */
function replied(status: 'sent' | 'failed' | 'unknown', summary: WorkbenchSummary | null = null): Reply {
  return { status: 200, body: { status, reply_id: 900, claimed: false, summary } }
}

function refusedAs(status: number, detail: string, summary: WorkbenchSummary | null = null): Reply {
  return { status, body: { detail, summary } }
}

/** A first page whose window closes at `window`. */
function closingAt(summary: WorkbenchSummary, window: string | null, messages = WORKBENCH_MESSAGES): Reply {
  return { status: 200, body: { ...workbenchDetail(summary, messages), window_closes_at: window } }
}

/** Replies to a conversation answered with what `now` is when each comes. */
function replying(backend: FakeBackend, first: Reply | Promise<Reply> = replied('sent'), id = 101) {
  const answer = { now: first }
  backend.on('POST', replyPath(id), () => answer.now)
  return answer
}

/** The chat as the backend has it after: each reply sent so far written in it once, as the one signed in's, at 3 pm. */
function withEchoes(backend: FakeBackend, summary = WORKBENCH_ROWS[0]): Reply {
  const once = [...new Map(sentBodies(backend).map((body) => [body.key, body])).values()]
  const echoes = once.map((body, index) =>
    workbenchMessage(600 + index, {
      role: 'assistant',
      source: 'workbench',
      agent: { id: 7, name: USERNAME },
      body: body.text,
      created_at: workbenchMoment('15:00'),
    }),
  )
  return opened(summary, [...WORKBENCH_MESSAGES, ...echoes])
}

function replyBox(page: Page) {
  return chat(page).getByRole('textbox', { name: IN_EN.write, exact: true })
}

function sendButton(page: Page) {
  return chat(page).getByRole('button', { name: IN_EN.send, exact: true })
}

function noteOf(page: Page) {
  return chat(page).locator('.wb-compose-note')
}

function untilLine(page: Page) {
  return chat(page).locator('.wb-compose-until')
}

function unsent(page: Page) {
  return chat(page).locator('.wb-unsent')
}

function resendButton(page: Page) {
  return chat(page).getByRole('button', { name: IN_EN.resend, exact: true })
}

function reuseButton(page: Page) {
  return chat(page).getByRole('button', { name: IN_EN.reuse, exact: true })
}

function copyButton(page: Page) {
  return chat(page).getByRole('button', { name: IN_EN.copy, exact: true })
}

/** What a reply held says under it. */
function saidOf(page: Page, index = 0) {
  return unsent(page).nth(index).locator('.wb-said span')
}

/** How many bubbles say exactly `text`. */
function bubblesSaying(page: Page, text: string): Promise<number> {
  return chat(page)
    .locator('.wb-bubble')
    .evaluateAll((all, wanted) => all.filter((element) => element.textContent === wanted).length, text)
}

async function openChat(page: Page, number = '+60100000101') {
  await page.goto('/workbench')
  await listed(page)
  await rowOf(page, number).click()
  await expect(heading(page)).toHaveText(number)
}

/** Waits for the answer to a reply to reach the page. */
async function replyAnswered(page: Page, release: () => void, id = 101) {
  const response = page.waitForResponse((each) => new URL(each.url()).pathname === replyPath(id))
  release()
  await response
  await settle()
}

test.describe('replying', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  // The clock stands at 3 pm, and moves only when a test moves it.
  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
  })

  // -- who may reply ----------------------------------------------------------------

  test('who may reply: the box and what it says above it, by the summary, in English and in Chinese', async ({
    page,
    backend,
  }) => {
    const alexHas = { ...WORKBENCH_ROWS[3], assigning: true }
    const roundOn = workbenchSummary(108, { state: 'human', assignee: ALEX, assigning: false })
    const cases: { number: string; summary: WorkbenchSummary; note: string | null; box: boolean; board?: string }[] = [
      { number: '+60100000103', summary: WORKBENCH_ROWS[2], note: IN_EN.take_ai, box: true, board: 'chat-ai' },
      { number: '+60100000102', summary: WORKBENCH_ROWS[1], note: IN_EN.take_wait, box: true, board: 'chat-waiting' },
      { number: '+60100000101', summary: WORKBENCH_ROWS[0], note: null, box: true, board: 'inbox-desktop' },
      { number: '+60100000104', summary: alexHas, note: OTHERS, box: false, board: 'chat-other' },
      // No one assigning on this channel: anyone replies, a round going on or not.
      { number: '+60100000108', summary: roundOn, note: null, box: true },
    ]
    backend.on('GET', CONVERSATIONS, () => only(...WORKBENCH_ROWS.slice(0, 3), alexHas, roundOn))
    for (const { summary } of cases) backend.on('GET', chatPath(summary.id), () => opened(summary, WORKBENCH_MESSAGES))
    await page.goto('/workbench')
    await listed(page)

    for (const each of cases) {
      await rowOf(page, each.number).click()
      await expect(heading(page)).toHaveText(each.number)
      if (each.note === null) await expect(noteOf(page)).toHaveCount(0)
      else await expect(noteOf(page)).toHaveText([each.note])
      if (each.box) {
        await expect(replyBox(page)).toBeEnabled()
        await expect(replyBox(page)).toHaveAttribute('placeholder', IN_EN.write)
        await expect(untilLine(page)).toHaveText('You can reply until 2:21 pm tomorrow.')
        // Nothing written yet: Send is there, and off.
        await expect(sendButton(page)).toBeDisabled()
      } else {
        await expect(replyBox(page)).toHaveCount(0)
        await expect(sendButton(page)).toHaveCount(0)
        await expect(chat(page).locator('textarea')).toHaveCount(0)
      }
      if (each.board) expect(await missingPaths(page, each.board)).toEqual([])
    }

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await rowOf(page, '+60100000103').click()
    await expect(noteOf(page)).toHaveText(IN_ZH.take_ai)
    await expect(chat(page).getByRole('textbox', { name: IN_ZH.write, exact: true })).toHaveAttribute(
      'placeholder',
      IN_ZH.write,
    )
    await expect(untilLine(page)).toHaveText('明天下午 2:21 前都能回复。')
    await rowOf(page, '+60100000104').click()
    await expect(noteOf(page)).toHaveText(IN_ZH.others.replaceAll('{name}', 'alex'))
    expect(replyCalls(backend)).toHaveLength(0)
  })

  test('a supervisor may reply to a colleague’s chat', async ({ page, backend }) => {
    const alexHas = { ...WORKBENCH_ROWS[3], assigning: true }
    backend.on('GET', SESSION, () => signedInAs(USERNAME, 'supervisor'))
    backend.on('GET', CONVERSATIONS, () => only(...WORKBENCH_ROWS.slice(0, 3), alexHas))
    backend.on('GET', chatPath(104), () => opened(alexHas, WORKBENCH_MESSAGES))
    await openChat(page, '+60100000104')
    await expect(handledBy(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
    await expect(replyBox(page)).toBeEnabled()
    await expect(noteOf(page)).toHaveCount(0)
    await expect(chat(page).getByText(OTHERS)).toHaveCount(0)
  })

  // -- the window -------------------------------------------------------------------

  test('closing today, it says so, and closes by itself at its moment, the words kept and nothing sent', async ({
    page,
    backend,
  }) => {
    backend.on('GET', chatPath(101), () => closingAt(WORKBENCH_ROWS[0], workbenchMoment('15:30')))
    replying(backend)
    await openChat(page)
    await expect(untilLine(page)).toHaveText('You can reply until 3:30 pm today.')
    await replyBox(page).fill('Half a thought')
    await expect(sendButton(page)).toBeEnabled()

    await page.clock.runFor(30 * 60_000 - 1)
    await settle()
    await expect(replyBox(page)).toBeEnabled()
    await page.clock.runFor(1)
    await expect(replyBox(page)).toBeDisabled()
    await expect(replyBox(page)).toHaveValue('Half a thought')
    await expect(replyBox(page)).toHaveAttribute('placeholder', IN_EN.shut)
    await expect(noteOf(page)).toHaveText(IN_EN.shut_sub)
    await expect(sendButton(page)).toHaveCount(0)
    await expect(untilLine(page)).toHaveCount(0)
    await settle()
    expect(replyCalls(backend)).toHaveLength(0)
  })

  test('with no window, or one that has passed, the box is there but closed, as the board', async ({ page, backend }) => {
    backend.on('GET', chatPath(101), () => closingAt(WORKBENCH_ROWS[0], null))
    backend.on('GET', chatPath(103), () => closingAt(WORKBENCH_ROWS[2], workbenchMoment('14:00')))
    await openChat(page)
    for (const number of ['+60100000101', '+60100000103']) {
      await rowOf(page, number).click()
      await expect(heading(page)).toHaveText(number)
      await expect(replyBox(page)).toBeVisible()
      await expect(replyBox(page)).toBeDisabled()
      await expect(replyBox(page)).toHaveAttribute('placeholder', IN_EN.shut)
      // What closed means, and not what replying would do.
      await expect(noteOf(page)).toHaveText([IN_EN.shut_sub])
      await expect(sendButton(page)).toHaveCount(0)
      // In its place, the main button (CHAT-TASK-112).
      await expect(chat(page).getByRole('button', { name: IN_EN.use_tpl })).toHaveClass('wb-send')
    }
    expect(await missingPaths(page, 'chat-closed')).toEqual([])
  })

  test('the words today and tomorrow follow midnight, at the next answer to the changes', async ({ page, backend }) => {
    // Set apart from the clock at 3 pm: a page of its own, moved to just before midnight.
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
    await page.clock.setSystemTime(new Date('2026-12-20T23:59:58.000+08:00'))
    await openChat(page)
    await expect(untilLine(page)).toHaveText('You can reply until 2:21 pm tomorrow.')
    await untilAsked(page, backend, 1)
    await expect(untilLine(page)).toHaveText('You can reply until 2:21 pm today.')
  })

  test('refused as closed the first time: the words go back, closed until the chat gives a later window', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    let latest: Reply = opened(moved(WORKBENCH_ROWS[0], '14:30'), WORKBENCH_MESSAGES)
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request) ? latest : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    replying(backend, refusedAs(409, 'window_closed', WORKBENCH_ROWS[0]))
    await openChat(page)
    await replyBox(page).fill('Are you still there?')
    await sendButton(page).click()
    await expect(replyBox(page)).toBeDisabled()
    await expect(replyBox(page)).toHaveValue('Are you still there?')
    await expect(unsent(page)).toHaveCount(0)
    await expect(noteOf(page)).toHaveText(IN_EN.shut_sub)
    await expect(sendButton(page)).toHaveCount(0)

    // Read again, the same window: still closed.
    answer.now = changed({ conversations: [moved(WORKBENCH_ROWS[0], '14:30')] })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect.poll(() => chatReads(backend, 101).length).toBe(2)
    await settle()
    await expect(replyBox(page)).toBeDisabled()

    // The customer writes again: a later window, and the box opens with the words in it.
    const wrote = workbenchMessage(506, { body: 'Hello?', created_at: workbenchMoment('15:00') })
    const now101 = moved(WORKBENCH_ROWS[0], '15:00')
    latest = closingAt(now101, workbenchMoment('15:00', '2026-12-21'), [...WORKBENCH_MESSAGES, wrote])
    answer.now = changed({ conversations: [now101] })
    await nextAsk(page, backend)
    answer.now = changed()
    await expect(replyBox(page)).toBeEnabled()
    await expect(replyBox(page)).toHaveValue('Are you still there?')
    await expect(untilLine(page)).toHaveText('You can reply until 3:00 pm tomorrow.')
    await expect(sendButton(page)).toBeEnabled()
    expect(replyCalls(backend)).toHaveLength(1)
  })

  test('refused as closed after no answer: kept as not sent, its words not back; closed, no_answer goes again in words', async ({
    page,
    backend,
  }) => {
    const answer = replying(backend, { offline: true })
    await openChat(page)
    await replyBox(page).fill('First try')
    await sendButton(page).click()
    await expect(saidOf(page, 0)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)
    await replyBox(page).fill('Second try')
    await sendButton(page).click()
    await expect(saidOf(page, 1)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)

    const slow = held()
    answer.now = slow.reply
    await unsent(page).nth(1).getByRole('button', { name: IN_EN.resend, exact: true }).click()
    await expect(unsent(page).nth(1).locator('.wb-said')).toHaveText(IN_EN.sending)
    // Only one on its way: every Send again is off meanwhile.
    await expect(resendButton(page)).toBeDisabled()
    await replyBox(page).fill('Half written')
    await replyAnswered(page, () => slow.release(refusedAs(409, 'window_closed')))

    await expect(replyBox(page)).toBeDisabled()
    await expect(replyBox(page)).toHaveValue('Half written')
    await expect(unsent(page)).toHaveCount(2)
    await expect(saidOf(page, 1)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
    // Not sent, closed: Send again chooses a template for it (CHAT-TASK-112), at the test of that.
    await expect(unsent(page).nth(1).getByRole('button')).toHaveText([IN_EN.resend])
    await expect(resendButton(page)).toHaveCount(2)
    await expect(unsent(page).nth(0).getByRole('button', { name: IN_EN.resend, exact: true })).toBeEnabled()

    answer.now = replied('sent')
    await unsent(page).nth(0).getByRole('button', { name: IN_EN.resend, exact: true }).click()
    await expect.poll(() => replyCalls(backend).length).toBe(4)
    const bodies = sentBodies(backend)
    expect(bodies[2]).toEqual(bodies[1])
    expect(bodies[3]).toEqual(bodies[0])
    expect(bodies[0].key).not.toBe(bodies[1].key)
    await expect(replyBox(page)).toHaveValue('Half written')
  })

  // -- writing and sending ------------------------------------------------------------

  test('what is sent is the words trimmed and a key, as JSON with the anti-forgery header, once however pressed', async ({
    page,
    backend,
  }) => {
    const first = held()
    const answer = replying(backend, first.reply)
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request) ? withEchoes(backend) : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    await openChat(page)
    await replyBox(page).fill('  \n Hello there \u001f\u0085 ')
    await sendButton(page).dblclick()
    await expect(unsent(page)).toHaveCount(1)
    await expect(unsent(page).locator('.wb-bubble')).toHaveText('Hello there')
    await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)
    await expect(replyBox(page)).toHaveValue('')

    // Writing goes on meanwhile; nothing more goes, from the button or the keyboard.
    await replyBox(page).fill('More to say')
    await expect(sendButton(page)).toBeDisabled()
    await sendButton(page).click({ force: true })
    await replyBox(page).press('Control+Enter')
    await replyBox(page).press('Meta+Enter')
    await settle()
    const calls = replyCalls(backend)
    expect(calls).toHaveLength(1)
    expect(calls[0].body).toEqual({ text: 'Hello there', key: expect.stringMatching(UUID) })
    expect(calls[0].headers['content-type']).toBe('application/json')
    expect(calls[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(calls[0].query).toEqual({})

    answer.now = replied('sent')
    first.release(replied('sent'))
    // Read again once answered, the chat has it: one message, not two.
    await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }])
    await settle()
    expect(await bubblesSaying(page, 'Hello there')).toBe(1)
    await expect(unsent(page)).toHaveCount(0)
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length + 1)
    await expect(replyBox(page)).toHaveValue('More to say')

    // Enter alone is a new line; Ctrl or Cmd with Enter sends, each a reply of its own.
    await replyBox(page).press('Enter')
    await expect(replyBox(page)).toHaveValue('More to say\n')
    await replyBox(page).press('Control+Enter')
    await expect.poll(() => replyCalls(backend).length).toBe(2)
    await expect(replyBox(page)).toHaveValue('')
    await expect.poll(() => chatReads(backend, 101).length).toBe(3)
    await settle()
    expect(await bubblesSaying(page, 'More to say')).toBe(1)
    await replyBox(page).fill('And one more')
    await replyBox(page).press('Meta+Enter')
    await expect.poll(() => replyCalls(backend).length).toBe(3)
    const bodies = sentBodies(backend)
    expect(bodies.map((body) => body.text)).toEqual(['Hello there', 'More to say', 'And one more'])
    expect(new Set(bodies.map((body) => body.key)).size).toBe(3)
  })

  test('nothing but white space is not sent, nor 4097 emoji; 4096 are, whole', async ({ page, backend }) => {
    replying(backend)
    await openChat(page)
    for (const blank of [' \n\t ', '\u001c\u001d\u001e\u001f\u0085', ' 　  \u0085\n']) {
      await replyBox(page).fill(blank)
      await expect(sendButton(page)).toBeDisabled()
      await sendButton(page).click({ force: true })
      await replyBox(page).press('Control+Enter')
    }
    const tooMany = '😀'.repeat(4097)
    await replyBox(page).fill(tooMany)
    await expect(chat(page).getByRole('alert')).toHaveText(IN_EN.too_long)
    await expect(chat(page).getByRole('alert')).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
    await expect(sendButton(page)).toBeDisabled()
    await sendButton(page).click({ force: true })
    await replyBox(page).press('Control+Enter')
    await settle()
    expect(replyCalls(backend)).toHaveLength(0)
    // Not cut short.
    await expect(replyBox(page)).toHaveValue(tooMany)

    // The white space around them does not count.
    const most = '😀'.repeat(4096)
    await replyBox(page).fill(` ${most}\n\u0085`)
    await expect(chat(page).getByRole('alert')).toHaveCount(0)
    await sendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(1)
    expect(sentBodies(backend)[0].text).toBe(most)
  })

  test('sent: shown as sent until a read begun after the answer has it, then once; the same words twice are two', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    const now101 = moved(WORKBENCH_ROWS[0], '14:30')
    const before = held()
    const afterward = held()
    let latest = before.reply
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request) ? latest : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    replying(backend, replied('sent'))
    await openChat(page)
    const start = ['# Today', '2:09 pm', 'AI · 2:09 pm', '2:14 pm', 'You · 2:19 pm', '2:21 pm']

    // A read of the chat on its way before the reply is answered.
    answer.now = changed({ conversations: [now101] })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect.poll(() => chatReads(backend, 101).length).toBe(2)
    latest = afterward.reply

    // The words of a message already in the chat.
    const words = WORKBENCH_MESSAGES[3].body
    await replyBox(page).fill(words)
    await sendButton(page).click()
    await expect.poll(() => threadLines(page)).toEqual([...start, 'You · 3:00 pm'])
    expect(await bubblesSaying(page, words)).toBe(2)

    // The read begun before does not have it, and the reply stays; the one after it does.
    before.release(opened(now101, WORKBENCH_MESSAGES))
    await expect.poll(() => chatReads(backend, 101).length).toBe(3)
    await settle()
    expect(await threadLines(page)).toEqual([...start, 'You · 3:00 pm'])
    const echo = workbenchMessage(506, {
      role: 'assistant',
      source: 'workbench',
      agent: { id: 7, name: USERNAME },
      body: words,
      created_at: workbenchMoment('15:01'),
    })
    afterward.release(opened(now101, [...WORKBENCH_MESSAGES, echo]))
    await expect.poll(() => threadLines(page)).toEqual([...start, 'You · 3:01 pm'])
    expect(await bubblesSaying(page, words)).toBe(2)
    await expect(unsent(page)).toHaveCount(0)
    for (const query of chatReads(backend, 101).slice(1)) expect(query).toEqual({ background: '1' })
  })

  // -- not sent -----------------------------------------------------------------------

  // No answer in 30 seconds is the test after these; 409 reply_pending, Sending
  // since CHAT-TASK-110, is with what came of a reply, at the end.
  const NOT_SENT: { name: string; reply: () => Reply; said: string; again: 'resend' | 'reuse' }[] = [
    { name: 'a 200 failed', reply: () => replied('failed'), said: IN_EN.failed, again: 'resend' },
    { name: 'a 200 unknown', reply: () => replied('unknown'), said: IN_EN.maybe, again: 'reuse' },
    { name: 'no network', reply: () => ({ offline: true }), said: IN_EN.no_answer, again: 'resend' },
    { name: 'a 503', reply: () => UNREACHABLE, said: IN_EN.no_answer, again: 'resend' },
    {
      name: 'a 200 that is not JSON',
      reply: () => ({ status: 200, text: '<!doctype html><title>Not the API</title>' }),
      said: IN_EN.no_answer,
      again: 'resend',
    },
    { name: 'a 409 reply_unknown', reply: () => refusedAs(409, 'reply_unknown'), said: IN_EN.maybe, again: 'reuse' },
  ]

  for (const { name, reply, said, again } of NOT_SENT) {
    test(`a reply answered with ${name} says so, is not sent again by itself, and offers ${again}`, async ({
      page,
      backend,
    }) => {
      const answer = replying(backend, reply())
      await openChat(page)
      await replyBox(page).fill('Check-in starts at 3 pm.')
      await sendButton(page).click()
      await expect(saidOf(page)).toHaveText(`3:00 pm · ${said}`)
      await expect(unsent(page).locator('.wb-bubble')).toHaveText('Check-in starts at 3 pm.')
      await expect(unsent(page).locator('.wb-bubble')).toHaveCSS('border-top-style', 'dashed')
      if (said === IN_EN.failed) {
        await expect(saidOf(page)).toHaveCSS('color', rgb(LIGHT['--wb-error']))
        await expect(unsent(page).locator('.wb-bubble')).toHaveCSS('border-top-color', rgb(LIGHT['--wb-error']))
        expect(await missingPaths(page, 'chat-unsent')).toEqual([])
      } else {
        await expect(saidOf(page)).toHaveCSS('color', rgb(LIGHT['--wb-warn-text']))
      }
      await expect(replyBox(page)).toHaveValue('')
      await page.clock.runFor(60_000)
      await settle()
      expect(replyCalls(backend)).toHaveLength(1)

      answer.now = replied('sent')
      if (again === 'resend') {
        await expect(reuseButton(page)).toHaveCount(0)
        await resendButton(page).click()
        await expect.poll(() => replyCalls(backend).length).toBe(2)
        // The same key and the same words: one that went is not sent twice.
        expect(sentBodies(backend)[1]).toEqual(sentBodies(backend)[0])
        await expect(unsent(page)).toHaveCount(0)
      } else {
        await expect(resendButton(page)).toHaveCount(0)
        await reuseButton(page).click()
        await expect(replyBox(page)).toHaveValue('Check-in starts at 3 pm.')
        await expect(unsent(page)).toHaveCount(1)
        await sendButton(page).click()
        await expect.poll(() => replyCalls(backend).length).toBe(2)
        // Checked and sent again, it is a new reply, with a key of its own.
        const [one, other] = sentBodies(backend)
        expect(other.text).toBe(one.text)
        expect(other.key).not.toBe(one.key)
        await expect(unsent(page)).toHaveCount(1)
        await expect(saidOf(page)).toHaveText(`3:00 pm · ${said}`)
      }
    })
  }

  test('a reply with no answer in 30 seconds is taken as not answered, and sent again under its key', async ({
    page,
    backend,
  }) => {
    const answer = replying(backend, new Promise<Reply>(() => {}))
    await openChat(page)
    await replyBox(page).fill('Check-in starts at 3 pm.')
    await sendButton(page).click()
    await page.clock.runFor(REPLY_WAIT - 1)
    await settle()
    await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)
    await expect(sendButton(page)).toBeDisabled()
    await page.clock.runFor(1)
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)

    // It went after all: sent again, the backend says so, and one message is left.
    answer.now = replied('sent')
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request) ? withEchoes(backend) : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    await resendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(2)
    expect(sentBodies(backend)[1]).toEqual(sentBodies(backend)[0])
    await expect.poll(() => bubblesSaying(page, 'Check-in starts at 3 pm.')).toBe(1)
    await expect(unsent(page)).toHaveCount(0)
    // Opened, read at once after no answer (CHAT-TASK-110), and read once it went.
    await expect.poll(() => chatReads(backend, 101).length).toBe(3)
    await settle()
    expect(chatReads(backend, 101)).toHaveLength(3)
    expect(await bubblesSaying(page, 'Check-in starts at 3 pm.')).toBe(1)
    await expect(chat(page).locator('.wb-msg')).toHaveCount(WORKBENCH_MESSAGES.length + 1)
  })

  test('words going back, and Copy to reply box, go before what was written meanwhile', async ({ page, backend }) => {
    const slow = held()
    const answer = replying(backend, slow.reply)
    await openChat(page)
    await replyBox(page).fill('Check-in starts at 3 pm.')
    await sendButton(page).click()
    await replyBox(page).fill('Written meanwhile')
    await replyAnswered(page, () => slow.release(refusedAs(422, 'text_too_long')))
    await expect(replyBox(page)).toHaveValue('Check-in starts at 3 pm.\nWritten meanwhile')
    await expect(unsent(page)).toHaveCount(0)
    await expect(chat(page).getByRole('alert')).toHaveText(IN_EN.too_long)
    await expect(sendButton(page)).toBeDisabled()
    await replyBox(page).fill('Check-in starts at 3 pm.')
    await expect(chat(page).getByRole('alert')).toHaveCount(0)

    // Empty by the backend's count: back too, and nothing said.
    answer.now = refusedAs(422, 'text_empty')
    await sendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(2)
    await expect(replyBox(page)).toHaveValue('Check-in starts at 3 pm.')
    await expect(unsent(page)).toHaveCount(0)
    await expect(chat(page).getByRole('alert')).toHaveCount(0)

    // Can't tell: copied into the box before what is there, and it stays.
    answer.now = replied('unknown')
    await sendButton(page).click()
    await expect(reuseButton(page)).toBeVisible()
    await replyBox(page).fill('Also, breakfast is at 7.')
    await reuseButton(page).click()
    await expect(replyBox(page)).toHaveValue('Check-in starts at 3 pm.\nAlso, breakfast is at 7.')
    await expect(unsent(page)).toHaveCount(1)

    answer.now = replied('failed')
    await sendButton(page).click()
    await expect(unsent(page)).toHaveCount(2)
    // Two are shown as soon as it is pressed, which is before the backend has it.
    await expect.poll(() => replyCalls(backend).length).toBe(4)
    const bodies = sentBodies(backend)
    expect(bodies.map((body) => body.text)).toEqual([
      'Check-in starts at 3 pm.',
      'Check-in starts at 3 pm.',
      'Check-in starts at 3 pm.',
      'Check-in starts at 3 pm.\nAlso, breakfast is at 7.',
    ])
    expect(new Set(bodies.map((body) => body.key)).size).toBe(4)
  })

  test('a key taken: not sent, and Send again takes a new key with the same words', async ({ page, backend }) => {
    const answer = replying(backend, refusedAs(409, 'key_taken'))
    await openChat(page)
    await replyBox(page).fill('Check-in starts at 3 pm.')
    await sendButton(page).click()
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
    answer.now = replied('failed')
    await resendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(2)
    const [one, other] = sentBodies(backend)
    expect(other.text).toBe(one.text)
    expect(other.key).toMatch(UUID)
    expect(other.key).not.toBe(one.key)
    // Not taken this time: sent again, it keeps the new one.
    answer.now = replied('sent')
    await resendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(3)
    expect(sentBodies(backend)[2]).toEqual(other)
  })

  test('not the holder: the words back in the box, read-only under taken, the reply gone, and who has it said', async ({
    page,
    backend,
  }) => {
    const alexHas = { ...WORKBENCH_ROWS[0], assignee: ALEX, assigning: true, updated_at: workbenchMoment('14:50') }
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request) ? opened(alexHas, WORKBENCH_MESSAGES) : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    replying(backend, refusedAs(409, 'not_holder', alexHas))
    await openChat(page)
    await replyBox(page).fill('Let me check that for you.')
    await sendButton(page).click()

    await expect(chat(page).getByRole('alert')).toHaveText(TAKEN)
    await expect(replyBox(page)).toHaveValue('Let me check that for you.')
    await expect(replyBox(page)).toHaveAttribute('readonly', '')
    await expect(unsent(page)).toHaveCount(0)
    await expect(copyButton(page)).toBeVisible()
    await expect(sendButton(page)).toHaveCount(0)
    await expect(chat(page).getByText(OTHERS)).toHaveCount(0)
    // The summary given goes to the header and the list.
    await expect(handledBy(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
    await expect(rowOf(page, '+60100000101').locator('.wb-badge')).toHaveText(IN_EN.t_who.replace('{name}', 'alex'))
  })

  test('one’s own taken while writing: the box read-only under moved_off (CHAT-TASK-115), and editable again with the words when it is one’s own', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
    await openChat(page)
    await replyBox(page).fill('Half a reply')

    const alexHas = { ...WORKBENCH_ROWS[0], assignee: ALEX, assigning: true, updated_at: workbenchMoment('14:50') }
    answer.now = changed({ conversations: [alexHas] })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect(chat(page).getByRole('alert')).toHaveText(WORKBENCH_ASSIGN_TEXT.en.moved_off.replaceAll('{name}', 'alex'))
    await expect(chat(page).getByRole('alert')).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
    await expect(replyBox(page)).toHaveValue('Half a reply')
    await expect(replyBox(page)).toHaveAttribute('readonly', '')
    await expect(copyButton(page)).toBeVisible()
    await expect(chat(page).getByText(OTHERS)).toHaveCount(0)

    const back = { ...WORKBENCH_ROWS[0], updated_at: workbenchMoment('14:55') }
    answer.now = changed({ conversations: [back] })
    await nextAsk(page, backend)
    answer.now = changed()
    await expect(replyBox(page)).toHaveValue('Half a reply')
    await expect(replyBox(page)).not.toHaveAttribute('readonly')
    await expect(replyBox(page)).toBeEnabled()
    await expect(chat(page).getByRole('alert')).toHaveCount(0)
    await expect(chat(page).getByText(OTHERS)).toHaveCount(0)
  })

  test('the words and the replies are each conversation’s, kept going from one to another, and nowhere but memory', async ({
    page,
    backend,
  }) => {
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
    backend.on('GET', chatPath(103), () => opened(WORKBENCH_ROWS[2], [workbenchMessage(1)]))
    const slow = held()
    replying(backend, slow.reply)
    await openChat(page)
    await replyBox(page).fill('For the first one')
    await sendButton(page).click()
    await replyBox(page).fill('Still writing to the first')

    // Its answer comes while another chat is open.
    await rowOf(page, '+60100000103').click()
    await expect(heading(page)).toHaveText('+60100000103')
    await expect(replyBox(page)).toHaveValue('')
    await expect(unsent(page)).toHaveCount(0)
    await replyBox(page).fill('For the third one')
    await replyAnswered(page, () => slow.release(replied('failed')))

    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect(replyBox(page)).toHaveValue('Still writing to the first')
    await expect(unsent(page).locator('.wb-bubble')).toHaveText('For the first one')
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
    await expect(resendButton(page)).toBeEnabled()
    await rowOf(page, '+60100000103').click()
    await expect(replyBox(page)).toHaveValue('For the third one')

    const [{ key }] = sentBodies(backend)
    await nothingKept(page, [
      'For the first one',
      'Still writing',
      'For the third one',
      key,
      WORKBENCH_SESSION.csrf_token,
    ])
  })

  test('a reply answered 404 says the chat is no longer to be seen, its words kept read-only, and its row leaves the list', async ({
    page,
    backend,
  }) => {
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
    replying(backend, NOT_FOUND)
    await openChat(page)
    await replyBox(page).fill('Hello?')
    await sendButton(page).click()
    await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    // CHAT-TASK-128: the words back in the box, read-only, to be copied.
    await expect(replyBox(page)).toHaveValue('Hello?')
    await expect(replyBox(page)).toHaveAttribute('readonly', '')
    await expect(copyButton(page)).toBeVisible()
    await expect(sendButton(page)).toHaveCount(0)
    await expect(page.getByText('+60100000101', { exact: true })).toHaveCount(0)
  })

  test('a reply answered 401 goes to the sign-in, told the session has ended', async ({ page, backend }) => {
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
    replying(backend, SIGNED_OUT)
    await openChat(page)
    await replyBox(page).fill('Hello?')
    await sendButton(page).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(EN.expired)
  })

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('the box and the replies not sent fit across, open or closed, as the boards', async ({ page, backend }) => {
      const long = `${'w'.repeat(300)} ${'长'.repeat(200)}`
      backend.on('GET', chatPath(102), () => opened(WORKBENCH_ROWS[1], WORKBENCH_MESSAGES))
      backend.on('GET', chatPath(101), () => closingAt(WORKBENCH_ROWS[0], null))
      replying(backend, replied('unknown'), 102)

      const across = async () => {
        await fitsAcross(page)
        for (const part of [thread(page), chat(page).locator('.wb-composer')]) {
          expect(await part.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
        }
        const box = (await replyBox(page).boundingBox())!
        expect(box.x).toBeGreaterThanOrEqual(0)
        expect(box.x + box.width).toBeLessThanOrEqual(375)
      }

      await openChat(page, '+60100000102')
      await expect(noteOf(page)).toHaveText(IN_EN.take_wait)
      await replyBox(page).fill(long)
      await sendButton(page).click()
      await expect(reuseButton(page)).toBeVisible()
      await replyBox(page).fill(long)
      await across()
      expect(await missingPaths(page, 'chat-waiting-phone')).toEqual([])

      await backButton(page).click()
      await rowOf(page, '+60100000101').click()
      await expect(replyBox(page)).toBeDisabled()
      await expect(noteOf(page)).toHaveText(IN_EN.shut_sub)
      await across()
      expect(await missingPaths(page, 'chat-closed-phone')).toEqual([])
    })
  })
})

// -- what came of a reply (CHAT-TASK-110) -----------------------------------------

// The replies not sent the chat gives, following a reply's result, a colleague
// who got there first, and a session changed in another tab, held to the
// boards chat-unsent and chat-taken, the time moved by Playwright's clock.

const FOLLOW = 60_000
const NEW_TOKEN = 'made-up-csrf-token-again'
const CHECK_IN = 'Check-in starts at 3 pm.'

/** A first page whose replies not sent are `unsent`. */
function withUnsent(summary: WorkbenchSummary, unsent: WorkbenchUnsent[], messages = WORKBENCH_MESSAGES): Reply {
  return { status: 200, body: { ...workbenchDetail(summary, messages), unsent } }
}

/** Each reply sent so far, once, as the chat gives it: `status`, written at 3 pm. */
function givenBack(backend: FakeBackend, status: WorkbenchUnsent['status']): WorkbenchUnsent[] {
  const once = [...new Map(sentBodies(backend).map((body) => [body.key, body])).values()]
  return once.map((body, index) =>
    workbenchUnsent(800 + index, { idempotency_key: body.key, body: body.text, status, created_at: NOW }),
  )
}

/** The one signed in's reply as the chat has it once it went, at `time`. */
function echoOf(text: string, time = '15:00'): WorkbenchMessage {
  return workbenchMessage(600, {
    role: 'assistant',
    source: 'workbench',
    agent: { id: 7, name: USERNAME },
    body: text,
    created_at: workbenchMoment(time),
  })
}

function bubbles(page: Page): Promise<string[]> {
  return chat(page).locator('.wb-bubble').allTextContents()
}

/** Waits for `act` to bring a read of the chat with `background`, its answer reaching the page. */
async function readWhile(page: Page, act: () => Promise<void>, id = 101) {
  const response = page.waitForResponse(
    (each) => new URL(each.url()).pathname === chatPath(id) && inBackground(each.request()),
  )
  await act()
  await response
  await settle()
}

function sessionWith(fields: Partial<typeof WORKBENCH_SESSION>): Reply {
  return { status: 200, body: { ...WORKBENCH_SESSION, ...fields } }
}

/** What the page writes to the clipboard, kept in `window.copied`. */
async function recordClipboard(page: Page) {
  await page.addInitScript(() => {
    const copied: string[] = []
    Object.defineProperty(window, 'copied', { value: copied })
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: (text: string) => {
          copied.push(text)
          return Promise.resolve()
        },
      },
    })
  })
}

function copied(page: Page): Promise<string[]> {
  return page.evaluate(() => (window as unknown as { copied: string[] }).copied)
}

test.describe('what came of a reply', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  // The clock stands at 3 pm, and moves only when a test moves it.
  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
  })

  // -- the chat's replies not sent ---------------------------------------------------

  test('the chat’s replies not sent: each says so, its moment first, in its place, with its button; there on opening again', async ({
    page,
    backend,
  }) => {
    const given = [
      workbenchUnsent(1, { body: CHECK_IN, status: 'failed', created_at: workbenchMoment('14:20') }),
      workbenchUnsent(2, { body: 'We can hold your bags before that.', status: 'unknown', created_at: workbenchMoment('14:22') }),
      workbenchUnsent(3, { body: 'I’ll let the front desk know.', status: 'pending', created_at: workbenchMoment('14:23') }),
    ]
    backend.on('GET', chatPath(101), () => withUnsent(WORKBENCH_ROWS[0], given))
    await openChat(page)

    const bodies = WORKBENCH_MESSAGES.map((message) => message.body)
    const inPlace = [...bodies.slice(0, 4), given[0].body, bodies[4], given[1].body, given[2].body]
    await expect.poll(() => bubbles(page)).toEqual(inPlace)
    await expect(unsent(page)).toHaveCount(3)
    await expect(saidOf(page, 0)).toHaveText(`2:20 pm · ${IN_EN.failed}`)
    await expect(saidOf(page, 0)).toHaveCSS('color', rgb(LIGHT['--wb-error']))
    await expect(unsent(page).nth(0).locator('.wb-bubble')).toHaveCSS('border-top-color', rgb(LIGHT['--wb-error']))
    await expect(unsent(page).nth(0).getByRole('button')).toHaveText([IN_EN.resend])
    await expect(saidOf(page, 1)).toHaveText(`2:22 pm · ${IN_EN.maybe}`)
    await expect(saidOf(page, 1)).toHaveCSS('color', rgb(LIGHT['--wb-warn-text']))
    await expect(unsent(page).nth(1).getByRole('button')).toHaveText([IN_EN.reuse])
    await expect(unsent(page).nth(2).locator('.wb-said')).toHaveText(IN_EN.sending)
    await expect(unsent(page).nth(2).getByRole('button')).toHaveCount(0)
    for (const index of [0, 1, 2]) {
      await expect(unsent(page).nth(index).locator('.wb-bubble')).toHaveCSS('border-top-style', 'dashed')
    }
    expect(await missingPaths(page, 'chat-unsent')).toEqual([])

    // Copied to the box, the one that may have gone stays.
    await reuseButton(page).click()
    await expect(replyBox(page)).toHaveValue(given[1].body!)
    await expect(unsent(page)).toHaveCount(3)

    // The page opened again: they are there, from the chat; what was in the box is not.
    await page.reload()
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect.poll(() => bubbles(page)).toEqual(inPlace)
    await expect(unsent(page)).toHaveCount(3)
    await expect(replyBox(page)).toHaveValue('')
    expect(replyCalls(backend)).toHaveLength(0)
  })

  test('Send again on one the chat gives: its own words and key, and it goes once sent', async ({ page, backend }) => {
    const given = workbenchUnsent(1, { body: CHECK_IN, status: 'failed', created_at: workbenchMoment('14:20') })
    let latest = withUnsent(WORKBENCH_ROWS[0], [given])
    backend.on('GET', chatPath(101), (request) => (inBackground(request) ? latest : withUnsent(WORKBENCH_ROWS[0], [given])))
    replying(backend, replied('sent'))
    await openChat(page)
    latest = opened(WORKBENCH_ROWS[0], [...WORKBENCH_MESSAGES, echoOf(CHECK_IN)])
    await resendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(1)
    expect(sentBodies(backend)).toEqual([{ text: CHECK_IN, key: given.idempotency_key }])
    await expect(unsent(page)).toHaveCount(0)
    await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }])
    await settle()
    expect(await bubblesSaying(page, CHECK_IN)).toBe(1)
  })

  test('a reply the page holds and the chat gives shows once: as the chat says, but Sending while sent again', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    let unsentNow: WorkbenchUnsent[] = []
    let messages = WORKBENCH_MESSAGES
    backend.on('GET', chatPath(101), () => withUnsent(WORKBENCH_ROWS[0], unsentNow, messages))
    const reply = replying(backend, replied('failed'))
    await openChat(page)
    await replyBox(page).fill(CHECK_IN)
    await sendButton(page).click()
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
    const [{ key }] = sentBodies(backend)

    // The chat gives it too, by the backend's clock: one, at the chat's moment.
    unsentNow = [workbenchUnsent(9, { idempotency_key: key, body: CHECK_IN, status: 'failed', created_at: workbenchMoment('14:59') })]
    await readWhile(page, async () => {
      answer.now = changed({ conversations: [moved(WORKBENCH_ROWS[0], '14:59')] })
      await untilAsked(page, backend, 1)
      answer.now = changed()
    })
    await expect(unsent(page)).toHaveCount(1)
    await expect(saidOf(page)).toHaveText(`2:59 pm · ${IN_EN.failed}`)
    expect(await bubblesSaying(page, CHECK_IN)).toBe(1)

    // Sent again: a read meanwhile that still gives it Not sent leaves it Sending.
    const slow = held()
    reply.now = slow.reply
    await resendButton(page).click()
    await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)
    await readWhile(page, async () => {
      answer.now = changed({ conversations: [moved(WORKBENCH_ROWS[0], '15:00')] })
      await nextAsk(page, backend)
      answer.now = changed()
    })
    await expect(unsent(page)).toHaveCount(1)
    await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)

    // It went: once in the chat, and nothing held.
    unsentNow = []
    messages = [...WORKBENCH_MESSAGES, echoOf(CHECK_IN)]
    await replyAnswered(page, () => slow.release(replied('sent')))
    await expect.poll(() => bubblesSaying(page, CHECK_IN)).toBe(1)
    await expect(unsent(page)).toHaveCount(0)
    expect(sentBodies(backend)[1]).toEqual(sentBodies(backend)[0])
  })

  // -- following the result -------------------------------------------------------------

  const GIVEN: { status: WorkbenchUnsent['status']; said: string | null; button: string | null }[] = [
    { status: 'failed', said: `3:00 pm · ${IN_EN.failed}`, button: IN_EN.resend },
    { status: 'unknown', said: `3:00 pm · ${IN_EN.maybe}`, button: IN_EN.reuse },
    { status: 'pending', said: null, button: null },
  ]

  for (const { status, said, button } of GIVEN) {
    test(`no answer, then the chat gives it ${status}: read at once and after each answer to the changes, unasked`, async ({
      page,
      backend,
    }) => {
      let unsentNow: WorkbenchUnsent[] = []
      backend.on('GET', chatPath(101), (request) =>
        inBackground(request) ? withUnsent(WORKBENCH_ROWS[0], unsentNow) : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
      )
      replying(backend, { offline: true })
      await openChat(page)
      await replyBox(page).fill(CHECK_IN)
      await sendButton(page).click()
      await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)

      // Read at once, nothing pressed: not given yet, as it was.
      await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }])
      await settle()
      await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)

      // The changes tell nothing of it; the chat is read after their answer all the same.
      unsentNow = givenBack(backend, status)
      await readWhile(page, () => nextAsk(page, backend))
      expect(chatReads(backend, 101)).toEqual([{}, { background: '1' }, { background: '1' }])
      await expect(unsent(page)).toHaveCount(1)
      if (said === null) await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)
      else await expect(saidOf(page)).toHaveText(said)
      if (button === null) await expect(unsent(page).getByRole('button')).toHaveCount(0)
      else await expect(unsent(page).getByRole('button')).toHaveText([button])

      // Given, it is no longer followed; one given `pending` is read for still, its turning unknown not told.
      await nextAsk(page, backend)
      await settle()
      expect(chatReads(backend, 101)).toHaveLength(status === 'pending' ? 4 : 3)
      expect(replyCalls(backend)).toHaveLength(1)
    })
  }

  test('409 reply_pending: Sending, read at once; once the chat no longer gives it, it went and is let go', async ({
    page,
    backend,
  }) => {
    let pending = true
    let messages = WORKBENCH_MESSAGES
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request)
        ? withUnsent(WORKBENCH_ROWS[0], pending ? givenBack(backend, 'pending') : [], messages)
        : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    replying(backend, refusedAs(409, 'reply_pending'))
    await openChat(page)
    await replyBox(page).fill(CHECK_IN)
    await sendButton(page).click()
    await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)
    await expect(unsent(page).getByRole('button')).toHaveCount(0)
    await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }])
    await settle()
    await expect(unsent(page)).toHaveCount(1)
    await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)

    // It went: the chat has the message and no longer gives the reply.
    pending = false
    messages = [...WORKBENCH_MESSAGES, echoOf(CHECK_IN)]
    await readWhile(page, () => nextAsk(page, backend))
    await expect(unsent(page)).toHaveCount(0)
    expect(await bubblesSaying(page, CHECK_IN)).toBe(1)
    expect(replyCalls(backend)).toHaveLength(1)
  })

  test('409 reply_pending with no read since that gives it: a read begun after the answer without it lets it go', async ({
    page,
    backend,
  }) => {
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request)
        ? opened(WORKBENCH_ROWS[0], [...WORKBENCH_MESSAGES, echoOf(CHECK_IN)])
        : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    replying(backend, refusedAs(409, 'reply_pending'))
    await openChat(page)
    await replyBox(page).fill(CHECK_IN)
    await sendButton(page).click()
    await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }])
    await expect(unsent(page)).toHaveCount(0)
    await expect.poll(() => bubblesSaying(page, CHECK_IN)).toBe(1)
  })

  test('no answer, and the chat never gives it: read for a minute and no longer, then kept until Send again sends it', async ({
    page,
    backend,
  }) => {
    let latest = opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES)
    backend.on('GET', chatPath(101), (request) => (inBackground(request) ? latest : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES)))
    const reply = replying(backend, { offline: true })
    await openChat(page)
    await replyBox(page).fill(CHECK_IN)
    await sendButton(page).click()
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)
    await expect.poll(() => chatReads(backend, 101).length).toBe(2)
    await readWhile(page, () => nextAsk(page, backend))
    expect(chatReads(backend, 101)).toHaveLength(3)

    // The minute up, the answers to the changes read it no more.
    await page.clock.runFor(FOLLOW)
    await settle()
    const read = chatReads(backend, 101).length
    await nextAsk(page, backend)
    await nextAsk(page, backend)
    await settle()
    expect(chatReads(backend, 101)).toHaveLength(read)

    // Never said to be had: kept as it was, and Send again sends it under its key.
    await expect(unsent(page)).toHaveCount(1)
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)
    reply.now = replied('sent')
    latest = opened(WORKBENCH_ROWS[0], [...WORKBENCH_MESSAGES, echoOf(CHECK_IN)])
    await resendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(2)
    expect(sentBodies(backend)[1]).toEqual(sentBodies(backend)[0])
    await expect.poll(() => bubblesSaying(page, CHECK_IN)).toBe(1)
    await expect(unsent(page)).toHaveCount(0)
  })

  test('still Sending when the minute is up: no_answer, with Send again under its key', async ({ page, backend }) => {
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request)
        ? withUnsent(WORKBENCH_ROWS[0], givenBack(backend, 'pending'))
        : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    const reply = replying(backend, refusedAs(409, 'reply_pending'))
    await openChat(page)
    await replyBox(page).fill(CHECK_IN)
    await sendButton(page).click()
    await expect.poll(() => chatReads(backend, 101).length).toBe(2)
    await settle()
    await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)

    await page.clock.runFor(FOLLOW - 1)
    await settle()
    await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)
    await page.clock.runFor(1)
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)
    await expect(resendButton(page)).toBeEnabled()

    // Still given `pending`: read after each answer, and still not taken as on its way.
    await readWhile(page, () => nextAsk(page, backend))
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)

    reply.now = replied('sent')
    await resendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(2)
    expect(sentBodies(backend)[1]).toEqual(sentBodies(backend)[0])
  })

  // -- taken first ------------------------------------------------------------------------

  for (const code of ['not_holder', 'already_assigned']) {
    test(`409 ${code} naming who has it: the words and those written meanwhile, read-only, copied whole, gone with the chat`, async ({
      page,
      backend,
    }) => {
      await recordClipboard(page)
      const alexHas = { ...WORKBENCH_ROWS[0], assignee: ALEX, assigning: true, updated_at: workbenchMoment('14:50') }
      let theirs = false
      backend.on('GET', chatPath(101), () => opened(theirs ? alexHas : WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
      backend.on('GET', chatPath(103), () => opened(WORKBENCH_ROWS[2], [workbenchMessage(1)]))
      const slow = held()
      replying(backend, slow.reply)
      await openChat(page)
      await replyBox(page).fill('Let me check that for you.')
      await sendButton(page).click()
      await replyBox(page).fill('Written meanwhile')
      theirs = true
      await replyAnswered(page, () => slow.release(refusedAs(409, code, alexHas)))

      const all = 'Let me check that for you.\nWritten meanwhile'
      await expect(chat(page).getByRole('alert')).toHaveText(TAKEN)
      await expect(chat(page).getByRole('alert')).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
      await expect(replyBox(page)).toHaveValue(all)
      await expect(replyBox(page)).toHaveAttribute('readonly', '')
      await expect(unsent(page)).toHaveCount(0)
      expect(await bubblesSaying(page, 'Let me check that for you.')).toBe(0)
      await expect(handledBy(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
      await copyButton(page).click()
      await expect.poll(() => copied(page)).toEqual([all])
      expect(await missingPaths(page, 'chat-taken')).toEqual([])

      // Another chat, and back: the words are not kept.
      await rowOf(page, '+60100000103').click()
      await expect(heading(page)).toHaveText('+60100000103')
      await rowOf(page, '+60100000101').click()
      await expect(heading(page)).toHaveText('+60100000101')
      await expect(chat(page).getByText(OTHERS, { exact: true })).toBeVisible()
      await expect(replyBox(page)).toHaveCount(0)
      await expect(chat(page).getByRole('alert')).toHaveCount(0)
      expect(replyCalls(backend)).toHaveLength(1)
    })
  }

  test('taken on Send again: the reply stays, Not sent, its words not back; taken only with words written since', async ({
    page,
    backend,
  }) => {
    const alexHas = { ...WORKBENCH_ROWS[0], assignee: ALEX, assigning: true, updated_at: workbenchMoment('14:50') }
    let theirs = false
    backend.on('GET', chatPath(101), () => opened(theirs ? alexHas : WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
    backend.on('GET', chatPath(103), () => opened(WORKBENCH_ROWS[2], [workbenchMessage(1)]))
    const reply = replying(backend, { offline: true })
    await openChat(page)
    await replyBox(page).fill(CHECK_IN)
    await sendButton(page).click()
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.no_answer}`)

    const slow = held()
    reply.now = slow.reply
    await resendButton(page).click()
    await replyBox(page).fill('New words')
    theirs = true
    await replyAnswered(page, () => slow.release(refusedAs(409, 'not_holder', alexHas)))
    await expect(unsent(page)).toHaveCount(1)
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
    await expect(unsent(page).getByRole('button')).toHaveCount(0)
    await expect(chat(page).getByRole('alert')).toHaveText(TAKEN)
    await expect(replyBox(page)).toHaveValue('New words')
    await expect(replyBox(page)).toHaveAttribute('readonly', '')

    // Back from another chat, nothing written: only who has it, the reply still there.
    await rowOf(page, '+60100000103').click()
    await expect(heading(page)).toHaveText('+60100000103')
    await rowOf(page, '+60100000101').click()
    await expect(chat(page).getByText(OTHERS, { exact: true })).toBeVisible()
    await expect(replyBox(page)).toHaveCount(0)
    await expect(unsent(page)).toHaveCount(1)
    expect(replyCalls(backend)).toHaveLength(2)
  })

  const NAMELESS: { name: string; summary: WorkbenchSummary | null }[] = [
    { name: 'no summary', summary: null },
    {
      name: 'a summary naming no one',
      summary: { ...WORKBENCH_ROWS[0], assignee: { id: 8, name: null }, assigning: true, updated_at: workbenchMoment('14:50') },
    },
  ]

  for (const { name, summary } of NAMELESS) {
    test(`409 not_holder with ${name}: Not sent, and the chat read again`, async ({ page, backend }) => {
      replying(backend, refusedAs(409, 'not_holder', summary))
      await openChat(page)
      await replyBox(page).fill(CHECK_IN)
      await sendButton(page).click()
      await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
      await expect(unsent(page).locator('.wb-bubble')).toHaveText(CHECK_IN)
      await expect(chat(page).getByRole('alert')).toHaveCount(0)
      await expect(copyButton(page)).toHaveCount(0)
      await expect.poll(() => chatReads(backend, 101)).toContainEqual({ background: '1' })
    })
  }

  test('taken while the box is empty: only who has it', async ({ page, backend }) => {
    const answer = answering(backend)
    await openChat(page)
    const alexHas = { ...WORKBENCH_ROWS[0], assignee: ALEX, assigning: true, updated_at: workbenchMoment('14:50') }
    answer.now = changed({ conversations: [alexHas] })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect(chat(page).getByText(OTHERS, { exact: true })).toBeVisible()
    await expect(replyBox(page)).toHaveCount(0)
    await expect(chat(page).getByRole('alert')).toHaveCount(0)
  })

  // -- the session changed in another tab -------------------------------------------------

  test('403 csrf_failed, the same person: the chat and the words stay, Not sent, and Send again goes with the new token', async ({
    page,
    backend,
  }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => reading)
    backend.on('DELETE', SESSION, () => DONE)
    replying(backend, replied('sent'))
    await openChat(page)

    // Signed in again in another tab, as the same person.
    reading = sessionWith({ csrf_token: NEW_TOKEN })
    backend.csrfToken = NEW_TOKEN
    await replyBox(page).fill(CHECK_IN)
    await sendButton(page).click()
    await replyBox(page).fill('Still writing')
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
    expect(paths(backend)).toEqual([
      `GET ${SESSION}`,
      `GET ${chatPath(101)}`,
      `POST ${replyPath(101)}`,
      `GET ${SESSION}`,
      `GET ${chatPath(101)}`,
    ])
    expect(chatReads(backend, 101)).toEqual([{}, { background: '1' }])
    await expect(heading(page)).toHaveText('+60100000101')
    await expect(replyBox(page)).toHaveValue('Still writing')
    await expect(resendButton(page)).toBeEnabled()

    await resendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(2)
    const calls = replyCalls(backend)
    expect(calls[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(calls[1].headers['x-csrf-token']).toBe(NEW_TOKEN)
    expect(calls[1].body).toEqual(calls[0].body)
    await expect(unsent(page)).toHaveCount(0)
    await expect(replyBox(page)).toHaveValue('Still writing')

    // Signing out takes the new token too.
    await page.getByRole('button', { name: EN.out, exact: true }).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    const out = backend.calls.filter((call) => call.method === 'DELETE')
    expect(out.map((call) => call.headers['x-csrf-token'])).toEqual([NEW_TOKEN])
  })

  const SOMEONE_ELSE: { name: string; session: Reply; check: Reply | null }[] = [
    { name: 'another username', session: sessionWith({ username: 'alex', csrf_token: NEW_TOKEN }), check: null },
    { name: 'the same username, the chat not found', session: sessionWith({ csrf_token: NEW_TOKEN }), check: NOT_FOUND },
  ]

  for (const { name, session, check } of SOMEONE_ELSE) {
    test(`403 csrf_failed, ${name}: the page starts over, nothing of the one before left`, async ({ page, backend }) => {
      let reading: Reply = SIGNED_IN
      backend.on('GET', SESSION, () => reading)
      backend.on('GET', chatPath(101), (request) =>
        inBackground(request) && check !== null ? check : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
      )
      backend.on('GET', chatPath(103), () => opened(WORKBENCH_ROWS[2], [workbenchMessage(1)]))
      replying(backend)
      await openChat(page)
      await replyBox(page).fill('Half a thought')
      await rowOf(page, '+60100000103').click()
      await expect(heading(page)).toHaveText('+60100000103')
      await replyBox(page).fill('For the third one')
      await rowOf(page, '+60100000101').click()
      await expect(replyBox(page)).toHaveValue('Half a thought')

      reading = session
      backend.csrfToken = NEW_TOKEN
      await replyBox(page).fill('Words for the customer')
      await sendButton(page).click()

      // Read as on opening: the session again, then the list; no chat open, no words, no reply.
      const before = [`GET ${SESSION}`, `GET ${chatPath(101)}`, `GET ${chatPath(103)}`, `GET ${chatPath(101)}`]
      const checked = check === null ? [`GET ${SESSION}`] : [`GET ${SESSION}`, `GET ${chatPath(101)}`]
      await expect.poll(() => paths(backend)).toEqual([...before, `POST ${replyPath(101)}`, ...checked, `GET ${SESSION}`])
      await listed(page)
      await expect(chat(page)).toHaveCount(0)
      await expect(page.getByText(IN_EN.none_h, { exact: true })).toBeVisible()
      if (check === null) await expect(page.locator('.wb-home-bar .wb-user')).toHaveText('alex')
      await rowOf(page, '+60100000101').click()
      await expect(heading(page)).toHaveText('+60100000101')
      await expect(replyBox(page)).toHaveValue('')
      await expect(unsent(page)).toHaveCount(0)
      await expect(page.getByText('Words for the customer')).toHaveCount(0)
      await expect(page.getByText('Half a thought')).toHaveCount(0)
      await rowOf(page, '+60100000103').click()
      await expect(heading(page)).toHaveText('+60100000103')
      await expect(replyBox(page)).toHaveValue('')
      expect(replyCalls(backend)).toHaveLength(1)
    })
  }

  test('403 csrf_failed and the person not checked: Not sent, and Send again checks first, the old token not sent again', async ({
    page,
    backend,
  }) => {
    let reading: Reply = SIGNED_IN
    let check: Reply = UNREACHABLE
    backend.on('GET', SESSION, () => reading)
    backend.on('GET', chatPath(101), (request) => (inBackground(request) ? check : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES)))
    replying(backend, replied('sent'))
    await openChat(page)

    reading = sessionWith({ csrf_token: NEW_TOKEN })
    backend.csrfToken = NEW_TOKEN
    await replyBox(page).fill(CHECK_IN)
    await sendButton(page).click()
    await expect.poll(() => paths(backend)).toHaveLength(5)
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)

    // Not checked again: nothing sent.
    await resendButton(page).click()
    await expect.poll(() => paths(backend)).toHaveLength(7)
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
    expect(paths(backend).slice(5)).toEqual([`GET ${SESSION}`, `GET ${chatPath(101)}`])
    expect(replyCalls(backend)).toHaveLength(1)

    // Checked: sent, with the new token.
    check = opened(WORKBENCH_ROWS[0], [...WORKBENCH_MESSAGES, echoOf(CHECK_IN)])
    await resendButton(page).click()
    await expect.poll(() => replyCalls(backend).length).toBe(2)
    expect(paths(backend).slice(7, 10)).toEqual([`GET ${SESSION}`, `GET ${chatPath(101)}`, `POST ${replyPath(101)}`])
    expect(replyCalls(backend)[1].headers['x-csrf-token']).toBe(NEW_TOKEN)
    expect(sentBodies(backend)[1]).toEqual(sentBodies(backend)[0])
    await expect.poll(() => bubblesSaying(page, CHECK_IN)).toBe(1)
  })

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('the box taken and the chat’s replies not sent fit across', async ({ page, backend }) => {
      const long = `${'w'.repeat(300)} ${'长'.repeat(200)}`
      const alexHas = { ...WORKBENCH_ROWS[0], assignee: ALEX, assigning: true, updated_at: workbenchMoment('14:50') }
      let theirs = false
      const given = [workbenchUnsent(1, { body: long, status: 'failed' }), workbenchUnsent(2, { body: long, status: 'unknown' })]
      backend.on('GET', chatPath(101), () => withUnsent(theirs ? alexHas : WORKBENCH_ROWS[0], given))
      replying(backend, refusedAs(409, 'not_holder', alexHas))
      await openChat(page)
      await expect(unsent(page)).toHaveCount(2)
      theirs = true
      await replyBox(page).fill(long)
      await sendButton(page).click()
      await expect(chat(page).getByRole('alert')).toHaveText(TAKEN)
      await expect(replyBox(page)).toHaveValue(long)
      await expect(copyButton(page)).toBeVisible()

      await fitsAcross(page)
      for (const part of [thread(page), chat(page).locator('.wb-composer')]) {
        expect(await part.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
      }
      const box = (await replyBox(page).boundingBox())!
      expect(box.x).toBeGreaterThanOrEqual(0)
      expect(box.x + box.width).toBeLessThanOrEqual(375)
      const copy = (await copyButton(page).boundingBox())!
      expect(copy.x + copy.width).toBeLessThanOrEqual(375)
    })
  })
})

// -- handing back (CHAT-TASK-111) ---------------------------------------------------

// Handing the conversation back to the AI from the chat's header, held to the
// boards inbox-desktop, chat-phone, chat-phone-zh, chat-handing-back,
// chat-handed-back and chat-handback-failed, the time moved by Playwright's clock.

// +60100000101 with the AI, as the backend gives it once handed back.
const BACK_WITH_AI: WorkbenchSummary = {
  ...WORKBENCH_ROWS[0],
  state: 'ai',
  assignee: null,
  group: null,
  updated_at: workbenchMoment('15:01'),
}

function handbackPath(id: number): string {
  return `${chatPath(id)}/handback`
}

function handbackCalls(backend: FakeBackend, id = 101) {
  return backend.calls.filter((call) => call.method === 'POST' && call.path === handbackPath(id))
}

/** Handing back answered with what `now` is when each comes. */
function handingBack(backend: FakeBackend, first: Reply | Promise<Reply>, id = 101) {
  const answer = { now: first }
  backend.on('POST', handbackPath(id), () => answer.now)
  return answer
}

/** A 200 to handing back, as the backend gives it. */
function handedBack(summary: WorkbenchSummary | null = BACK_WITH_AI): Reply {
  return { status: 200, body: { summary } }
}

function handBackButton(page: Page, zh = false) {
  return chat(page).locator('.wb-chat-head').getByRole('button', { name: (zh ? IN_ZH : IN_EN).handback, exact: true })
}

function handingButton(page: Page, zh = false) {
  return chat(page).locator('.wb-chat-head').getByRole('button', { name: (zh ? IN_ZH : IN_EN).handing, exact: true })
}

/** The header's buttons, Back aside. */
function headButtons(page: Page) {
  return chat(page).locator('.wb-chat-head .wb-secondary')
}

function tagOfRow(page: Page, number = '+60100000101') {
  return rowOf(page, number).locator('.wb-badge-text')
}

/** What came of handing back: above the reply box, in its colour. */
async function saysHanded(page: Page, text: string, tone: string) {
  const alert = chat(page).locator('.wb-composer').getByRole('alert')
  await expect(alert).toHaveText(text)
  await expect(alert).toHaveCSS('background-color', rgb(LIGHT[tone]))
  const box = (await replyBox(page).boundingBox())!
  expect((await alert.boundingBox())!.y).toBeLessThan(box.y)
}

/** The button's words are all on one line, and all of them show. */
function oneLine(button: Locator): Promise<boolean> {
  return button.evaluate((element) => {
    const range = document.createRange()
    range.selectNodeContents(element)
    const tops = new Set([...range.getClientRects()].map((rect) => Math.round(rect.top)))
    return tops.size === 1 && element.scrollWidth <= element.clientWidth
  })
}

test.describe('handing back', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  // The clock stands at 3 pm, and moves only when a test moves it.
  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
  })

  test('who may hand back: the button in the header or not, by the summary, for an agent and for a supervisor', async ({
    page,
    backend,
  }) => {
    const mine = { ...WORKBENCH_ROWS[0], assigning: true }
    const waiting = { ...WORKBENCH_ROWS[1], assigning: true }
    const alexHas = { ...WORKBENCH_ROWS[3], assigning: true }
    // No one assigning on its channel: anyone hands back a round going on, a colleague's too.
    const roundOn = workbenchSummary(108, { state: 'human', assignee: ALEX, assigning: false })
    const cases: { summary: WorkbenchSummary; agent: boolean; supervisor: boolean }[] = [
      { summary: WORKBENCH_ROWS[2], agent: false, supervisor: false },
      { summary: waiting, agent: false, supervisor: true },
      { summary: mine, agent: true, supervisor: true },
      { summary: alexHas, agent: false, supervisor: true },
      { summary: roundOn, agent: true, supervisor: true },
    ]
    backend.on('GET', CONVERSATIONS, () => only(...cases.map((each) => each.summary)))
    for (const { summary } of cases) backend.on('GET', chatPath(summary.id), () => opened(summary, WORKBENCH_MESSAGES))

    for (const role of ['agent', 'supervisor'] as const) {
      backend.on('GET', SESSION, () => signedInAs(USERNAME, role))
      await page.goto('/workbench')
      await listed(page)
      for (const each of cases) {
        const number = `+${each.summary.customer_ref}`
        await rowOf(page, number).click()
        await expect(heading(page)).toHaveText(number)
        // Since CHAT-TASK-116 Transfer, for an agent's own, or Assign, for a supervisor, before it while assigning.
        const { assigning } = each.summary
        const mine = each.summary.assignee?.name === USERNAME
        const words = WORKBENCH_ASSIGN_TEXT.en
        const moving = !assigning ? [] : role === 'supervisor' ? [words.assign] : mine ? [words.transfer] : []
        if (each[role]) {
          await expect(headButtons(page)).toHaveText([...moving, IN_EN.handback])
          await expect(handBackButton(page)).toBeEnabled()
        } else {
          await expect(headButtons(page)).toHaveCount(0)
        }
      }
    }
    expect(handbackCalls(backend)).toHaveLength(0)
  })

  test('pressed, it hands back at once and once: off and Handing back meanwhile, whoever the changes say has it', async ({
    page,
    backend,
  }) => {
    const answer = answering(backend)
    const slow = held()
    handingBack(backend, slow.reply)
    await openChat(page)
    await expect(headButtons(page)).toHaveText([IN_EN.handback])
    await replyBox(page).fill('Half written')
    await handBackButton(page).dblclick()
    await expect(handingButton(page)).toBeDisabled()
    // Not asked again.
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await handingButton(page).click({ force: true })
    expect(await missingPaths(page, 'chat-handing-back')).toEqual([])

    // The changes say alex has it meanwhile: still Handing back, and off.
    const alexHas = { ...WORKBENCH_ROWS[0], assignee: ALEX, assigning: true, updated_at: workbenchMoment('15:00') }
    answer.now = changed({ conversations: [alexHas] })
    await untilAsked(page, backend, 1)
    answer.now = changed()
    await expect(handledBy(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
    await expect(headButtons(page)).toHaveText([IN_EN.handing])
    await expect(handingButton(page)).toBeDisabled()
    await settle()

    // Once, with no body and so no media type, and with the anti-forgery header.
    const calls = handbackCalls(backend)
    expect(calls).toHaveLength(1)
    expect(calls[0].body).toBeNull()
    expect(calls[0].headers['content-type']).toBeUndefined()
    expect(calls[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(calls[0].query).toEqual({})

    // Answered: by the latest summary, the answer's.
    const response = page.waitForResponse((each) => new URL(each.url()).pathname === handbackPath(101))
    slow.release(handedBack())
    await response
    await expect(handledBy(page)).toHaveText(IN_EN.s_ai)
    await expect(tagOfRow(page)).toHaveText(IN_EN.t_ai)
    await expect(headButtons(page)).toHaveCount(0)
    await saysHanded(page, IN_EN.given, '--wb-ok-bg')
    await expect(noteOf(page)).toHaveCount(0)
    await expect(replyBox(page)).toBeEnabled()
    await expect(replyBox(page)).toHaveValue('Half written')
    expect(await missingPaths(page, 'chat-handed-back')).toEqual([])
    await settle()
    expect(handbackCalls(backend)).toHaveLength(1)
  })

  const GIVEN_BACK: { name: string; reply: Reply }[] = [
    { name: '409 no_round', reply: refusedAs(409, 'no_round', BACK_WITH_AI) },
    { name: '409 no_round with no summary', reply: refusedAs(409, 'no_round') },
    { name: 'a 200 with no summary', reply: handedBack(null) },
  ]

  for (const { name, reply } of GIVEN_BACK) {
    test(`${name} is given back too: with AI until the changes give later, said until they name someone else`, async ({
      page,
      backend,
    }) => {
      const answer = answering(backend)
      handingBack(backend, reply)
      await openChat(page)
      await replyBox(page).fill('Half written')
      await handBackButton(page).click()
      await saysHanded(page, IN_EN.given, '--wb-ok-bg')
      await expect(handledBy(page)).toHaveText(IN_EN.s_ai)
      await expect(tagOfRow(page)).toHaveText(IN_EN.t_ai)
      await expect(headButtons(page)).toHaveCount(0)
      // Read again, the chat as it was before handing back: earlier, and not taken.
      await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }])
      await settle()
      await expect(handledBy(page)).toHaveText(IN_EN.s_ai)
      await expect(tagOfRow(page)).toHaveText(IN_EN.t_ai)

      // Later, still nobody's: still said.
      const nobody = { ...BACK_WITH_AI, updated_at: workbenchMoment('15:02') }
      answer.now = changed({ conversations: [nobody] })
      await untilAsked(page, backend, 1)
      answer.now = changed()
      await settle()
      await saysHanded(page, IN_EN.given, '--wb-ok-bg')

      // Then alex has it: no longer said, and the words are still there.
      const alexHas = { ...WORKBENCH_ROWS[0], assignee: ALEX, assigning: true, updated_at: workbenchMoment('15:03') }
      answer.now = changed({ conversations: [alexHas] })
      await nextAsk(page, backend)
      answer.now = changed()
      await expect(handledBy(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
      await expect(chat(page).getByText(IN_EN.given)).toHaveCount(0)
      await expect(replyBox(page)).toHaveValue('Half written')
      expect(handbackCalls(backend)).toHaveLength(1)
    })
  }

  const NOT_GIVEN: { name: string; reply: Reply }[] = [
    { name: '503', reply: UNREACHABLE },
    { name: 'no answer', reply: { offline: true } },
    { name: 'another 409', reply: refusedAs(409, 'not_assigning', WORKBENCH_ROWS[0]) },
  ]

  for (const { name, reply } of NOT_GIVEN) {
    test(`${name}: not given back, said in red, the words kept, and pressed again it is sent again`, async ({
      page,
      backend,
    }) => {
      const answer = handingBack(backend, reply)
      await openChat(page)
      await replyBox(page).fill('Half written')
      await handBackButton(page).click()
      await saysHanded(page, IN_EN.not_given, '--wb-err-bg')
      await expect(handledBy(page)).toHaveText(IN_EN.s_you)
      await expect(tagOfRow(page)).toHaveText(IN_EN.t_you)
      await expect(headButtons(page)).toHaveText([IN_EN.handback])
      await expect(handBackButton(page)).toBeEnabled()
      await expect(replyBox(page)).toHaveValue('Half written')
      expect(await missingPaths(page, 'chat-handback-failed')).toEqual([])

      answer.now = handedBack()
      await handBackButton(page).click()
      await saysHanded(page, IN_EN.given, '--wb-ok-bg')
      await expect(tagOfRow(page)).toHaveText(IN_EN.t_ai)
      await expect(replyBox(page)).toHaveValue('Half written')
      expect(handbackCalls(backend)).toHaveLength(2)
    })
  }

  test('what was said goes once a reply is sent, and with the chat; the words in the box stay', async ({
    page,
    backend,
  }) => {
    handingBack(backend, UNREACHABLE)
    replying(backend, replied('sent'))
    backend.on('GET', chatPath(103), () => opened(WORKBENCH_ROWS[2], WORKBENCH_MESSAGES))
    await openChat(page)
    await handBackButton(page).click()
    await saysHanded(page, IN_EN.not_given, '--wb-err-bg')
    await replyBox(page).fill('Half written')

    // Another chat, and back.
    await rowOf(page, '+60100000103').click()
    await expect(heading(page)).toHaveText('+60100000103')
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect(replyBox(page)).toHaveValue('Half written')
    await expect(chat(page).getByRole('alert')).toHaveCount(0)

    // A reply sent.
    await handBackButton(page).click()
    await saysHanded(page, IN_EN.not_given, '--wb-err-bg')
    await expect(replyBox(page)).toHaveValue('Half written')
    await sendButton(page).click()
    await expect(chat(page).getByRole('alert')).toHaveCount(0)
    await expect.poll(() => replyCalls(backend).length).toBe(1)
    expect(sentBodies(backend)[0].text).toBe('Half written')
    expect(handbackCalls(backend)).toHaveLength(2)
  })

  test('403 csrf_failed, the same person: not given back, and pressed again it goes with the new token', async ({
    page,
    backend,
  }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => reading)
    handingBack(backend, handedBack())
    await openChat(page)

    // Signed in again in another tab, as the same person.
    reading = sessionWith({ csrf_token: NEW_TOKEN })
    backend.csrfToken = NEW_TOKEN
    await replyBox(page).fill('Half written')
    await handBackButton(page).click()
    await saysHanded(page, IN_EN.not_given, '--wb-err-bg')
    expect(paths(backend)).toEqual([
      `GET ${SESSION}`,
      `GET ${chatPath(101)}`,
      `POST ${handbackPath(101)}`,
      `GET ${SESSION}`,
      `GET ${chatPath(101)}`,
    ])
    await expect(heading(page)).toHaveText('+60100000101')
    await expect(handBackButton(page)).toBeEnabled()
    await expect(replyBox(page)).toHaveValue('Half written')

    await handBackButton(page).click()
    await saysHanded(page, IN_EN.given, '--wb-ok-bg')
    const tokens = handbackCalls(backend).map((call) => call.headers['x-csrf-token'])
    expect(tokens).toEqual([WORKBENCH_SESSION.csrf_token, NEW_TOKEN])
    await expect(replyBox(page)).toHaveValue('Half written')
  })

  test('handing back answered 404 says the chat is no longer to be seen, and its row leaves the list', async ({
    page,
    backend,
  }) => {
    handingBack(backend, NOT_FOUND)
    await openChat(page)
    await handBackButton(page).click()
    await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    await expect(page.getByText('+60100000101', { exact: true })).toHaveCount(0)
  })

  test('handing back answered 401 goes to the sign-in, told the session has ended', async ({ page, backend }) => {
    handingBack(backend, SIGNED_OUT)
    await openChat(page)
    await handBackButton(page).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(EN.expired)
  })

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('the header fits across, its button on one line, in either language, handing back too, as the boards', async ({
      page,
      backend,
    }) => {
      const colleague = 'a-colleague-whose-username-goes-on-and-on-and-on'
      const hidden = `MY.${'0'.repeat(48)}`
      const long = workbenchSummary(108, { customer_ref: hidden, state: 'human', assignee: { id: 9, name: colleague } })
      backend.on('GET', CONVERSATIONS, () => only(long, ...WORKBENCH_ROWS))
      backend.on('GET', chatPath(108), () => opened(long, WORKBENCH_MESSAGES))
      const slow = held()
      handingBack(backend, slow.reply)
      await page.goto('/workbench')
      await listed(page)

      const across = async (button: Locator) => {
        await expect(button).toBeVisible()
        await fitsAcross(page)
        const head = chat(page).locator('.wb-chat-head')
        expect(await head.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
        const box = (await button.boundingBox())!
        expect(box.x).toBeGreaterThanOrEqual(0)
        expect(box.x + box.width).toBeLessThanOrEqual(375)
        expect(await oneLine(button)).toBe(true)
      }

      const switchTo = async (zh: boolean) => {
        await accountButton(page, USERNAME, !zh).click()
        await menuOf(page, !zh).getByRole('button', { name: zh ? '中文' : 'English', exact: true }).click()
        await menuOf(page, zh).getByRole('button', { name: (zh ? IN_ZH : IN_EN).close, exact: true }).click()
        await listed(page, zh)
      }

      for (const zh of [false, true]) {
        if (zh) await switchTo(true)
        for (const number of ['+60100000101', hidden]) {
          await rowOf(page, number).click()
          await expect(heading(page)).toHaveText(number)
          await across(handBackButton(page, zh))
          if (number === '+60100000101') expect(await missingPaths(page, zh ? 'chat-phone-zh' : 'chat-phone')).toEqual([])
          await backButton(page, zh).click()
        }
      }

      // Handing back, in Chinese; opened again in English, it still is.
      await rowOf(page, '+60100000101').click()
      await handBackButton(page, true).click()
      await across(handingButton(page, true))
      await backButton(page, true).click()
      await switchTo(false)
      await rowOf(page, '+60100000101').click()
      await across(handingButton(page))
      await expect(handingButton(page)).toBeDisabled()

      const response = page.waitForResponse((each) => new URL(each.url()).pathname === handbackPath(101))
      slow.release(handedBack())
      await response
      await expect(handledBy(page)).toHaveText(IN_EN.s_ai)
      await expect(headButtons(page)).toHaveCount(0)
      expect(handbackCalls(backend)).toHaveLength(1)
    })
  })
})

// -- sending a template (CHAT-TASK-112) ---------------------------------------------

// Choosing a template, filling in its blanks and sending it, from the reply box
// and from a reply not sent, held to the boards inbox-desktop, chat-phone,
// chat-closed, chat-closed-phone, template-desktop, template-phone and
// template-none, the time moved by Playwright's clock.

// The boards' two, and one with no blank.
const FOLLOW_UP: WorkbenchTemplate = {
  id: 31,
  name: 'follow_up',
  language: 'en',
  body: 'Hi, you asked us about {{1}}. Is there anything else you’d like to know? Just reply here and {{2}} will help.',
  slot_count: 2,
}
const ROOM_READY: WorkbenchTemplate = {
  id: 32,
  name: 'room_ready',
  language: 'en',
  body: 'Your room is ready, {{1}}.',
  slot_count: 1,
}
const SEE_YOU: WorkbenchTemplate = { id: 33, name: 'see_you', language: 'ms', body: 'See you soon!', slot_count: 0 }
const FOLLOWED_UP =
  'Hi, you asked us about airport pick-ups. Is there anything else you’d like to know? Just reply here and Mei Ling will help.'

interface TemplateBody {
  template_id: number
  params: string[]
  key: string
}

function templatesPath(id: number): string {
  return `${chatPath(id)}/templates`
}

function templatePath(id: number): string {
  return `${chatPath(id)}/template`
}

function templateReads(backend: FakeBackend, id = 101) {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === templatesPath(id))
}

function templateCalls(backend: FakeBackend, id = 101) {
  return backend.calls.filter((call) => call.method === 'POST' && call.path === templatePath(id))
}

function templateBodies(backend: FakeBackend, id = 101): TemplateBody[] {
  return templateCalls(backend, id).map((call) => call.body as TemplateBody)
}

function offered(...templates: WorkbenchTemplate[]): Reply {
  return { status: 200, body: { templates } }
}

/** The templates read answered with what `now` is when each read comes. */
function offering(backend: FakeBackend, first: Reply | Promise<Reply> = offered(FOLLOW_UP, ROOM_READY, SEE_YOU), id = 101) {
  const answer = { now: first }
  backend.on('GET', templatesPath(id), () => answer.now)
  return answer
}

/** A template sent answered with what `now` is when each comes. */
function sendingTemplates(backend: FakeBackend, first: Reply | Promise<Reply> = replied('sent'), id = 101) {
  const answer = { now: first }
  backend.on('POST', templatePath(id), () => answer.now)
  return answer
}

function picker(page: Page, zh = false) {
  return page.getByRole('dialog', { name: (zh ? IN_ZH : IN_EN).tpl_h, exact: true })
}

function templateButton(page: Page, zh = false) {
  return chat(page).getByRole('button', { name: (zh ? IN_ZH : IN_EN).use_tpl, exact: true })
}

function blank(page: Page, n: number, zh = false) {
  const words = zh ? IN_ZH : IN_EN
  return picker(page, zh).getByLabel(words.tpl_val.replace('{n}', String(n)), { exact: true })
}

function choice(page: Page, name: string) {
  return picker(page).getByRole('radio', { name })
}

function preview(page: Page) {
  return picker(page).locator('.wb-preview-bubble')
}

/** The preview as it is written, white space and all. */
function previewText(page: Page): Promise<string | null> {
  return preview(page).textContent()
}

function sendTemplateButton(page: Page, zh = false) {
  return picker(page, zh).getByRole('button', { name: (zh ? IN_ZH : IN_EN).tpl_send, exact: true })
}

function needs(page: Page) {
  return picker(page).getByText(IN_EN.tpl_need, { exact: true })
}

/** Use a template pressed on the chat open, and the templates read, the first one chosen. */
async function choose(page: Page, first = FOLLOW_UP) {
  await templateButton(page).click()
  await expect(picker(page)).toBeVisible()
  await expect(choice(page, first.name)).toBeChecked()
}

/** A first page of +60100000101 whose window has closed, with `unsent` its replies not sent. */
function closedWith(unsent: WorkbenchUnsent[], messages = WORKBENCH_MESSAGES): Reply {
  return { status: 200, body: { ...workbenchDetail(WORKBENCH_ROWS[0], messages), window_closes_at: null, unsent } }
}

test.describe('sending a template', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  // The clock stands at 3 pm, and moves only when a test moves it.
  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
  })

  test('Use a template: beside Send while the window is open, the main button once closed, only with the box', async ({
    page,
    backend,
  }) => {
    const alexHas = { ...WORKBENCH_ROWS[3], assigning: true }
    backend.on('GET', CONVERSATIONS, () => only(...WORKBENCH_ROWS.slice(0, 3), alexHas))
    backend.on('GET', chatPath(103), () => closingAt(WORKBENCH_ROWS[2], null))
    backend.on('GET', chatPath(104), () => opened(alexHas, WORKBENCH_MESSAGES))
    await openChat(page)
    const acts = chat(page).locator('.wb-compose-acts button')
    await expect(acts).toHaveText([IN_EN.use_tpl, IN_EN.send])
    await expect(templateButton(page)).toHaveClass('wb-secondary')
    await expect(templateButton(page)).toBeEnabled()

    await rowOf(page, '+60100000103').click()
    await expect(heading(page)).toHaveText('+60100000103')
    await expect(replyBox(page)).toBeDisabled()
    await expect(acts).toHaveText([IN_EN.use_tpl])
    await expect(templateButton(page)).toHaveClass('wb-send')
    expect(await missingPaths(page, 'chat-closed')).toEqual([])

    await rowOf(page, '+60100000104').click()
    await expect(heading(page)).toHaveText('+60100000104')
    await expect(noteOf(page)).toHaveText(OTHERS)
    await expect(templateButton(page)).toHaveCount(0)
    // Nothing read until it is pressed (D-29).
    expect(templateReads(backend)).toHaveLength(0)
    expect(templateReads(backend, 103)).toHaveLength(0)
  })

  test('choosing: the first to start with, a field for each blank kept by its place, the preview filled at once', async ({
    page,
    backend,
  }) => {
    offering(backend)
    await openChat(page)
    await choose(page)
    // Read as the person's own, in the middle of the page, the rest of it out of reach.
    expect(templateReads(backend).map((call) => call.query)).toEqual([{}])
    expect(await picker(page).evaluate((element) => element.matches(':modal'))).toBe(true)
    const box = (await picker(page).boundingBox())!
    const view = page.viewportSize()!
    expect(Math.abs(box.x + box.width / 2 - view.width / 2)).toBeLessThan(2)
    expect(Math.abs(box.y + box.height / 2 - view.height / 2)).toBeLessThan(2)

    await expect(picker(page).locator('.wb-choice-name')).toHaveText(['follow_up', 'room_ready', 'see_you'])
    await expect(picker(page).locator('.wb-choice-lang')).toHaveText(['en', 'en', 'ms'])
    await expect(picker(page).locator('input:not([type="radio"])')).toHaveCount(2)
    await expect(blank(page, 1)).toHaveValue('')
    await expect(blank(page, 2)).toHaveValue('')
    await expect.poll(() => previewText(page)).toBe(FOLLOW_UP.body)
    await expect(picker(page).getByText(IN_EN.tpl_pre, { exact: true })).toBeVisible()

    // Each run of white space inside a blank is one space, none around it.
    await blank(page, 1).fill('  airport \t   pick-ups \u0085')
    await blank(page, 2).fill('\u001fMei　\u001c Ling ')
    await expect.poll(() => previewText(page)).toBe(FOLLOWED_UP)
    const first = await blank(page, 1).inputValue()
    const second = await blank(page, 2).inputValue()
    expect(await missingPaths(page, 'template-desktop')).toEqual([])

    // Another template: what is written stays by its place.
    await choice(page, ROOM_READY.name).check()
    await expect(choice(page, FOLLOW_UP.name)).not.toBeChecked()
    await expect(picker(page).locator('input:not([type="radio"])')).toHaveCount(1)
    await expect(blank(page, 1)).toHaveValue(first)
    await expect.poll(() => previewText(page)).toBe('Your room is ready, airport pick-ups.')
    await choice(page, SEE_YOU.name).check()
    await expect(picker(page).locator('input:not([type="radio"])')).toHaveCount(0)
    await expect.poll(() => previewText(page)).toBe(SEE_YOU.body)
    await choice(page, FOLLOW_UP.name).check()
    await expect(blank(page, 1)).toHaveValue(first)
    await expect(blank(page, 2)).toHaveValue(second)
    await expect.poll(() => previewText(page)).toBe(FOLLOWED_UP)

    // A placeholder written in a blank is not filled in turn; a blank left empty shows as its placeholder.
    await blank(page, 1).fill('{{2}}')
    await blank(page, 2).fill('')
    const braces = FOLLOW_UP.body.replace('{{1}}', '{{2}}')
    await expect.poll(() => previewText(page)).toBe(braces)
    await blank(page, 2).fill('Mei Ling')
    await expect.poll(() => previewText(page)).toBe(braces.replace(/\{\{2\}\}(?= will)/, 'Mei Ling'))
    // Read once, however often another is chosen.
    expect(templateReads(backend)).toHaveLength(1)
    expect(templateCalls(backend)).toHaveLength(0)
  })

  test('a blank left empty is not sent and says so under it; a blank takes 1024 characters; past 4096 nothing goes', async ({
    page,
    backend,
  }) => {
    const longNote: WorkbenchTemplate = {
      id: 34,
      name: 'long_note',
      language: 'en',
      body: '{{1}} {{2}} {{3}} {{4}}',
      slot_count: 4,
    }
    offering(backend, offered(FOLLOW_UP, longNote))
    sendingTemplates(backend)
    await openChat(page)
    await choose(page)
    await blank(page, 1).fill('airport pick-ups')
    // Nothing but white space is empty.
    await blank(page, 2).fill(' \t\u0085\u001f ')
    await sendTemplateButton(page).click()
    await expect(needs(page)).toHaveCount(1)
    await expect(needs(page)).toHaveCSS('color', rgb(LIGHT['--wb-error']))
    await expect(blank(page, 2)).toHaveAttribute('aria-invalid', 'true')
    await expect(blank(page, 1)).toHaveAttribute('aria-invalid', 'false')
    await expect(blank(page, 2)).toBeFocused()
    const field = (await blank(page, 2).boundingBox())!
    const need = (await needs(page).boundingBox())!
    expect(need.y).toBeGreaterThanOrEqual(field.y + field.height)
    expect(Math.abs(need.x - field.x)).toBeLessThan(1)
    await expect(picker(page)).toBeVisible()
    await settle()
    expect(templateCalls(backend)).toHaveLength(0)
    await blank(page, 2).fill('Mei Ling')
    await expect(needs(page)).toHaveCount(0)

    // 1024 to a blank, counted in code points; the rest is not taken.
    await blank(page, 1).fill('x'.repeat(1025))
    await expect(blank(page, 1)).toHaveValue('x'.repeat(1024))
    const most = '😀'.repeat(1024)
    await blank(page, 1).fill(`${most}😀`)
    await expect(blank(page, 1)).toHaveValue(most)

    // Filled in, 4099: too long, and nothing goes.
    await choice(page, longNote.name).check()
    for (const n of [2, 3, 4]) await blank(page, n).fill(most)
    await expect(picker(page).getByRole('alert')).toHaveText(IN_EN.too_long)
    await expect(picker(page).getByRole('alert')).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
    await expect(sendTemplateButton(page)).toHaveAttribute('aria-disabled', 'true')
    await sendTemplateButton(page).click({ force: true })
    await settle()
    expect(templateCalls(backend)).toHaveLength(0)
    await expect(picker(page)).toBeVisible()

    // 4096 go, whole.
    const less = '😀'.repeat(1021)
    await blank(page, 4).fill(less)
    await expect(picker(page).getByRole('alert')).toHaveCount(0)
    await sendTemplateButton(page).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect.poll(() => templateCalls(backend).length).toBe(1)
    expect(templateBodies(backend)[0]).toEqual({
      template_id: longNote.id,
      params: [most, most, most, less],
      key: expect.stringMatching(UUID),
    })
  })

  test('while read a skeleton; not read, bad_sub and Try again; none, as the board; Esc, the cross, Close and Cancel close it', async ({
    page,
    backend,
  }) => {
    const slow = held()
    const answer = offering(backend, slow.reply)
    await openChat(page)
    await templateButton(page).click()
    await expect(picker(page)).toBeVisible()
    await expect(picker(page).locator('[aria-busy="true"] .wb-bone')).toHaveCount(3)
    const response = page.waitForResponse((each) => new URL(each.url()).pathname === templatesPath(101))
    slow.release(UNREACHABLE)
    await response
    await expect(picker(page).getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(picker(page).locator('.wb-bone')).toHaveCount(0)

    answer.now = offered()
    await picker(page).getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(picker(page).getByRole('heading', { name: IN_EN.tpl_none, exact: true })).toBeVisible()
    await expect(picker(page).getByText(IN_EN.tpl_none_sub, { exact: true })).toBeVisible()
    await expect(picker(page).getByRole('radio')).toHaveCount(0)
    await expect(sendTemplateButton(page)).toHaveCount(0)
    expect(await missingPaths(page, 'template-none')).toEqual([])
    expect(templateReads(backend)).toHaveLength(2)

    // Close, under the words: gone, and the focus back on the button.
    await picker(page).locator('.wb-ends').getByRole('button', { name: IN_EN.close, exact: true }).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(templateButton(page)).toBeFocused()

    // Read again every time it opens.
    answer.now = offered(FOLLOW_UP)
    await choose(page)
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(templateButton(page)).toBeFocused()
    await choose(page)
    await picker(page).locator('.wb-sheet-head').getByRole('button', { name: IN_EN.close, exact: true }).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await choose(page)
    await picker(page).getByRole('button', { name: EN.cancel, exact: true }).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(templateButton(page)).toBeFocused()
    expect(templateReads(backend)).toHaveLength(5)
    expect(templateCalls(backend)).toHaveLength(0)
  })

  test('sent, the window open or closed: the template, its blanks and a key, as JSON with the header, and shown filled in', async ({
    page,
    backend,
  }) => {
    backend.on('GET', chatPath(101), (request) =>
      inBackground(request)
        ? opened(WORKBENCH_ROWS[0], [...WORKBENCH_MESSAGES, echoOf(FOLLOWED_UP)])
        : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
    )
    backend.on('GET', chatPath(103), () => closingAt(WORKBENCH_ROWS[2], null))
    offering(backend)
    offering(backend, offered(SEE_YOU, FOLLOW_UP), 103)
    const slow = held()
    sendingTemplates(backend, slow.reply)
    sendingTemplates(backend, replied('sent'), 103)
    await openChat(page)
    await replyBox(page).fill('Half written')
    await choose(page)
    await blank(page, 1).fill('  airport \t  pick-ups ')
    await blank(page, 2).fill('Mei\u001f\u0085Ling')
    await sendTemplateButton(page).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(unsent(page)).toHaveCount(1)
    await expect(unsent(page).locator('.wb-bubble')).toHaveText(FOLLOWED_UP)
    await expect(unsent(page).locator('.wb-said')).toHaveText(IN_EN.sending)
    await expect(replyBox(page)).toHaveValue('Half written')

    // One at a time: meanwhile nothing more goes.
    await choose(page)
    await choice(page, SEE_YOU.name).check()
    await expect(sendTemplateButton(page)).toHaveAttribute('aria-disabled', 'true')
    await sendTemplateButton(page).click({ force: true })
    await page.keyboard.press('Escape')
    await expect(sendButton(page)).toBeDisabled()
    await settle()
    const calls = templateCalls(backend)
    expect(calls).toHaveLength(1)
    expect(calls[0].body).toEqual({
      template_id: FOLLOW_UP.id,
      params: ['airport pick-ups', 'Mei Ling'],
      key: expect.stringMatching(UUID),
    })
    expect(calls[0].headers['content-type']).toBe('application/json')
    expect(calls[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(calls[0].query).toEqual({})
    expect(replyCalls(backend)).toHaveLength(0)

    // Sent: once the chat is read again it has it, one message.
    slow.release(replied('sent'))
    await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }])
    await settle()
    await expect(unsent(page)).toHaveCount(0)
    expect(await bubblesSaying(page, FOLLOWED_UP)).toBe(1)
    await expect(replyBox(page)).toHaveValue('Half written')

    // The window closed: the same, with no blank.
    await rowOf(page, '+60100000103').click()
    await expect(heading(page)).toHaveText('+60100000103')
    await expect(replyBox(page)).toBeDisabled()
    await choose(page, SEE_YOU)
    await expect(picker(page).locator('.wb-blanks')).toHaveCount(0)
    await expect.poll(() => previewText(page)).toBe(SEE_YOU.body)
    await sendTemplateButton(page).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect.poll(() => templateCalls(backend, 103).length).toBe(1)
    const [closed] = templateBodies(backend, 103)
    expect(closed).toEqual({ template_id: SEE_YOU.id, params: [], key: expect.stringMatching(UUID) })
    expect(closed.key).not.toBe(templateBodies(backend)[0].key)
    expect(replyCalls(backend, 103)).toHaveLength(0)
  })

  test('no answer: Send again sends the same template, blanks and key, though the chat has since given it as failed', async ({
    page,
    backend,
  }) => {
    // The window closed, and the template, once sent, given back as failed.
    backend.on('GET', chatPath(101), (request) =>
      closedWith(
        inBackground(request)
          ? templateBodies(backend)
              .slice(0, 1)
              .map((body) =>
                workbenchUnsent(900, { idempotency_key: body.key, body: FOLLOWED_UP, status: 'failed', created_at: NOW }),
              )
          : [],
      ),
    )
    offering(backend)
    const answer = sendingTemplates(backend, { offline: true })
    await openChat(page)
    await expect(replyBox(page)).toBeDisabled()
    await choose(page)
    await blank(page, 1).fill('airport pick-ups')
    await blank(page, 2).fill('Mei Ling')
    await sendTemplateButton(page).click()
    // Read at once after no answer (CHAT-TASK-110), which gives it as failed.
    await expect.poll(() => chatReads(backend, 101).length).toBe(2)
    await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
    await expect(unsent(page).locator('.wb-bubble')).toHaveText(FOLLOWED_UP)

    // Sent again, no answer again; then sent.
    await resendButton(page).click()
    await expect.poll(() => templateCalls(backend).length).toBe(2)
    await expect(resendButton(page)).toBeEnabled()
    answer.now = replied('sent')
    await resendButton(page).click()
    await expect.poll(() => templateCalls(backend).length).toBe(3)
    const [first, ...again] = templateBodies(backend)
    expect(first).toEqual({ template_id: FOLLOW_UP.id, params: ['airport pick-ups', 'Mei Ling'], key: expect.stringMatching(UUID) })
    for (const each of again) expect(each).toEqual(first)
    // Never chosen anew.
    expect(templateReads(backend)).toHaveLength(1)
    await expect(page.getByRole('dialog')).toHaveCount(0)
    expect(replyCalls(backend)).toHaveLength(0)
  })

  for (const code of ['template_not_available', 'template_params_invalid']) {
    test(`409 ${code}: Not sent, nothing in the box, and Send again chooses a template anew, under the same key`, async ({
      page,
      backend,
    }) => {
      backend.on('GET', chatPath(101), (request) =>
        inBackground(request)
          ? opened(WORKBENCH_ROWS[0], [...WORKBENCH_MESSAGES, echoOf(SEE_YOU.body)])
          : opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES),
      )
      offering(backend)
      const answer = sendingTemplates(backend, refusedAs(409, code, WORKBENCH_ROWS[0]))
      await openChat(page)
      await replyBox(page).fill('Half written')
      await choose(page)
      await blank(page, 1).fill('airport pick-ups')
      await blank(page, 2).fill('Mei Ling')
      await sendTemplateButton(page).click()
      await expect(saidOf(page)).toHaveText(`3:00 pm · ${IN_EN.failed}`)
      await expect(unsent(page).locator('.wb-bubble')).toHaveText(FOLLOWED_UP)
      await expect(replyBox(page)).toHaveValue('Half written')
      await expect(page.getByRole('dialog')).toHaveCount(0)
      await settle()
      expect(templateCalls(backend)).toHaveLength(1)

      answer.now = replied('sent')
      await resendButton(page).click()
      await expect(choice(page, FOLLOW_UP.name)).toBeChecked()
      expect(templateCalls(backend)).toHaveLength(1)
      await choice(page, SEE_YOU.name).check()
      await sendTemplateButton(page).click()
      await expect.poll(() => templateCalls(backend).length).toBe(2)
      const [first, again] = templateBodies(backend)
      expect(again).toEqual({ template_id: SEE_YOU.id, params: [], key: first.key })
      // In its place: one left once sent.
      await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }])
      await settle()
      await expect(unsent(page)).toHaveCount(0)
      expect(await bubblesSaying(page, SEE_YOU.body)).toBe(1)
      expect(await bubblesSaying(page, FOLLOWED_UP)).toBe(0)
      await expect(replyBox(page)).toHaveValue('Half written')
      expect(replyCalls(backend)).toHaveLength(0)
    })
  }

  test('closed, a reply in words not sent has Send again, which sends a template under its key; sent, only it is left', async ({
    page,
    backend,
  }) => {
    const given = workbenchUnsent(1, { body: CHECK_IN, status: 'failed', created_at: workbenchMoment('14:20') })
    let latest = closedWith([given])
    backend.on('GET', chatPath(101), (request) => (inBackground(request) ? latest : closedWith([given])))
    offering(backend)
    sendingTemplates(backend, replied('sent'))
    await openChat(page)
    await expect(replyBox(page)).toBeDisabled()
    await expect(saidOf(page)).toHaveText(`2:20 pm · ${IN_EN.failed}`)
    await expect(unsent(page).getByRole('button')).toHaveText([IN_EN.resend])

    latest = closedWith([], [...WORKBENCH_MESSAGES, echoOf(FOLLOWED_UP)])
    await resendButton(page).click()
    await expect(picker(page)).toBeVisible()
    await expect(choice(page, FOLLOW_UP.name)).toBeChecked()
    await blank(page, 1).fill('airport pick-ups')
    await blank(page, 2).fill('Mei Ling')
    await sendTemplateButton(page).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect.poll(() => templateCalls(backend).length).toBe(1)
    expect(templateBodies(backend)).toEqual([
      { template_id: FOLLOW_UP.id, params: ['airport pick-ups', 'Mei Ling'], key: given.idempotency_key },
    ])
    expect(replyCalls(backend)).toHaveLength(0)
    await expect.poll(() => chatReads(backend, 101)).toEqual([{}, { background: '1' }])
    await settle()
    await expect(unsent(page)).toHaveCount(0)
    expect(await bubblesSaying(page, FOLLOWED_UP)).toBe(1)
    expect(await bubblesSaying(page, CHECK_IN)).toBe(0)
  })

  test('the templates answered 404 say the chat is no longer to be seen, and its row leaves the list', async ({
    page,
    backend,
  }) => {
    offering(backend, NOT_FOUND)
    await openChat(page)
    await templateButton(page).click()
    await expect(chat(page).getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(page.getByText('+60100000101', { exact: true })).toHaveCount(0)
  })

  test('the templates answered 401 go to the sign-in, told the session has ended', async ({ page, backend }) => {
    offering(backend, SIGNED_OUT)
    await openChat(page)
    await templateButton(page).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(EN.expired)
    await expect(page.getByRole('dialog')).toHaveCount(0)
  })

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('the dialog against the bottom and the reply box fit across, the buttons on one line, in either language', async ({
      page,
      backend,
    }) => {
      const long = `${'w'.repeat(300)} ${'长'.repeat(200)}`
      const wordy = { ...FOLLOW_UP, name: `a_template_whose_name_goes_${'on_and_'.repeat(12)}on` }
      backend.on('GET', chatPath(103), () => closingAt(WORKBENCH_ROWS[2], null))
      for (const id of [101, 103]) offering(backend, offered(wordy, ROOM_READY, SEE_YOU), id)
      await page.goto('/workbench')
      await listed(page)

      const switchTo = async (zh: boolean) => {
        await accountButton(page, USERNAME, !zh).click()
        await menuOf(page, !zh).getByRole('button', { name: zh ? '中文' : 'English', exact: true }).click()
        await menuOf(page, zh).getByRole('button', { name: (zh ? IN_ZH : IN_EN).close, exact: true }).click()
        await listed(page, zh)
      }

      const fits = async (part: Locator) => {
        expect(await part.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
        const box = (await part.boundingBox())!
        expect(box.x).toBeGreaterThanOrEqual(0)
        expect(box.x + box.width).toBeLessThanOrEqual(375)
      }

      const across = async (zh: boolean, closed: boolean) => {
        const words = zh ? IN_ZH : IN_EN
        const look = zh ? ZH : EN
        await fitsAcross(page)
        await fits(chat(page).locator('.wb-composer'))
        const acts = chat(page).locator('.wb-compose-acts button')
        await expect(acts).toHaveText(closed ? [words.use_tpl] : [words.use_tpl, words.send])
        for (const button of await acts.all()) {
          await fits(button)
          expect(await oneLine(button)).toBe(true)
        }
        if (closed && !zh) expect(await missingPaths(page, 'chat-closed-phone')).toEqual([])

        await templateButton(page, zh).click()
        const dialog = picker(page, zh)
        await expect(dialog.getByRole('radio').first()).toBeChecked()
        await blank(page, 1, zh).fill(long)
        await dialog.getByRole('button', { name: words.tpl_send, exact: true }).click()
        await expect(dialog.getByText(words.tpl_need, { exact: true })).toBeVisible()
        await fitsAcross(page)
        await fits(dialog)
        const box = (await dialog.boundingBox())!
        expect(Math.abs(box.y + box.height - 812)).toBeLessThan(1)
        for (const name of [words.tpl_send, look.cancel]) {
          const button = dialog.getByRole('button', { name, exact: true })
          await fits(button)
          expect(await oneLine(button)).toBe(true)
        }
        if (closed && !zh) expect(await missingPaths(page, 'template-phone')).toEqual([])
        await page.keyboard.press('Escape')
        await expect(page.getByRole('dialog')).toHaveCount(0)
      }

      for (const zh of [false, true]) {
        if (zh) await switchTo(true)
        for (const number of ['+60100000101', '+60100000103']) {
          await rowOf(page, number).click()
          await expect(heading(page)).toHaveText(number)
          await across(zh, number === '+60100000103')
          await backButton(page, zh).click()
        }
      }
      expect(templateCalls(backend)).toHaveLength(0)
      expect(templateCalls(backend, 103)).toHaveLength(0)
    })
  })
})

// -- the browser's back (CHAT-TASK-174) ---------------------------------------------

/** Whether the browser is on the entry of the history the page adds while something covers the list. */
function onOwnEntry(page: Page): Promise<boolean | 'moving'> {
  return page
    .evaluate(() => JSON.stringify(window.history.state ?? null).includes('workbenchCovered'))
    .catch(() => 'moving' as const)
}

function historyLength(page: Page): Promise<number> {
  return page.evaluate(() => window.history.length)
}

/** The browser's back, once more: out of the workbench, to the blank page the test started on. */
async function leaves(page: Page) {
  await page.goBack()
  await expect(page).toHaveURL('about:blank')
}

test.describe('the browser’s back on a 375-pixel phone', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur', viewport: { width: 375, height: 812 } })

  test.beforeEach(({ backend }) => {
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES))
    backend.on('GET', chatPath(103), () => opened(WORKBENCH_ROWS[2], WORKBENCH_MESSAGES))
  })

  test('back from a chat goes to the list, the focus on its row, the words kept; once more it leaves', async ({
    page,
  }) => {
    await page.clock.setFixedTime(new Date(NOW))
    await page.goto('/workbench')
    await listed(page)
    const length = await historyLength(page)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await replyBox(page).fill('Half a thought')

    await page.goBack()
    await expect(chat(page)).toHaveCount(0)
    await expect(rowOf(page, '+60100000101')).toBeFocused()
    await expect(page).toHaveURL(/\/workbench$/)

    await rowOf(page, '+60100000103').click()
    await expect(heading(page)).toHaveText('+60100000103')
    await page.goBack()
    await expect(chat(page)).toHaveCount(0)
    await expect(rowOf(page, '+60100000103')).toBeFocused()

    await rowOf(page, '+60100000101').click()
    await expect(replyBox(page)).toHaveValue('Half a thought')
    await page.goBack()
    await expect(chat(page)).toHaveCount(0)
    await expect(rowOf(page, '+60100000101')).toBeFocused()
    // One entry of its own at most, at the same address.
    expect(await historyLength(page)).toBe(length + 1)
    await expect(page).toHaveURL(/\/workbench$/)
    await leaves(page)
  })

  for (const how of ['the page’s back', 'the window widened', 'a refresh', 'back, then forward'] as const) {
    test(`after ${how}, the entry is gone: one back leaves`, async ({ page }) => {
      await page.goto('/workbench')
      await listed(page)
      await rowOf(page, '+60100000101').click()
      await expect(heading(page)).toHaveText('+60100000101')
      await expect.poll(() => onOwnEntry(page)).toBe(true)

      if (how === 'the page’s back') {
        await backButton(page).click()
        await expect(rowOf(page, '+60100000101')).toBeFocused()
      } else if (how === 'the window widened') {
        await page.setViewportSize({ width: 1280, height: 812 })
      } else if (how === 'a refresh') {
        await page.reload()
      } else {
        await page.goBack()
        await expect(chat(page)).toHaveCount(0)
        await page.goForward()
      }
      await expect.poll(() => onOwnEntry(page)).toBe(false)
      await listed(page)
      if (how === 'the window widened') {
        // Still open, beside the list.
        await expect(heading(page)).toHaveText('+60100000101')
      } else {
        await expect(chat(page)).toHaveCount(0)
      }
      await leaves(page)
    })
  }

  test('from 1000 pixels a chat opened adds no entry to the history', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 812 })
    await page.goto('/workbench')
    await listed(page)
    const length = await historyLength(page)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await rowOf(page, '+60100000103').click()
    await expect(heading(page)).toHaveText('+60100000103')
    await settle()
    expect(await historyLength(page)).toBe(length)
    expect(await onOwnEntry(page)).toBe(false)
    await leaves(page)
  })

  test('the page’s back and another chat opened at once: it stays open, and the browser’s back closes it', async ({
    page,
  }) => {
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect.poll(() => onOwnEntry(page)).toBe(true)

    // The other opened as the entry is taken off, its popstate still to come.
    await page.evaluate((number) => {
      const back = window.history.back.bind(window.history)
      window.history.back = () => {
        window.history.back = back
        back()
        const row = Array.from(document.querySelectorAll('.wb-list li')).find((each) => each.textContent?.includes(number))
        row!.querySelector('button')!.click()
        ;(window as unknown as { raced?: boolean }).raced = true
      }
    }, '+60100000103')
    await backButton(page).click()
    await expect.poll(() => page.evaluate(() => (window as unknown as { raced?: boolean }).raced === true)).toBe(true)
    await expect(heading(page)).toHaveText('+60100000103')
    await settle()
    await expect(heading(page)).toHaveText('+60100000103')
    await expect.poll(() => onOwnEntry(page)).toBe(true)

    await page.goBack()
    await expect(chat(page)).toHaveCount(0)
    await expect(rowOf(page, '+60100000103')).toBeFocused()
    await leaves(page)
  })

  test('the changes answered 401 with a chat open: at the sign-in, one back leaves', async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    const answer = answering(backend)
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect.poll(() => onOwnEntry(page)).toBe(true)

    answer.now = SIGNED_OUT
    await nextAsk(page, backend)
    await expect(page.getByRole('heading', { name: EN.in_h, exact: true })).toBeVisible()
    await expect.poll(() => onOwnEntry(page)).toBe(false)
    await expect(page.getByRole('heading', { name: EN.in_h, exact: true })).toBeVisible()
    await leaves(page)
  })
})
