import { readFileSync } from 'node:fs'
import type { Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../src/i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import { WORKBENCH_SETTINGS_TEXT } from '../src/i18n/workbenchSettings'
import type { WorkbenchGroup } from '../src/workbenchApi'
import {
  WORKBENCH_GROUPS,
  WORKBENCH_LIST,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  workbenchChanges,
  workbenchDetail,
  workbenchGroup,
  workbenchGroupMember,
  workbenchMessage,
  workbenchMoment,
  workbenchNotice,
} from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// The supervisor's settings (CHAT-TASK-120): the words, held to
// COPY-SETTINGS.md; the way in, on a supervisor's header and account menu only;
// the inbox kept as it was underneath; the groups read and listed, held to the
// boards groups-desktop, groups-desktop-zh, groups-phone, settings-menu-phone,
// settings-loading and settings-load-failed. The time moves only when a test
// moves it, by Playwright's clock.

const SESSION = '/api/workbench/session'
const CONVERSATIONS = '/api/workbench/conversations'
const CHANGES = '/api/workbench/changes'
const GROUPS = '/api/workbench/groups'
const NOTICES = '/api/workbench/notices'
const EN = WORKBENCH_TEXT.en
const ZH = WORKBENCH_TEXT.zh
const IN_EN = WORKBENCH_INBOX_TEXT.en
const IN_ZH = WORKBENCH_INBOX_TEXT.zh
const AS_EN = WORKBENCH_ASSIGN_TEXT.en
const SET_EN = WORKBENCH_SETTINGS_TEXT.en
const SET_ZH = WORKBENCH_SETTINGS_TEXT.zh

const NOW = workbenchMoment('15:00')
const ANSWER_WAIT = 15_000
const LONG = 'w'.repeat(32)

const AGENT: Reply = { status: 200, body: WORKBENCH_SESSION }
const UNREACHABLE: Reply = { status: 503, body: { detail: 'database_unreachable' } }

function signedIn(role: 'agent' | 'supervisor', username = WORKBENCH_SESSION.username): Reply {
  return { status: 200, body: { ...WORKBENCH_SESSION, username, role } }
}

const SUPERVISOR = signedIn('supervisor')

function groupsOf(groups: WorkbenchGroup[] = WORKBENCH_GROUPS): Reply {
  return { status: 200, body: { groups } }
}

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

/** The table in COPY-SETTINGS.md, by language. */
function copyTable(): { en: Record<string, string>; zh: Record<string, string> } {
  const en: Record<string, string> = {}
  const zh: Record<string, string> = {}
  for (const line of repo('docs/design/workbench/COPY-SETTINGS.md').split(/\r?\n/)) {
    const key = /^\|\s*`(\w+)`\s*\|/.exec(line)?.[1]
    if (key === undefined) continue
    const cells = line.split('|').map((cell) => cell.trim())
    en[key] = cells[3]
    zh[key] = cells[4]
  }
  return { en, zh }
}

/** A reply the test lets go of when it is ready. */
function held() {
  let release!: (reply: Reply) => void
  const reply = new Promise<Reply>((resolve) => {
    release = resolve
  })
  return { reply, release: (answer: Reply) => release(answer) }
}

/** Real time enough for a request the page might have made to reach the test, and its answer the page. */
function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 300))
}

function asks(backend: FakeBackend): number {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === CHANGES).length
}

function groupReads(backend: FakeBackend): number {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === GROUPS).length
}

/** The page's clock moved on half a second at a time until the changes have been asked once more. */
async function nextAsk(page: Page, backend: FakeBackend) {
  const count = asks(backend) + 1
  await expect
    .poll(
      async () => {
        if (asks(backend) < count) await page.clock.runFor(500)
        return asks(backend)
      },
      { timeout: 20_000, intervals: [50] },
    )
    .toBe(count)
  await settle()
}

/** The list is up, in the language given. */
async function listed(page: Page, zh = false) {
  await expect(page.getByRole('group', { name: zh ? ZH.inbox : EN.inbox, exact: true })).toBeVisible()
  await expect(page.getByText('+60100000103', { exact: true })).toBeVisible()
}

/** Opened, the list read and the first round answered. */
async function opened(page: Page, backend: FakeBackend) {
  await page.goto('/workbench')
  await listed(page)
  await nextAsk(page, backend)
}

function chatPath(id: number): string {
  return `${CONVERSATIONS}/${id}`
}

function rowOf(page: Page, id: number) {
  return page.locator(`.wb-rows [data-conversation="${id}"]`)
}

function setButton(page: Page, zh = false) {
  return page.getByRole('button', { name: (zh ? SET_ZH : SET_EN).set, exact: true })
}

function inboxButton(page: Page) {
  return page.locator('.wb-pages').getByRole('button', { name: EN.inbox, exact: true })
}

function accountButton(page: Page, username = WORKBENCH_SESSION.username, zh = false) {
  const name = zh ? `${IN_ZH.account}：${username}` : `${IN_EN.account}: ${username}`
  return page.getByRole('button', { name, exact: true })
}

function menuOf(page: Page, zh = false) {
  return page.getByRole('dialog', { name: zh ? IN_ZH.account : IN_EN.account })
}

function settingsOf(page: Page) {
  return page.locator('.wb-settings')
}

function cards(page: Page) {
  return page.locator('.wb-settings .wb-thing')
}

function bellOf(page: Page) {
  return page.locator('header .wb-bell')
}

/** The groups listed: each card's name, whether it says Default, and the line under it. */
function shownGroups(page: Page): Promise<[string, string | null, string][]> {
  return cards(page).evaluateAll((items) =>
    items.map((item): [string, string | null, string] => [
      item.querySelector('.wb-thing-name')?.textContent ?? '',
      item.querySelector('h3 .wb-role')?.textContent ?? null,
      item.querySelector('p')?.textContent ?? '',
    ]),
  )
}

/** How many lines the words of an element take. */
function linesOf(page: Page, selector: string): Promise<number[]> {
  return page.locator(selector).evaluateAll((elements) =>
    elements
      .filter((element) => element.getClientRects().length > 0)
      .map((element) => {
        const range = document.createRange()
        range.selectNodeContents(element)
        return new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size
      }),
  )
}

/** Neither the document, the page's own box, nor the settings' column scrolls sideways. */
async function fitsAcross(page: Page) {
  const widths = await page.evaluate(() =>
    [document.documentElement, document.querySelector('.wb-page'), document.querySelector('.wb-set-pane')].map((each) =>
      each ? each.scrollWidth - each.clientWidth : null,
    ),
  )
  expect(widths).toEqual([0, 0, 0])
}

/** Every button with words in `selector` keeps them on one line. */
async function oneLine(page: Page, selector: string) {
  const counts = await linesOf(page, `${selector} button`)
  expect(counts.length).toBeGreaterThan(0)
  for (const count of counts) expect(count).toBeLessThanOrEqual(1)
}

// -- the words ----------------------------------------------------------------

test('the settings words are COPY-SETTINGS.md, key for key and letter for letter', () => {
  const table = copyTable()
  expect(Object.keys(table.en).length).toBeGreaterThan(90)
  expect(WORKBENCH_SETTINGS_TEXT.en).toEqual(table.en)
  expect(WORKBENCH_SETTINGS_TEXT.zh).toEqual(table.zh)
})

test.describe('the settings', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur', viewport: { width: 1280, height: 800 } })

  let changes: { now: Reply | Promise<Reply> }
  let groups: { now: Reply | Promise<Reply> }

  // The clock stands at 3 pm; a supervisor signed in; nothing changes, nothing unread, the boards' groups.
  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SUPERVISOR)
    backend.on('GET', CONVERSATIONS, () => ({ status: 200, body: WORKBENCH_LIST }))
    for (const each of WORKBENCH_ROWS) {
      backend.on('GET', chatPath(each.id), () => ({ status: 200, body: workbenchDetail(each, []) }))
    }
    changes = { now: { status: 200, body: workbenchChanges() } }
    backend.on('GET', CHANGES, () => changes.now)
    groups = { now: groupsOf() }
    backend.on('GET', GROUPS, () => groups.now)
  })

  // -- the way in -------------------------------------------------------------

  test('a colleague has no way in: the header and the account menu are as before, and nothing is read', async ({
    page,
    backend,
  }) => {
    backend.on('GET', SESSION, () => AGENT)
    await opened(page, backend)
    await expect(page.locator('.wb-pages')).toHaveCount(0)
    await expect(page.locator('.wb-page-name')).toHaveText(EN.inbox)
    await expect(setButton(page)).toHaveCount(0)
    await expect(page.locator('.wb-home-bar .wb-role')).toHaveText(EN.agent)

    await page.setViewportSize({ width: 375, height: 812 })
    await accountButton(page).click()
    const menu = menuOf(page)
    await expect(menu).toBeVisible()
    await expect(menu.getByRole('button', { name: EN.ch_h, exact: true })).toBeVisible()
    await expect(menu.getByRole('button', { name: SET_EN.set, exact: true })).toHaveCount(0)
    await expect(setButton(page)).toHaveCount(0)
    expect(groupReads(backend)).toBe(0)
  })

  test('a supervisor: Inbox and Settings in place of the page name, Inbox current; Settings opens the groups', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await expect(page.locator('.wb-page-name')).toHaveCount(0)
    await expect(page.locator('.wb-pages').getByRole('button')).toHaveText([EN.inbox, SET_EN.set])
    await expect(inboxButton(page)).toHaveAttribute('aria-current', 'page')
    await expect(setButton(page)).not.toHaveAttribute('aria-current', /.*/)
    await expect(page.locator('.wb-pages button[aria-current="page"]')).toHaveCSS(
      'background-color',
      rgb(LIGHT['--wb-control-on']),
    )
    expect(groupReads(backend)).toBe(0)

    await setButton(page).click()
    await expect(setButton(page)).toHaveAttribute('aria-current', 'page')
    await expect(inboxButton(page)).not.toHaveAttribute('aria-current', /.*/)
    await expect(page.getByRole('heading', { level: 1, name: SET_EN.set, exact: true })).toBeVisible()
    // Only the groups so far: the side has the one part, and it is the one shown.
    const side = page.getByRole('navigation', { name: SET_EN.set, exact: true })
    await expect(side.getByRole('button')).toHaveText([SET_EN.p_groups])
    await expect(side.getByRole('button', { name: SET_EN.p_groups })).toHaveAttribute('aria-current', 'true')
    for (const absent of [SET_EN.p_rules, SET_EN.p_topics, SET_EN.g_new, SET_EN.g_members, SET_EN.g_rename, SET_EN.del]) {
      await expect(page.getByRole('button', { name: absent, exact: true })).toHaveCount(0)
    }
    await expect(page.getByRole('heading', { level: 2, name: SET_EN.p_groups, exact: true })).toBeVisible()
    await expect(page.getByText(SET_EN.g_sub, { exact: true })).toBeVisible()
    await expect(cards(page)).toHaveCount(4)
    // The side is 232 pixels; the column on the right at most 760.
    expect((await page.locator('.wb-set-side').boundingBox())!.width).toBe(232)
    expect((await page.locator('.wb-set-inner').boundingBox())!.width).toBeLessThanOrEqual(760)
    expect(groupReads(backend)).toBe(1)
    expect(backend.calls.find((call) => call.path === GROUPS)!.query).toEqual({})
  })

  test('opening the page again finds the chats, the address unchanged', async ({ page, backend }) => {
    await opened(page, backend)
    await setButton(page).click()
    await expect(cards(page)).toHaveCount(4)
    expect(new URL(page.url()).pathname).toBe('/workbench')
    await page.reload()
    await listed(page)
    await expect(settingsOf(page)).toHaveCount(0)
    await expect(inboxButton(page)).toHaveAttribute('aria-current', 'page')
  })

  for (const width of [1000, 1180, 1181, 1280]) {
    test(`at ${width} pixels a 32-character supervisor's header has nothing over anything, and no button's words wrap`, async ({
      page,
      backend,
    }) => {
      backend.on('GET', SESSION, () => signedIn('supervisor', LONG))
      await page.setViewportSize({ width, height: 800 })
      await opened(page, backend)

      for (const where of ['inbox', 'settings']) {
        if (where === 'settings') {
          await setButton(page).click()
          await expect(cards(page)).toHaveCount(4)
        }
        // The role only past 1180 pixels.
        if (width <= 1180) await expect(page.locator('.wb-home-bar .wb-role')).toBeHidden()
        else await expect(page.locator('.wb-home-bar .wb-role')).toHaveText(EN.lead)
        const name = page.locator('.wb-home-bar .wb-user')
        await expect(name).toHaveText(LONG)
        await expect(name).toHaveAttribute('title', LONG)
        await expect(name).toHaveCSS('text-overflow', 'ellipsis')

        const boxes = await page.locator('.wb-home-bar').evaluate((bar) => {
          const plain = (rect: DOMRect) => ({ left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom })
          const items = [...bar.querySelectorAll(':scope > *, .wb-who > *, .wb-pages > *, .wb-home-actions > *, .wb-controls > *')]
          return {
            bar: plain(bar.getBoundingClientRect()),
            top: [...bar.children].filter((each) => each.getClientRects().length > 0).map((each) => plain(each.getBoundingClientRect())),
            inner: items.filter((each) => each.getClientRects().length > 0).map((each) => plain(each.getBoundingClientRect())),
          }
        })
        expect(boxes.top.length).toBeGreaterThanOrEqual(6)
        for (const box of boxes.inner) {
          expect(box.left).toBeGreaterThanOrEqual(boxes.bar.left - 0.5)
          expect(box.right).toBeLessThanOrEqual(boxes.bar.right + 0.5)
          expect(box.top).toBeGreaterThanOrEqual(boxes.bar.top - 0.5)
          expect(box.bottom).toBeLessThanOrEqual(boxes.bar.bottom + 0.5)
        }
        for (const [index, one] of boxes.top.entries()) {
          for (const other of boxes.top.slice(index + 1)) {
            const apart =
              one.right <= other.left + 0.5 ||
              other.right <= one.left + 0.5 ||
              one.bottom <= other.top + 0.5 ||
              other.bottom <= one.top + 0.5
            expect(apart).toBe(true)
          }
        }
        await oneLine(page, '.wb-home-bar')
        for (const words of [EN.inbox, SET_EN.set, EN.ch_h, EN.out]) {
          const button = page.locator('.wb-home-bar').getByRole('button', { name: words, exact: true })
          await expect(button).toHaveCSS('white-space', 'nowrap')
          expect(await button.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
        }
        expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0)
      }
    })
  }

  // -- reading ------------------------------------------------------------------

  test('reading is the bones; not read, set_bad, bad_sub and Try again, which reads again; each opening reads again', async ({
    page,
    backend,
  }) => {
    const first = held()
    groups.now = first.reply
    await opened(page, backend)
    await setButton(page).click()
    await expect(page.locator('.wb-set-bones[aria-busy="true"] .wb-bone').first()).toBeVisible()
    await expect(page.locator('.wb-set-bones .wb-set-card')).toHaveCount(3)
    await expect(cards(page)).toHaveCount(0)
    await expect(page.getByText(SET_EN.g_sub, { exact: true })).toHaveCount(0)

    first.release(UNREACHABLE)
    await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
    await expect(page.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(page.locator('.wb-set-bones')).toHaveCount(0)
    groups.now = groupsOf()
    await page.getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(cards(page)).toHaveCount(4)
    expect(groupReads(backend)).toBe(2)

    // Back to the chats and in again: read again, the bones meanwhile.
    await inboxButton(page).click()
    await expect(settingsOf(page)).toHaveCount(0)
    const again = held()
    groups.now = again.reply
    await setButton(page).click()
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await expect(cards(page)).toHaveCount(0)
    again.release(groupsOf([workbenchGroup(5, 'Night shift')]))
    await expect(cards(page)).toHaveCount(1)
    expect(groupReads(backend)).toBe(3)
  })

  for (const { what, body } of [
    { what: 'a member without enabled', body: { groups: [{ id: 1, name: 'Bookings', default: true, members: [{ id: 8, username: 'alex' }] }] } },
    { what: 'a group without members', body: { groups: [{ id: 1, name: 'Bookings', default: true }] } },
    { what: 'default not a boolean', body: { groups: [{ id: 1, name: 'Bookings', default: 'yes', members: [] }] } },
    { what: 'a name that is not text', body: { groups: [{ id: 1, name: 7, default: false, members: [] }] } },
    { what: 'no groups at all', body: { group: [] } },
  ]) {
    test(`an answer with ${what} is not read`, async ({ page, backend }) => {
      groups.now = { status: 200, body }
      await opened(page, backend)
      await setButton(page).click()
      await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
      await expect(cards(page)).toHaveCount(0)
    })
  }

  test('no answer within 15 seconds is not read; Try again reads again', async ({ page, backend }) => {
    const never = held()
    groups.now = never.reply
    await opened(page, backend)
    await setButton(page).click()
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await page.clock.runFor(ANSWER_WAIT - 100)
    await settle()
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await page.clock.runFor(100)
    await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
    groups.now = groupsOf()
    await page.getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(cards(page)).toHaveCount(4)
  })

  test('an answer that comes once the settings have been left is dropped', async ({ page, backend }) => {
    const late = held()
    groups.now = late.reply
    await opened(page, backend)
    await setButton(page).click()
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await inboxButton(page).click()
    await expect(settingsOf(page)).toHaveCount(0)
    late.release(groupsOf([workbenchGroup(5, 'Too late')]))
    await settle()
    await expect(page.getByText('Too late', { exact: true })).toHaveCount(0)

    const next = held()
    groups.now = next.reply
    await setButton(page).click()
    await settle()
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await expect(page.getByText('Too late', { exact: true })).toHaveCount(0)
    next.release(groupsOf())
    await expect(cards(page)).toHaveCount(4)
    await expect(page.getByText('Too late', { exact: true })).toHaveCount(0)
  })

  test('a 401 goes to the sign-in', async ({ page, backend }) => {
    groups.now = { status: 401, body: { detail: 'not_authenticated' } }
    await opened(page, backend)
    await setButton(page).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('heading', { name: SET_EN.set_bad })).toHaveCount(0)
  })

  test('a 403 password_change_required reads the session again, and goes to the change of password', async ({
    page,
    backend,
  }) => {
    let session: Reply = SUPERVISOR
    backend.on('GET', SESSION, () => session)
    groups.now = { status: 403, body: { detail: 'password_change_required' } }
    await opened(page, backend)
    session = { status: 200, body: { ...WORKBENCH_SESSION, role: 'supervisor', must_change_password: true } }
    await setButton(page).click()
    await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
    await expect(page.getByRole('heading', { name: SET_EN.set_bad })).toHaveCount(0)
  })

  // -- the groups ---------------------------------------------------------------

  test('the groups in the answer’s order: Default after the default one, the members whose accounts are on, g_none when there are none', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await setButton(page).click()
    await expect(cards(page)).toHaveCount(4)
    expect(await shownGroups(page)).toEqual([
      ['Bookings', SET_EN.g_default, `alex, farah, ${WORKBENCH_SESSION.username}, priya`],
      ['Billing', null, 'acuven-jo, alex'],
      ['Events', null, 'sam'],
      ['Weekend team', null, SET_EN.g_none],
    ])
    await expect(page.getByText('left-in-june')).toHaveCount(0)
    await expect(cards(page).nth(3).locator('p')).toHaveCSS('color', rgb(LIGHT['--wb-warn-text']))
    await expect(cards(page).nth(0).locator('.wb-role')).toHaveCSS('background-color', rgb(LIGHT['--wb-chip']))
    // The list only: no buttons yet.
    await expect(cards(page).getByRole('button')).toHaveCount(0)

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await expect(setButton(page, true)).toHaveAttribute('aria-current', 'page')
    await expect(page.getByRole('heading', { level: 2, name: SET_ZH.p_groups, exact: true })).toBeVisible()
    await expect(page.getByText(SET_ZH.g_sub, { exact: true })).toBeVisible()
    expect(await shownGroups(page)).toEqual([
      ['Bookings', SET_ZH.g_default, `alex、farah、${WORKBENCH_SESSION.username}、priya`],
      ['Billing', null, 'acuven-jo、alex'],
      ['Events', null, 'sam'],
      ['Weekend team', null, SET_ZH.g_none],
    ])
    // Switching the language did not read again.
    expect(groupReads(backend)).toBe(1)
  })

  test('no group at all: g_empty_h, and nothing about creating one yet', async ({ page, backend }) => {
    groups.now = groupsOf([])
    await opened(page, backend)
    await setButton(page).click()
    await expect(page.getByRole('heading', { name: SET_EN.g_empty_h, exact: true })).toBeVisible()
    await expect(page.getByText(SET_EN.g_empty_sub)).toHaveCount(0)
    await expect(cards(page)).toHaveCount(0)
    await page.getByRole('button', { name: '中文', exact: true }).click()
    await expect(page.getByRole('heading', { name: SET_ZH.g_empty_h, exact: true })).toBeVisible()
    await expect(page.getByText(SET_ZH.g_empty_sub)).toHaveCount(0)
  })

  test('names that look like markup are shown as they are', async ({ page, backend }) => {
    const name = '<b>VIP</b> & <i>care</i>'
    const username = '<img src=x onerror=alert(1)>'
    groups.now = groupsOf([workbenchGroup(6, name, { members: [workbenchGroupMember(20, username)] })])
    await opened(page, backend)
    await setButton(page).click()
    await expect(cards(page)).toHaveCount(1)
    expect(await shownGroups(page)).toEqual([[name, null, username]])
    await expect(cards(page).locator('b, i, img')).toHaveCount(0)
  })

  // -- back to the chats ----------------------------------------------------------

  test('the inbox stays underneath, out of reach; back, the chat, its half-written reply and both scrolls are as they were, the focus on Settings', async ({
    page,
    backend,
  }) => {
    await page.setViewportSize({ width: 1280, height: 600 })
    const mine = WORKBENCH_ROWS[0]
    const messages = Array.from({ length: 30 }, (_, index) =>
      workbenchMessage(700 + index, { body: `Message number ${index}, long enough to take a line of its own.` }),
    )
    backend.on('GET', chatPath(mine.id), () => ({ status: 200, body: workbenchDetail(mine, messages) }))
    await opened(page, backend)
    await rowOf(page, mine.id).click()
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000101')
    const box = page.locator('.wb-conversation .wb-composer').getByRole('textbox', { name: IN_EN.write, exact: true })
    await box.fill('Half a reply, still being written')

    const scrolls = () =>
      page.evaluate(() =>
        ['.wb-rows', '.wb-thread'].map((selector) => document.querySelector(selector)!.scrollTop),
      )
    const room = await page.evaluate(() =>
      ['.wb-rows', '.wb-thread'].map((selector) => {
        const element = document.querySelector(selector)!
        return element.scrollHeight - element.clientHeight
      }),
    )
    expect(room[0]).toBeGreaterThan(40)
    expect(room[1]).toBeGreaterThan(80)
    await page.evaluate(() => {
      document.querySelector('.wb-rows')!.scrollTop = 40
      document.querySelector('.wb-thread')!.scrollTop = 80
    })
    const before = await scrolls()
    expect(before).toEqual([40, 80])

    await setButton(page).click()
    await expect(cards(page)).toHaveCount(4)
    await expect(page.locator('.wb-desk')).toHaveAttribute('inert', '')
    await expect(rowOf(page, mine.id)).toBeHidden()
    await expect(box).toBeHidden()
    await expect(page.getByRole('heading', { name: '+60100000101' })).toHaveCount(0)
    // Out of the keyboard's reach too.
    await setButton(page).focus()
    for (let press = 0; press < 12; press += 1) {
      await page.keyboard.press('Tab')
      expect(await page.evaluate(() => !!document.activeElement?.closest('.wb-desk'))).toBe(false)
    }

    // The changes go on, and the bell's number follows them.
    const asked = asks(backend)
    changes.now = { status: 200, body: workbenchChanges({ unread_notices: 2 }) }
    await nextAsk(page, backend)
    await nextAsk(page, backend)
    expect(asks(backend)).toBe(asked + 2)
    await expect(bellOf(page).locator('.wb-count')).toHaveText('2')
    await expect(settingsOf(page)).toBeVisible()

    await inboxButton(page).click()
    await expect(settingsOf(page)).toHaveCount(0)
    await expect(page.locator('.wb-desk')).not.toHaveAttribute('inert', /.*/)
    await expect(inboxButton(page)).toHaveAttribute('aria-current', 'page')
    await expect(setButton(page)).toBeFocused()
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000101')
    await expect(box).toHaveValue('Half a reply, still being written')
    expect(await scrolls()).toEqual(before)
    // Opened once: the chat was never taken off the page, so not opened again.
    expect(backend.calls.filter((call) => call.path === chatPath(mine.id) && call.query.background === undefined)).toHaveLength(1)
  })

  test('an alert with a conversation, pressed in the settings, leaves them and opens it', async ({ page, backend }) => {
    backend.on('GET', NOTICES, () => ({
      status: 200,
      body: {
        notices: [workbenchNotice(9, 'queue_waiting', { group: { id: 3, name: 'Events' }, conversation_id: 103 })],
        next_before: null,
      },
    }))
    backend.on('POST', `${NOTICES}/9/read`, () => ({ status: 204, empty: true }))
    changes.now = { status: 200, body: workbenchChanges({ unread_notices: 1 }) }
    await opened(page, backend)
    await setButton(page).click()
    await expect(cards(page)).toHaveCount(4)

    await bellOf(page).click()
    const popup = page.getByRole('dialog', { name: AS_EN.alerts, exact: true })
    await expect(popup).toBeVisible()
    await page.locator('.wb-alerts [data-notice="9"]').click()
    await expect(page.locator('dialog')).toHaveCount(0)
    await expect(settingsOf(page)).toHaveCount(0)
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000103')
    await expect(inboxButton(page)).toHaveAttribute('aria-current', 'page')
    await expect(page.locator('.wb-desk')).not.toHaveAttribute('inert', /.*/)
  })

  // -- on a phone -----------------------------------------------------------------

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('the account menu has Settings under the language and theme, above changing the password', async ({
      page,
      backend,
    }) => {
      await opened(page, backend)
      await expect(page.locator('header').getByRole('button')).toHaveCount(2)
      await expect(setButton(page)).toHaveCount(0)
      await accountButton(page).click()
      const menu = menuOf(page)
      await expect(menu).toBeVisible()
      const names = await menu.getByRole('button').evaluateAll((buttons) =>
        buttons.map((button) => button.getAttribute('aria-label') ?? button.textContent?.trim() ?? ''),
      )
      expect(names.slice(-3)).toEqual([SET_EN.set, EN.ch_h, EN.out])
      expect(names.indexOf(EN.to_dark)).toBeLessThan(names.indexOf(SET_EN.set))
      expect(names.indexOf('中文')).toBeLessThan(names.indexOf(SET_EN.set))
      await expect(menu.getByRole('button', { name: SET_EN.set, exact: true })).toHaveCSS('white-space', 'nowrap')
      expect(groupReads(backend)).toBe(0)
    })

    test('from the menu: the settings’ own header, no bell, the parts in a row; back goes to the chats, the focus on the account button', async ({
      page,
      backend,
    }) => {
      // Short enough for the list to scroll.
      await page.setViewportSize({ width: 375, height: 500 })
      await opened(page, backend)
      await page.locator('.wb-rows').evaluate((element) => {
        element.scrollTop = 60
      })
      const scrolled = await page.locator('.wb-rows').evaluate((element) => element.scrollTop)
      expect(scrolled).toBeGreaterThan(0)
      await accountButton(page).click()
      await menuOf(page).getByRole('button', { name: SET_EN.set, exact: true }).click()
      await expect(page.locator('dialog')).toHaveCount(0)
      await expect(cards(page)).toHaveCount(4)

      const back = page.getByRole('button', { name: IN_EN.back, exact: true })
      await expect(back).toBeFocused()
      await expect(page.getByRole('heading', { level: 1, name: SET_EN.set, exact: true })).toBeVisible()
      const head = (await page.locator('.wb-settings header').boundingBox())!
      const top = (await page.locator('.wb-page').boundingBox())!
      expect(Math.abs(head.y - top.y)).toBeLessThan(1)
      expect(head.width).toBe(375)
      const parts = page.getByRole('group', { name: SET_EN.set, exact: true })
      await expect(parts.getByRole('button')).toHaveText([SET_EN.p_groups])
      await expect(parts.getByRole('button')).toHaveAttribute('aria-pressed', 'true')
      // The part's name is the row's: no second heading for it.
      await expect(page.getByRole('heading', { level: 2, name: SET_EN.p_groups })).toHaveCount(0)
      await expect(page.getByText(SET_EN.g_sub, { exact: true })).toBeVisible()
      // No bell and no account button: the inbox's header is under the settings.
      await expect(page.getByRole('button', { name: AS_EN.alerts })).toHaveCount(0)
      await expect(accountButton(page)).toBeHidden()
      await expect(page.locator('.wb-phone-bar')).toHaveAttribute('inert', '')
      await expect(rowOf(page, 103)).toBeHidden()
      await fitsAcross(page)

      // The changes go on meanwhile.
      const asked = asks(backend)
      await nextAsk(page, backend)
      expect(asks(backend)).toBe(asked + 1)

      await back.click()
      await expect(settingsOf(page)).toHaveCount(0)
      await listed(page)
      await expect(accountButton(page)).toBeFocused()
      expect(await page.locator('.wb-rows').evaluate((element) => element.scrollTop)).toBe(scrolled)
      await expect(page.locator('header')).toHaveCount(1)
      expect(groupReads(backend)).toBe(1)
    })

    for (const zh of [false, true]) {
      test(`long names fit across, in ${zh ? 'Chinese' : 'English'}, and no button's words wrap`, async ({
        page,
        backend,
      }) => {
        const long = 'Weekend-and-public-holiday-bookings-team-for-the-east-coast-'.padEnd(64, 'x')
        expect(long.length).toBe(64)
        backend.on('GET', SESSION, () => signedIn('supervisor', LONG))
        groups.now = groupsOf([
          workbenchGroup(1, long, {
            default: true,
            members: [workbenchGroupMember(7, LONG), workbenchGroupMember(8, 'x'.repeat(64)), workbenchGroupMember(9, 'alex')],
          }),
          workbenchGroup(2, `${long.slice(0, 60)} two`),
        ])
        await opened(page, backend)
        if (zh) {
          await accountButton(page, LONG).click()
          await menuOf(page).getByRole('button', { name: '中文', exact: true }).click()
          await menuOf(page, true).getByRole('button', { name: IN_ZH.close, exact: true }).click()
          await expect(page.locator('dialog')).toHaveCount(0)
        }
        await accountButton(page, LONG, zh).click()
        await menuOf(page, zh).getByRole('button', { name: (zh ? SET_ZH : SET_EN).set, exact: true }).click()
        await expect(cards(page)).toHaveCount(2)
        await expect(cards(page).nth(0).locator('.wb-role')).toHaveText((zh ? SET_ZH : SET_EN).g_default)
        await expect(cards(page).nth(1).locator('p')).toHaveText((zh ? SET_ZH : SET_EN).g_none)
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
        for (const each of await cards(page).all()) {
          const fits = await each.evaluate((card) => card.getBoundingClientRect().right <= document.documentElement.clientWidth)
          expect(fits).toBe(true)
        }

        // Read and not read fit too.
        await page.getByRole('button', { name: (zh ? IN_ZH : IN_EN).back, exact: true }).click()
        groups.now = UNREACHABLE
        await accountButton(page, LONG, zh).click()
        await menuOf(page, zh).getByRole('button', { name: (zh ? SET_ZH : SET_EN).set, exact: true }).click()
        await expect(page.getByRole('heading', { name: (zh ? SET_ZH : SET_EN).set_bad, exact: true })).toBeVisible()
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
      })
    }
  })
})
