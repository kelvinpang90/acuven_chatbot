import { readFileSync } from 'node:fs'
import type { Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import { WORKBENCH_SESSION } from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// The signed-in header of the inbox, the account menu below 1000 pixels and the
// notices as a band under the header (CHAT-TASK-105), held to the boards
// inbox-phone, inbox-phone-menu and inbox-lost, and the words to COPY-INBOX.md.

const SESSION = '/api/workbench/session'
const PASSWORD = '/api/workbench/password'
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

function paths(backend: FakeBackend): string[] {
  return backend.calls.map((call) => `${call.method} ${call.path}`)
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
    await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()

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

    await expect(page.getByRole('heading', { name: ZH.home_h })).toBeVisible()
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
  await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()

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
      await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()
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

    await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()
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
    await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()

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
  await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()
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
  await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()
  await expect(page.getByText(other.username, { exact: true })).toBeVisible()
  await isStrip(page, EN.other_tab, '--wb-warn-bg')
  expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${PASSWORD}`, `GET ${SESSION}`])
})
