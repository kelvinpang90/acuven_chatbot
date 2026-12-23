import { readFileSync } from 'node:fs'
import type { Page, Request } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../src/i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import { WORKBENCH_SETTINGS_TEXT } from '../src/i18n/workbenchSettings'
import type { WorkbenchGroup, WorkbenchSettingsFields } from '../src/workbenchApi'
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
  workbenchSettings,
} from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// The supervisor's settings (CHAT-TASK-120): the words, held to
// COPY-SETTINGS.md; the way in, on a supervisor's header and account menu only;
// the inbox kept as it was underneath; the groups read and listed, held to the
// boards groups-desktop, groups-desktop-zh, groups-phone, settings-menu-phone,
// settings-loading and settings-load-failed. Since CHAT-TASK-121 the assignment,
// the part shown first: read, changed and saved, held to the boards
// settings-desktop, settings-desktop-zh, settings-phone, settings-phone-end,
// settings-phone-zh, settings-changed, settings-saving-phone, settings-saved,
// settings-failed, settings-wrong, settings-wrong-phone, settings-no-default,
// settings-group-gone-phone, settings-leave-phone and settings-not-lead. The
// time moves only when a test moves it, by Playwright's clock.

const SESSION = '/api/workbench/session'
const CONVERSATIONS = '/api/workbench/conversations'
const CHANGES = '/api/workbench/changes'
const GROUPS = '/api/workbench/groups'
const SETTINGS = '/api/workbench/settings'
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
const DONE: Reply = { status: 204, empty: true }

function signedIn(role: 'agent' | 'supervisor', username = WORKBENCH_SESSION.username): Reply {
  return { status: 200, body: { ...WORKBENCH_SESSION, username, role } }
}

const SUPERVISOR = signedIn('supervisor')

function groupsOf(groups: WorkbenchGroup[] = WORKBENCH_GROUPS): Reply {
  return { status: 200, body: { groups } }
}

function settingsAnswer(fields: Parameters<typeof workbenchSettings>[0] = {}): Reply {
  return { status: 200, body: workbenchSettings(fields) }
}

/** The boards' settings with one field left out. */
function without(field: string): object {
  return Object.fromEntries(Object.entries(workbenchSettings()).filter(([key]) => key !== field))
}

/** What PUT /settings answers when it saves: the settings as sent, the default group named as the boards' groups name it. */
function echo(request: Request): Reply {
  const sent = request.postDataJSON() as WorkbenchSettingsFields
  const group = WORKBENCH_GROUPS.find((each) => each.id === sent.default_group_id)
  return settingsAnswer({
    strategy: sent.strategy,
    default_group: group ? { id: group.id, name: group.name } : null,
    menu_wait_seconds: sent.menu_wait_seconds,
    idle_away_seconds: sent.idle_away_seconds,
    reply_timeout_seconds: sent.reply_timeout_seconds,
    max_auto_assigned: sent.max_auto_assigned,
  })
}

/** `reply` the first time, saved as sent after. */
function once(reply: Reply | Promise<Reply>): (request: Request) => Reply | Promise<Reply> {
  let used = false
  return (request) => {
    if (used) return echo(request)
    used = true
    return reply
  }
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

function settingsReads(backend: FakeBackend): number {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === SETTINGS).length
}

function saves(backend: FakeBackend): unknown[] {
  return backend.sent('PUT', SETTINGS)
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

/** A part's button, on the left from 1000 pixels and in the row under the settings' header narrower. */
function partOf(page: Page, part: 'p_rules' | 'p_groups', zh = false) {
  return page
    .locator('.wb-set-side, .wb-set-parts')
    .getByRole('button', { name: (zh ? SET_ZH : SET_EN)[part], exact: true })
}

/** Into the settings, and on to the groups. */
async function openGroups(page: Page, zh = false) {
  await setButton(page, zh).click()
  await partOf(page, 'p_groups', zh).click()
}

type Box = 'r_max' | 'r_reply' | 'r_idle' | 'r_menu'

function box(page: Page, name: Box, zh = false) {
  return page.getByRole('textbox', { name: (zh ? SET_ZH : SET_EN)[name], exact: true })
}

function dropOf(page: Page, zh = false) {
  return page.getByRole('combobox', { name: (zh ? SET_ZH : SET_EN).r_group, exact: true })
}

function settingRow(page: Page, name: Box) {
  return page.locator('.wb-set-row').filter({ has: box(page, name) })
}

function barOf(page: Page) {
  return page.locator('.wb-set-bar')
}

function barWords(page: Page) {
  return barOf(page).locator('p')
}

function saveButton(page: Page, zh = false) {
  return barOf(page).getByRole('button', { name: (zh ? SET_ZH : SET_EN).keep, exact: true })
}

function discardButton(page: Page) {
  return barOf(page).getByRole('button', { name: SET_EN.discard, exact: true })
}

function leaveAsk(page: Page, zh = false) {
  return page.getByRole('dialog', { name: (zh ? SET_ZH : SET_EN).leave_h, exact: true })
}

function rangeOf(low: number, high: number, zh = false): string {
  return (zh ? SET_ZH : SET_EN).range.replaceAll('{a}', String(low)).replaceAll('{b}', String(high))
}

/** Into the settings: the assignment, read. */
async function openRules(page: Page, backend: FakeBackend) {
  await opened(page, backend)
  await setButton(page).click()
  await expect(box(page, 'r_max')).toBeVisible()
}

/** The digits as the full-width ones a Chinese keyboard may type. */
function fullWidth(text: string): string {
  return text.replace(/[0-9]/g, (digit) => String.fromCharCode(0xff10 + Number(digit)))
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

/** Whether closing or reloading the tab would have the browser ask first. */
function wouldAsk(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    return event.defaultPrevented
  })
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
  let settings: { now: Reply | Promise<Reply> }
  let saving: { now: (request: Request) => Reply | Promise<Reply> }

  // The clock stands at 3 pm; a supervisor signed in; nothing changes, nothing
  // unread, the boards' groups and settings; a save saves what is sent.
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
    settings = { now: settingsAnswer() }
    backend.on('GET', SETTINGS, () => settings.now)
    saving = { now: echo }
    backend.on('PUT', SETTINGS, (request) => saving.now(request))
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
    expect(settingsReads(backend)).toBe(0)
  })

  test('a supervisor: Inbox and Settings in place of the page name, Inbox current; Settings opens Assignment, then Groups', async ({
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
    expect(settingsReads(backend)).toBe(0)

    await setButton(page).click()
    await expect(setButton(page)).toHaveAttribute('aria-current', 'page')
    await expect(inboxButton(page)).not.toHaveAttribute('aria-current', /.*/)
    await expect(page.getByRole('heading', { level: 1, name: SET_EN.set, exact: true })).toBeVisible()
    // Assignment and the groups so far: Assignment first, and the one shown.
    const side = page.getByRole('navigation', { name: SET_EN.set, exact: true })
    await expect(side.getByRole('button')).toHaveText([SET_EN.p_rules, SET_EN.p_groups])
    await expect(side.getByRole('button', { name: SET_EN.p_rules })).toHaveAttribute('aria-current', 'true')
    await expect(side.getByRole('button', { name: SET_EN.p_groups })).not.toHaveAttribute('aria-current', /.*/)
    for (const absent of [SET_EN.p_topics, SET_EN.g_new, SET_EN.g_members, SET_EN.g_rename, SET_EN.del]) {
      await expect(page.getByRole('button', { name: absent, exact: true })).toHaveCount(0)
    }
    await expect(page.getByRole('heading', { level: 2, name: SET_EN.p_rules, exact: true })).toBeVisible()
    await expect(page.getByText(SET_EN.r_sub, { exact: true })).toBeVisible()
    await expect(box(page, 'r_max')).toHaveValue('5')
    // The side is 232 pixels; the column on the right at most 760.
    expect((await page.locator('.wb-set-side').boundingBox())!.width).toBe(232)
    expect((await page.locator('.wb-set-inner').boundingBox())!.width).toBeLessThanOrEqual(760)
    expect(settingsReads(backend)).toBe(1)
    expect(groupReads(backend)).toBe(1)
    expect(backend.calls.find((call) => call.path === SETTINGS)!.query).toEqual({})

    await side.getByRole('button', { name: SET_EN.p_groups }).click()
    await expect(side.getByRole('button', { name: SET_EN.p_groups })).toHaveAttribute('aria-current', 'true')
    await expect(page.getByRole('heading', { level: 2, name: SET_EN.p_groups, exact: true })).toBeVisible()
    await expect(page.getByText(SET_EN.g_sub, { exact: true })).toBeVisible()
    await expect(cards(page)).toHaveCount(4)
    expect((await page.locator('.wb-set-inner').boundingBox())!.width).toBeLessThanOrEqual(760)
    expect(groupReads(backend)).toBe(2)
    expect(backend.calls.filter((call) => call.path === GROUPS).map((call) => call.query)).toEqual([{}, {}])
  })

  test('opening the page again finds the chats, the address unchanged', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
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
          await openGroups(page)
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
    await openGroups(page)
    await expect(page.locator('.wb-set-bones[aria-busy="true"] .wb-bone').first()).toBeVisible()
    await expect(page.locator('.wb-set-bones .wb-set-card')).toHaveCount(3)
    await expect(cards(page)).toHaveCount(0)
    await expect(page.getByText(SET_EN.g_sub, { exact: true })).toHaveCount(0)

    first.release(UNREACHABLE)
    await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
    await expect(page.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(page.locator('.wb-set-bones')).toHaveCount(0)
    // Assignment read them once, the groups once.
    expect(groupReads(backend)).toBe(2)
    groups.now = groupsOf()
    await page.getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(cards(page)).toHaveCount(4)
    expect(groupReads(backend)).toBe(3)

    // Back to the chats and in again: read again, the bones meanwhile.
    await inboxButton(page).click()
    await expect(settingsOf(page)).toHaveCount(0)
    const again = held()
    groups.now = again.reply
    await openGroups(page)
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await expect(cards(page)).toHaveCount(0)
    again.release(groupsOf([workbenchGroup(5, 'Night shift')]))
    await expect(cards(page)).toHaveCount(1)
    expect(groupReads(backend)).toBe(5)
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
      await openGroups(page)
      await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
      await expect(cards(page)).toHaveCount(0)
    })
  }

  test('no answer within 15 seconds is not read; Try again reads again', async ({ page, backend }) => {
    const never = held()
    groups.now = never.reply
    await opened(page, backend)
    await openGroups(page)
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
    await openGroups(page)
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await inboxButton(page).click()
    await expect(settingsOf(page)).toHaveCount(0)
    late.release(groupsOf([workbenchGroup(5, 'Too late')]))
    await settle()
    await expect(page.getByText('Too late', { exact: true })).toHaveCount(0)

    const next = held()
    groups.now = next.reply
    await openGroups(page)
    await settle()
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await expect(page.getByText('Too late', { exact: true })).toHaveCount(0)
    next.release(groupsOf())
    await expect(cards(page)).toHaveCount(4)
    await expect(page.getByText('Too late', { exact: true })).toHaveCount(0)
  })

  /** The groups answered: Assignment's read held back for good, the groups' with `reply`. */
  function groupsThen(backend: FakeBackend, reply: Reply) {
    const never = held()
    let count = 0
    backend.on('GET', GROUPS, () => {
      count += 1
      return count === 1 ? never.reply : reply
    })
  }

  test('a 401 goes to the sign-in', async ({ page, backend }) => {
    groupsThen(backend, { status: 401, body: { detail: 'not_authenticated' } })
    await opened(page, backend)
    await openGroups(page)
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('heading', { name: SET_EN.set_bad })).toHaveCount(0)
  })

  test('a 403 password_change_required reads the session again, and goes to the change of password', async ({
    page,
    backend,
  }) => {
    let session: Reply = SUPERVISOR
    backend.on('GET', SESSION, () => session)
    groupsThen(backend, { status: 403, body: { detail: 'password_change_required' } })
    await opened(page, backend)
    session = { status: 200, body: { ...WORKBENCH_SESSION, role: 'supervisor', must_change_password: true } }
    await openGroups(page)
    await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
    await expect(page.getByRole('heading', { name: SET_EN.set_bad })).toHaveCount(0)
  })

  // -- the groups ---------------------------------------------------------------

  test('the groups in the answer’s order: Default after the default one, the members whose accounts are on, g_none when there are none', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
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
    const read = groupReads(backend)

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
    expect(groupReads(backend)).toBe(read)
  })

  test('no group at all: g_empty_h, and nothing about creating one yet', async ({ page, backend }) => {
    groups.now = groupsOf([])
    await opened(page, backend)
    await openGroups(page)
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
    await openGroups(page)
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

    await openGroups(page)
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

  function alertWithChat(backend: FakeBackend) {
    backend.on('GET', NOTICES, () => ({
      status: 200,
      body: {
        notices: [workbenchNotice(9, 'queue_waiting', { group: { id: 3, name: 'Events' }, conversation_id: 103 })],
        next_before: null,
      },
    }))
    backend.on('POST', `${NOTICES}/9/read`, () => DONE)
    changes.now = { status: 200, body: workbenchChanges({ unread_notices: 1 }) }
  }

  async function pressAlert(page: Page) {
    await bellOf(page).click()
    const popup = page.getByRole('dialog', { name: AS_EN.alerts, exact: true })
    await expect(popup).toBeVisible()
    await page.locator('.wb-alerts [data-notice="9"]').click()
  }

  test('an alert with a conversation, pressed in the settings, leaves them and opens it', async ({ page, backend }) => {
    alertWithChat(backend)
    await opened(page, backend)
    await openGroups(page)
    await expect(cards(page)).toHaveCount(4)

    await pressAlert(page)
    await expect(page.locator('dialog')).toHaveCount(0)
    await expect(settingsOf(page)).toHaveCount(0)
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000103')
    await expect(inboxButton(page)).toHaveAttribute('aria-current', 'page')
    await expect(page.locator('.wb-desk')).not.toHaveAttribute('inert', /.*/)
  })

  // -- assignment: read -------------------------------------------------------------

  test('assignment as read: the way, the four numbers in their units, the default group among the groups; in Chinese too', async ({
    page,
    backend,
  }) => {
    await openRules(page, backend)
    for (const [words, zh] of [
      [SET_EN, false],
      [SET_ZH, true],
    ] as const) {
      if (zh) await page.getByRole('button', { name: '中文', exact: true }).click()
      await expect(page.getByRole('heading', { level: 2, name: words.p_rules, exact: true })).toBeVisible()
      await expect(page.getByText(words.r_sub, { exact: true })).toBeVisible()
      for (const key of ['r_way', 'r_way_sub', 'r_max_sub', 'r_reply_sub', 'r_idle_sub', 'r_group_sub', 'r_menu_sub'] as const) {
        await expect(page.getByText(words[key], { exact: true })).toBeVisible()
      }
      await expect(page.getByRole('radio', { name: words.r_turns })).toBeChecked()
      await expect(page.getByRole('radio', { name: words.r_few })).not.toBeChecked()
      await expect(page.getByText(words.r_turns_sub, { exact: true })).toBeVisible()
      await expect(page.getByText(words.r_few_sub, { exact: true })).toBeVisible()
      await expect(box(page, 'r_max', zh)).toHaveValue('5')
      await expect(box(page, 'r_reply', zh)).toHaveValue('5')
      await expect(box(page, 'r_idle', zh)).toHaveValue('30')
      await expect(box(page, 'r_menu', zh)).toHaveValue('120')
      await expect(page.locator('.wb-much span')).toHaveText([words.u_chats, words.u_min, words.u_min, words.u_sec])
      // Text boxes, not the browser's number box.
      for (const name of ['r_max', 'r_reply', 'r_idle', 'r_menu'] as const) {
        await expect(box(page, name, zh)).toHaveAttribute('type', 'text')
        await expect(box(page, name, zh)).toHaveAttribute('inputmode', 'numeric')
      }
      await expect(dropOf(page, zh)).toHaveValue('1')
      await expect(dropOf(page, zh).locator('option')).toHaveText(['Bookings', 'Billing', 'Events', 'Weekend team'])
      await expect(page.getByText(words.r_need)).toHaveCount(0)
      await expect(barOf(page)).toHaveCount(0)
    }
    // Switching the language did not read again.
    expect(settingsReads(backend)).toBe(1)
    expect(groupReads(backend)).toBe(1)
  })

  test('fewest chats first; seconds not whole minutes shown as the nearest, a half up', async ({ page, backend }) => {
    settings.now = settingsAnswer({ strategy: 'least_busy', reply_timeout_seconds: 90, idle_away_seconds: 1829, menu_wait_seconds: 45 })
    await openRules(page, backend)
    await expect(page.getByRole('radio', { name: SET_EN.r_few })).toBeChecked()
    await expect(page.getByRole('radio', { name: SET_EN.r_turns })).not.toBeChecked()
    await expect(page.locator('.wb-way-on')).toHaveCount(1)
    await expect(page.locator('.wb-way-on')).toContainText(SET_EN.r_few)
    await expect(box(page, 'r_reply')).toHaveValue('2')
    await expect(box(page, 'r_idle')).toHaveValue('30')
    await expect(box(page, 'r_menu')).toHaveValue('45')
  })

  for (const zh of [false, true]) {
    test(`no default group yet: r_pick, r_need in yellow under it, and no bar, in ${zh ? 'Chinese' : 'English'}`, async ({
      page,
      backend,
    }) => {
      const words = zh ? SET_ZH : SET_EN
      settings.now = settingsAnswer({ default_group: null })
      await openRules(page, backend)
      if (zh) await page.getByRole('button', { name: '中文', exact: true }).click()
      await expect(dropOf(page, zh)).toHaveValue('')
      await expect(dropOf(page, zh).locator('option:checked')).toHaveText(words.r_pick)
      const need = page.getByText(words.r_need, { exact: true })
      await expect(need).toBeVisible()
      await expect(need).toHaveCSS('color', rgb(LIGHT['--wb-warn-text']))
      await expect(barOf(page)).toHaveCount(0)
    })
  }

  for (const { what, set } of [
    { what: 'the settings 503', set: () => (settings.now = UNREACHABLE) },
    { what: 'the settings 404', set: () => (settings.now = { status: 404, body: { detail: 'not_found' } }) },
    { what: 'the groups 503', set: () => (groups.now = UNREACHABLE) },
    { what: 'the groups not understood', set: () => (groups.now = { status: 200, body: { group: [] } }) },
  ]) {
    test(`${what}: assignment is not read; Try again reads both`, async ({ page, backend }) => {
      set()
      await opened(page, backend)
      await setButton(page).click()
      await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
      await expect(page.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
      await expect(box(page, 'r_max')).toHaveCount(0)
      settings.now = settingsAnswer()
      groups.now = groupsOf()
      await page.getByRole('button', { name: EN.retry, exact: true }).click()
      await expect(box(page, 'r_max')).toHaveValue('5')
      expect(settingsReads(backend)).toBe(2)
      expect(groupReads(backend)).toBe(2)
    })
  }

  for (const { what, body } of [
    { what: 'no updated_at', body: without('updated_at') },
    { what: 'a way not known', body: workbenchSettings({ strategy: 'random' as 'round_robin' }) },
    { what: 'a number as text', body: { ...workbenchSettings(), max_auto_assigned: '5' } },
    { what: 'a number with a fraction', body: { ...workbenchSettings(), menu_wait_seconds: 120.5 } },
    { what: 'a default group without its name', body: { ...workbenchSettings(), default_group: { id: 1 } } },
    { what: 'no default_group at all', body: without('default_group') },
  ]) {
    test(`settings with ${what} are not read`, async ({ page, backend }) => {
      settings.now = { status: 200, body }
      await opened(page, backend)
      await setButton(page).click()
      await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
      await expect(box(page, 'r_max')).toHaveCount(0)
    })
  }

  test('shown only once both are in; no settings within 15 seconds is not read', async ({ page, backend }) => {
    const never = held()
    settings.now = never.reply
    await opened(page, backend)
    await setButton(page).click()
    await settle()
    // The groups are in, the settings not: the bones still.
    expect(groupReads(backend)).toBe(1)
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await expect(box(page, 'r_max')).toHaveCount(0)
    await page.clock.runFor(ANSWER_WAIT - 100)
    await settle()
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await page.clock.runFor(100)
    await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
  })

  // -- assignment: saved ------------------------------------------------------------

  test('saving sends exactly the six, in seconds, with the anti-forgery header and as JSON; once; saved, then unsaved again', async ({
    page,
    backend,
  }) => {
    await openRules(page, backend)
    await expect(barOf(page)).toHaveCount(0)
    await page.getByRole('radio', { name: SET_EN.r_few }).check()
    await expect(barWords(page)).toHaveText(SET_EN.unsaved)
    await expect(discardButton(page)).toBeVisible()
    await box(page, 'r_max').fill('8')
    await box(page, 'r_reply').fill('10')
    await box(page, 'r_idle').fill('45')
    await box(page, 'r_menu').fill('200')
    await dropOf(page).selectOption('2')

    const answer = held()
    saving.now = () => answer.reply
    // Two presses before the page has drawn the first: one request.
    await saveButton(page).evaluate((button: HTMLElement) => {
      button.click()
      button.click()
    })
    await expect(barOf(page).getByRole('button', { name: SET_EN.saving, exact: true })).toBeDisabled()
    await expect(barWords(page)).toHaveText(SET_EN.unsaved)
    await expect(discardButton(page)).toBeDisabled()
    for (const name of ['r_max', 'r_reply', 'r_idle', 'r_menu'] as const) await expect(box(page, name)).toBeDisabled()
    await expect(dropOf(page)).toBeDisabled()
    await expect(page.getByRole('radio', { name: SET_EN.r_turns })).toBeDisabled()
    // Neither another part nor back to the chats meanwhile.
    await expect(partOf(page, 'p_groups')).toBeDisabled()
    await expect(inboxButton(page)).toBeDisabled()
    await settle()
    const sent = backend.calls.filter((call) => call.method === 'PUT' && call.path === SETTINGS)
    expect(sent).toHaveLength(1)
    expect(sent[0].body).toEqual({
      strategy: 'least_busy',
      default_group_id: 2,
      menu_wait_seconds: 200,
      idle_away_seconds: 2700,
      reply_timeout_seconds: 600,
      max_auto_assigned: 8,
    })
    expect(Object.keys(sent[0].body as object)).toHaveLength(6)
    expect(sent[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(sent[0].headers['content-type'].split(';')[0].trim()).toBe('application/json')

    answer.release(settingsAnswer({ strategy: 'least_busy', default_group: { id: 2, name: 'Billing' }, max_auto_assigned: 8, reply_timeout_seconds: 600, idle_away_seconds: 2700, menu_wait_seconds: 200 }))
    const ok = barOf(page).locator('.wb-notice-ok')
    await expect(ok).toHaveText(SET_EN.saved)
    await expect(ok).toHaveAttribute('role', 'status')
    await expect(barOf(page).getByRole('button')).toHaveCount(0)
    await expect(box(page, 'r_max')).toBeEnabled()
    await expect(partOf(page, 'p_groups')).toBeEnabled()
    await expect(inboxButton(page)).toBeEnabled()
    // Changed again: unsaved; changed back to what was saved, the bar goes.
    await box(page, 'r_max').fill('9')
    await expect(barWords(page)).toHaveText(SET_EN.unsaved)
    await box(page, 'r_max').fill('8')
    await expect(barOf(page)).toHaveCount(0)
    expect(saves(backend)).toHaveLength(1)
  })

  test('the answer is what is read now: its numbers shown, and sent back as they came', async ({ page, backend }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    saving.now = once(settingsAnswer({ max_auto_assigned: 7, reply_timeout_seconds: 90 }))
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
    await expect(box(page, 'r_max')).toHaveValue('7')
    await expect(box(page, 'r_reply')).toHaveValue('2')
    await box(page, 'r_menu').fill('90')
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
    expect(saves(backend)[1]).toEqual({
      strategy: 'round_robin',
      default_group_id: 1,
      menu_wait_seconds: 90,
      idle_away_seconds: 1800,
      reply_timeout_seconds: 90,
      max_auto_assigned: 7,
    })
  })

  test('a number not changed is sent back in the seconds read, not as shown', async ({ page, backend }) => {
    settings.now = settingsAnswer({ reply_timeout_seconds: 90, idle_away_seconds: 1830, menu_wait_seconds: 45 })
    await openRules(page, backend)
    await expect(box(page, 'r_reply')).toHaveValue('2')
    await expect(box(page, 'r_idle')).toHaveValue('31')
    // The same number, written otherwise, is no change.
    await box(page, 'r_reply').fill(' 02 ')
    await expect(barOf(page)).toHaveCount(0)
    await box(page, 'r_max').fill('8')
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
    expect(saves(backend)).toEqual([
      {
        strategy: 'round_robin',
        default_group_id: 1,
        menu_wait_seconds: 45,
        idle_away_seconds: 1830,
        reply_timeout_seconds: 90,
        max_auto_assigned: 8,
      },
    ])
  })

  test('with no default group yet the rest is saved, null sent for it', async ({ page, backend }) => {
    settings.now = settingsAnswer({ default_group: null })
    await openRules(page, backend)
    await box(page, 'r_idle').fill('60')
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
    expect(saves(backend)).toEqual([
      {
        strategy: 'round_robin',
        default_group_id: null,
        menu_wait_seconds: 120,
        idle_away_seconds: 3600,
        reply_timeout_seconds: 300,
        max_auto_assigned: 5,
      },
    ])
    await expect(page.getByText(SET_EN.r_need, { exact: true })).toBeVisible()
    // Once one is chosen there is no going back to none.
    await dropOf(page).selectOption('3')
    await expect(dropOf(page).locator('option')).toHaveText(['Bookings', 'Billing', 'Events', 'Weekend team'])
    await expect(page.getByText(SET_EN.r_need)).toHaveCount(0)
  })

  test('changed back to as read, the bar goes: spaces around and zeros in front are no change', async ({ page, backend }) => {
    await openRules(page, backend)
    await box(page, 'r_menu').fill('121')
    await expect(barWords(page)).toHaveText(SET_EN.unsaved)
    await box(page, 'r_menu').fill('  0120 ')
    await expect(barOf(page)).toHaveCount(0)
    await page.getByRole('radio', { name: SET_EN.r_few }).check()
    await expect(barOf(page)).toBeVisible()
    await page.getByRole('radio', { name: SET_EN.r_turns }).check()
    await expect(barOf(page)).toHaveCount(0)
    await dropOf(page).selectOption('4')
    await expect(barOf(page)).toBeVisible()
    await dropOf(page).selectOption('1')
    await expect(barOf(page)).toHaveCount(0)
    // Written badly is a change.
    await box(page, 'r_max').fill('')
    await expect(barWords(page)).toHaveText(SET_EN.unsaved)
    expect(saves(backend)).toHaveLength(0)
  })

  // -- assignment: written badly ------------------------------------------------------

  for (const { name, field, low, high, per } of [
    { name: 'r_max', field: 'max_auto_assigned', low: 1, high: 50, per: 1 },
    { name: 'r_reply', field: 'reply_timeout_seconds', low: 1, high: 60, per: 60 },
    { name: 'r_idle', field: 'idle_away_seconds', low: 5, high: 120, per: 60 },
    { name: 'r_menu', field: 'menu_wait_seconds', low: 30, high: 600, per: 1 },
  ] as const) {
    test(`${name}: ${low - 1}, ${high + 1}, empty, a fraction, a minus and full-width digits are marked and not sent; ${low} and ${high} are right`, async ({
      page,
      backend,
    }) => {
      await openRules(page, backend)
      const input = box(page, name)
      const wrong = settingRow(page, name).locator('.wb-set-wrong')
      for (const bad of [String(low - 1), String(high + 1), '', '   ', `${low}.5`, `-${low}`, `+${low}`, fullWidth(String(low))]) {
        await input.fill(bad)
        await saveButton(page).click()
        await expect(wrong).toHaveText(rangeOf(low, high))
        await expect(wrong).toHaveCSS('color', rgb(LIGHT['--wb-error']))
        await expect(input).toHaveAttribute('aria-invalid', 'true')
        await expect(input).toBeFocused()
        await expect(barWords(page)).toHaveText(SET_EN.fix)
        await expect(barWords(page)).toHaveAttribute('role', 'alert')
        // Put right: the red goes at once, and the bar says unsaved again.
        await input.fill(String(low))
        await expect(wrong).toHaveCount(0)
        await expect(input).not.toHaveAttribute('aria-invalid', /.*/)
        await expect(barWords(page)).toHaveText(SET_EN.unsaved)
      }
      await settle()
      expect(saves(backend)).toHaveLength(0)
      await input.fill(String(high))
      await saveButton(page).click()
      await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
      expect((saves(backend)[0] as Record<string, number>)[field]).toBe(high * per)
    })
  }

  test('several written badly: each marked, the focus on the first; one put right loses its red; one written badly later waits for the next Save', async ({
    page,
    backend,
  }) => {
    await page.setViewportSize({ width: 1280, height: 600 })
    await openRules(page, backend)
    await box(page, 'r_menu').fill('9999')
    await box(page, 'r_max').fill('0')
    await saveButton(page).click()
    await expect(box(page, 'r_max')).toBeFocused()
    await expect(settingRow(page, 'r_max').locator('.wb-set-wrong')).toHaveText(rangeOf(1, 50))
    await expect(settingRow(page, 'r_menu').locator('.wb-set-wrong')).toHaveText(rangeOf(30, 600))
    await expect(page.locator('.wb-set-wrong')).toHaveCount(2)

    await box(page, 'r_max').fill('3')
    await expect(page.locator('.wb-set-wrong')).toHaveCount(1)
    await expect(barWords(page)).toHaveText(SET_EN.fix)
    // Written badly after Save: not marked yet.
    await box(page, 'r_idle').fill('1')
    await expect(box(page, 'r_idle')).not.toHaveAttribute('aria-invalid', /.*/)
    await box(page, 'r_menu').fill('300')
    await expect(page.locator('.wb-set-wrong')).toHaveCount(0)
    await expect(barWords(page)).toHaveText(SET_EN.unsaved)
    await saveButton(page).click()
    await expect(box(page, 'r_idle')).toBeFocused()
    await expect(settingRow(page, 'r_idle').locator('.wb-set-wrong')).toHaveText(rangeOf(5, 120))
    await settle()
    expect(saves(backend)).toHaveLength(0)

    // Discard: back to what was read, nothing marked, no bar.
    await discardButton(page).click()
    await expect(box(page, 'r_max')).toHaveValue('5')
    await expect(box(page, 'r_idle')).toHaveValue('30')
    await expect(box(page, 'r_menu')).toHaveValue('120')
    await expect(page.locator('.wb-set-wrong')).toHaveCount(0)
    await expect(page.locator('[aria-invalid="true"]')).toHaveCount(0)
    await expect(barOf(page)).toHaveCount(0)
  })

  // -- assignment: not saved ------------------------------------------------------

  for (const { what, reply } of [
    { what: 'a 503', reply: UNREACHABLE },
    { what: 'no network', reply: { offline: true } as Reply },
    { what: 'a 422', reply: { status: 422, body: { detail: 'invalid_request' } } as Reply },
    { what: 'a 200 not understood', reply: { status: 200, body: { saved: true } } as Reply },
    { what: 'a 409 of another kind', reply: { status: 409, body: { detail: 'conflict' } } as Reply },
  ]) {
    test(`${what}: not_kept, the changes kept, and Save again saves them`, async ({ page, backend }) => {
      await openRules(page, backend)
      await box(page, 'r_max').fill('8')
      await dropOf(page).selectOption('3')
      saving.now = once(reply)
      await saveButton(page).click()
      await expect(barWords(page)).toHaveText(SET_EN.not_kept)
      await expect(barWords(page)).toHaveCSS('color', rgb(LIGHT['--wb-error']))
      await expect(box(page, 'r_max')).toHaveValue('8')
      await expect(dropOf(page)).toHaveValue('3')
      await expect(saveButton(page)).toBeEnabled()
      await saveButton(page).click()
      await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
      expect(saves(backend)).toHaveLength(2)
      expect(saves(backend)[1]).toEqual(saves(backend)[0])
    })
  }

  test('no answer within 15 seconds: not_kept, the changes kept, Save again', async ({ page, backend }) => {
    await openRules(page, backend)
    await box(page, 'r_reply').fill('7')
    const never = held()
    saving.now = once(never.reply)
    await saveButton(page).click()
    await expect(barOf(page).getByRole('button', { name: SET_EN.saving, exact: true })).toBeVisible()
    await page.clock.runFor(ANSWER_WAIT - 100)
    await settle()
    await expect(barOf(page).getByRole('button', { name: SET_EN.saving, exact: true })).toBeVisible()
    await page.clock.runFor(100)
    await expect(barWords(page)).toHaveText(SET_EN.not_kept)
    await expect(box(page, 'r_reply')).toHaveValue('7')
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
  })

  test('the group chosen was just deleted: r_gone, fix, and nothing sent until another is chosen', async ({ page, backend }) => {
    await openRules(page, backend)
    await dropOf(page).selectOption('2')
    saving.now = once({ status: 404, body: { detail: 'group_not_found' } })
    groups.now = groupsOf(WORKBENCH_GROUPS.filter((group) => group.id !== 2))
    await saveButton(page).click()
    const gone = page.getByText(SET_EN.r_gone, { exact: true })
    await expect(gone).toBeVisible()
    await expect(gone).toHaveCSS('color', rgb(LIGHT['--wb-error']))
    await expect(dropOf(page)).toHaveValue('')
    await expect(dropOf(page)).toHaveAttribute('aria-invalid', 'true')
    await expect(dropOf(page).locator('option:checked')).toHaveText(SET_EN.r_pick)
    await expect(dropOf(page).locator('option:not([disabled])')).toHaveText(['Bookings', 'Events', 'Weekend team'])
    await expect(barWords(page)).toHaveText(SET_EN.fix)
    // Both read again.
    expect(settingsReads(backend)).toBe(2)
    expect(groupReads(backend)).toBe(2)

    await saveButton(page).click()
    await expect(dropOf(page)).toBeFocused()
    await settle()
    expect(saves(backend)).toHaveLength(1)

    await dropOf(page).selectOption('3')
    await expect(gone).toHaveCount(0)
    await expect(barWords(page)).toHaveText(SET_EN.unsaved)
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
    expect((saves(backend)[1] as WorkbenchSettingsFields).default_group_id).toBe(3)
  })

  test('the group chosen was just deleted, then Discard: what was read again, and no bar', async ({ page, backend }) => {
    await openRules(page, backend)
    await dropOf(page).selectOption('2')
    saving.now = once({ status: 404, body: { detail: 'group_not_found' } })
    groups.now = groupsOf(WORKBENCH_GROUPS.filter((group) => group.id !== 2))
    await saveButton(page).click()
    await expect(page.getByText(SET_EN.r_gone, { exact: true })).toBeVisible()
    await discardButton(page).click()
    await expect(page.getByText(SET_EN.r_gone)).toHaveCount(0)
    await expect(dropOf(page)).toHaveValue('1')
    await expect(barOf(page)).toHaveCount(0)
  })

  test('someone changed the default group and deleted the one before: the new one shown, the changes kept; Save again saves; Discard keeps the new one', async ({
    page,
    backend,
  }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    saving.now = once({ status: 404, body: { detail: 'group_not_found' } })
    settings.now = settingsAnswer({ default_group: { id: 3, name: 'Events' } })
    groups.now = groupsOf([
      workbenchGroup(2, 'Billing'),
      workbenchGroup(3, 'Events', { default: true }),
      workbenchGroup(4, 'Weekend team'),
    ])
    await saveButton(page).click()
    await expect(barWords(page)).toHaveText(SET_EN.not_kept)
    await expect(dropOf(page)).toHaveValue('3')
    await expect(dropOf(page).locator('option')).toHaveText(['Billing', 'Events', 'Weekend team'])
    await expect(box(page, 'r_max')).toHaveValue('8')
    await expect(page.getByText(SET_EN.r_gone)).toHaveCount(0)

    // Discard: back to what was just read, its default group the new one.
    await discardButton(page).click()
    await expect(box(page, 'r_max')).toHaveValue('5')
    await expect(dropOf(page)).toHaveValue('3')
    await expect(barOf(page)).toHaveCount(0)

    await box(page, 'r_max').fill('8')
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
    expect(saves(backend)[1]).toEqual({
      strategy: 'round_robin',
      default_group_id: 3,
      menu_wait_seconds: 120,
      idle_away_seconds: 1800,
      reply_timeout_seconds: 300,
      max_auto_assigned: 8,
    })
  })

  test('default_group_required: someone chose a default group meanwhile; it is shown, the changes kept, Save again saves', async ({
    page,
    backend,
  }) => {
    settings.now = settingsAnswer({ default_group: null })
    await openRules(page, backend)
    await box(page, 'r_menu').fill('60')
    await expect(page.getByText(SET_EN.r_need, { exact: true })).toBeVisible()
    saving.now = once({ status: 409, body: { detail: 'default_group_required' } })
    settings.now = settingsAnswer()
    await saveButton(page).click()
    await expect(barWords(page)).toHaveText(SET_EN.not_kept)
    await expect(dropOf(page)).toHaveValue('1')
    await expect(box(page, 'r_menu')).toHaveValue('60')
    await expect(page.getByText(SET_EN.r_need)).toHaveCount(0)
    expect((saves(backend)[0] as WorkbenchSettingsFields).default_group_id).toBeNull()
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
    expect(saves(backend)[1]).toEqual({
      strategy: 'round_robin',
      default_group_id: 1,
      menu_wait_seconds: 60,
      idle_away_seconds: 1800,
      reply_timeout_seconds: 300,
      max_auto_assigned: 5,
    })
  })

  test('read again with nothing changed left: the bar goes', async ({ page, backend }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    saving.now = once({ status: 404, body: { detail: 'group_not_found' } })
    settings.now = settingsAnswer({ max_auto_assigned: 8, default_group: { id: 3, name: 'Events' } })
    await saveButton(page).click()
    await expect(dropOf(page)).toHaveValue('3')
    await expect(barOf(page)).toHaveCount(0)
    await expect(box(page, 'r_max')).toHaveValue('8')
  })

  test('not read again: nothing changes, not_kept', async ({ page, backend }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    await dropOf(page).selectOption('2')
    saving.now = once({ status: 404, body: { detail: 'group_not_found' } })
    settings.now = UNREACHABLE
    await saveButton(page).click()
    await expect(barWords(page)).toHaveText(SET_EN.not_kept)
    await expect(dropOf(page)).toHaveValue('2')
    await expect(box(page, 'r_max')).toHaveValue('8')
    await expect(page.getByText(SET_EN.r_gone)).toHaveCount(0)
    expect(settingsReads(backend)).toBe(2)
  })

  test('a 401 while saving goes to the sign-in, asking nothing', async ({ page, backend }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    saving.now = () => ({ status: 401, body: { detail: 'not_authenticated' } })
    await saveButton(page).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.locator('dialog')).toHaveCount(0)
  })

  // -- leaving with changes not saved ------------------------------------------------

  const WAYS: {
    name: string
    setup?: (backend: FakeBackend) => void
    go: (page: Page) => Promise<void>
    there: (page: Page) => Promise<void>
  }[] = [
    {
      name: 'another part',
      go: (page) => partOf(page, 'p_groups').click(),
      there: async (page) => {
        await expect(cards(page)).toHaveCount(4)
        await expect(partOf(page, 'p_groups')).toHaveAttribute('aria-current', 'true')
      },
    },
    {
      name: 'back to the chats',
      go: (page) => inboxButton(page).click(),
      there: async (page) => {
        await expect(settingsOf(page)).toHaveCount(0)
        await expect(inboxButton(page)).toHaveAttribute('aria-current', 'page')
      },
    },
    {
      name: 'changing the password',
      go: (page) => page.getByRole('button', { name: EN.ch_h, exact: true }).click(),
      there: (page) => expect(page.getByRole('heading', { name: EN.ch_h })).toBeVisible(),
    },
    {
      name: 'signing out',
      setup: (backend) => backend.on('DELETE', SESSION, () => DONE),
      go: (page) => page.getByRole('button', { name: EN.out, exact: true }).click(),
      there: (page) => expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible(),
    },
    {
      name: 'an alert with a conversation',
      setup: (backend) => alertWithChat(backend),
      go: (page) => pressAlert(page),
      there: async (page) => {
        await expect(settingsOf(page)).toHaveCount(0)
        await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000103')
      },
    },
  ]

  for (const way of WAYS) {
    test(`${way.name} with changes not saved asks first: keep editing, Esc and close stay; leave goes`, async ({
      page,
      backend,
    }) => {
      way.setup?.(backend)
      await openRules(page, backend)
      await box(page, 'r_max').fill('8')
      const ask = leaveAsk(page)
      for (const stay of [
        () => ask.getByRole('button', { name: SET_EN.stay, exact: true }).click(),
        () => page.keyboard.press('Escape'),
        () => ask.getByRole('button', { name: IN_EN.close, exact: true }).click(),
      ]) {
        await way.go(page)
        await expect(ask).toBeVisible()
        await expect(ask.getByRole('heading', { name: SET_EN.leave_h })).toBeVisible()
        await expect(ask.getByText(SET_EN.leave_sub, { exact: true })).toBeVisible()
        await stay()
        await expect(ask).toHaveCount(0)
        await expect(box(page, 'r_max')).toHaveValue('8')
        await expect(barWords(page)).toHaveText(SET_EN.unsaved)
        await expect(partOf(page, 'p_rules')).toHaveAttribute('aria-current', 'true')
      }
      await way.go(page)
      const leave = ask.getByRole('button', { name: SET_EN.leave, exact: true })
      await expect(leave).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
      await leave.click()
      await expect(ask).toHaveCount(0)
      await way.there(page)
      expect(saves(backend)).toHaveLength(0)
    })

    test(`${way.name} with nothing changed asks nothing`, async ({ page, backend }) => {
      way.setup?.(backend)
      await openRules(page, backend)
      await way.go(page)
      await way.there(page)
      await expect(leaveAsk(page)).toHaveCount(0)
    })
  }

  test('closing or reloading the tab is the browser’s own question, and only with changes', async ({ page, backend }) => {
    await openRules(page, backend)
    expect(await wouldAsk(page)).toBe(false)
    await box(page, 'r_max').fill('8')
    expect(await wouldAsk(page)).toBe(true)
    await box(page, 'r_max').fill('5')
    expect(await wouldAsk(page)).toBe(false)
    await box(page, 'r_max').fill('8')
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
    expect(await wouldAsk(page)).toBe(false)
  })

  test('asked while saving: once saved, the question closes itself and on it goes', async ({ page, backend }) => {
    backend.on('DELETE', SESSION, () => DONE)
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    const answer = held()
    saving.now = () => answer.reply
    await saveButton(page).click()
    await expect(barOf(page).getByRole('button', { name: SET_EN.saving, exact: true })).toBeVisible()
    await page.getByRole('button', { name: EN.out, exact: true }).click()
    await expect(leaveAsk(page)).toBeVisible()
    answer.release(settingsAnswer({ max_auto_assigned: 8 }))
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(leaveAsk(page)).toHaveCount(0)
    expect(backend.calls.filter((call) => call.method === 'DELETE' && call.path === SESSION)).toHaveLength(1)
  })

  test('asked while saving: not saved, the question stays for the person to answer', async ({ page, backend }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    const answer = held()
    saving.now = () => answer.reply
    await saveButton(page).click()
    await page.getByRole('button', { name: EN.ch_h, exact: true }).click()
    await expect(leaveAsk(page)).toBeVisible()
    answer.release(UNREACHABLE)
    await settle()
    await expect(leaveAsk(page)).toBeVisible()
    await leaveAsk(page).getByRole('button', { name: SET_EN.stay, exact: true }).click()
    await expect(barWords(page)).toHaveText(SET_EN.not_kept)
    await expect(box(page, 'r_max')).toHaveValue('8')
  })

  test('asked while saving: no longer a supervisor, the question goes and settings-not-lead is shown', async ({
    page,
    backend,
  }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    const answer = held()
    saving.now = () => answer.reply
    await saveButton(page).click()
    await page.getByRole('button', { name: EN.ch_h, exact: true }).click()
    await expect(leaveAsk(page)).toBeVisible()
    backend.on('GET', SESSION, () => AGENT)
    answer.release({ status: 403, body: { detail: 'supervisor_only' } })
    await expect(page.getByRole('heading', { name: SET_EN.not_lead, exact: true })).toBeVisible()
    await expect(leaveAsk(page)).toHaveCount(0)
  })

  test('gone to change the password while saving: the answer that comes after does nothing', async ({ page, backend }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    const answer = held()
    saving.now = () => answer.reply
    await saveButton(page).click()
    await page.getByRole('button', { name: EN.ch_h, exact: true }).click()
    await leaveAsk(page).getByRole('button', { name: SET_EN.leave, exact: true }).click()
    await expect(page.getByRole('heading', { name: EN.ch_h })).toBeVisible()
    answer.release({ status: 401, body: { detail: 'not_authenticated' } })
    await settle()
    await expect(page.getByRole('heading', { name: EN.ch_h })).toBeVisible()
    await expect(page.getByRole('heading', { name: EN.in_h })).toHaveCount(0)
  })

  // -- no longer a supervisor, and the anti-forgery token --------------------------

  for (const { what, session } of [
    { what: 'a colleague now', session: AGENT },
    { what: 'the session not read', session: UNREACHABLE },
  ]) {
    test(`supervisor_only, ${what}: settings-not-lead, a colleague's header, back to the chats`, async ({ page, backend }) => {
      await openRules(page, backend)
      await box(page, 'r_max').fill('8')
      saving.now = () => ({ status: 403, body: { detail: 'supervisor_only' } })
      backend.on('GET', SESSION, () => session)
      await saveButton(page).click()
      await expect(page.getByRole('heading', { name: SET_EN.not_lead, exact: true })).toBeVisible()
      await expect(page.getByText(SET_EN.not_lead_sub, { exact: true })).toBeVisible()
      await expect(page.locator('.wb-set-side')).toHaveCount(0)
      await expect(box(page, 'r_max')).toHaveCount(0)
      await expect(leaveAsk(page)).toHaveCount(0)
      // The header a colleague's: no way into the settings.
      await expect(page.locator('.wb-pages')).toHaveCount(0)
      await expect(setButton(page)).toHaveCount(0)
      await expect(page.locator('.wb-page-name')).toHaveText(EN.inbox)
      await expect(page.locator('.wb-home-bar .wb-role')).toHaveText(EN.agent)
      await expect(page.locator('.wb-desk')).toHaveAttribute('inert', '')
      expect(await wouldAsk(page)).toBe(false)

      await page.getByRole('button', { name: IN_EN.back, exact: true }).click()
      await expect(page.getByRole('heading', { name: SET_EN.not_lead })).toHaveCount(0)
      await expect(page.locator('.wb-desk')).not.toHaveAttribute('inert', /.*/)
      await listed(page)
      await expect(setButton(page)).toHaveCount(0)
      expect(saves(backend)).toHaveLength(1)
    })
  }

  test('supervisor_only, still a supervisor when read again: not_kept, the changes kept, Save again saves', async ({
    page,
    backend,
  }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    saving.now = once({ status: 403, body: { detail: 'supervisor_only' } })
    const before = backend.calls.filter((call) => call.path === SESSION).length
    await saveButton(page).click()
    await expect(barWords(page)).toHaveText(SET_EN.not_kept)
    expect(backend.calls.filter((call) => call.path === SESSION).length).toBe(before + 1)
    await expect(setButton(page)).toHaveAttribute('aria-current', 'page')
    await expect(box(page, 'r_max')).toHaveValue('8')
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
  })

  test('the anti-forgery token not the session’s: the same person’s new one taken, not saved for them, the changes kept; Save again saves', async ({
    page,
    backend,
  }) => {
    await openRules(page, backend)
    await box(page, 'r_max').fill('8')
    // Signed in again in another tab: a new token.
    backend.csrfToken = 'renewed-token'
    backend.on('GET', SESSION, () => ({ status: 200, body: { ...WORKBENCH_SESSION, role: 'supervisor', csrf_token: 'renewed-token' } }))
    await saveButton(page).click()
    await expect(barWords(page)).toHaveText(SET_EN.not_kept)
    await expect(box(page, 'r_max')).toHaveValue('8')
    await settle()
    // Not sent again behind their back.
    expect(saves(backend)).toHaveLength(1)
    await saveButton(page).click()
    await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
    const sent = backend.calls.filter((call) => call.method === 'PUT' && call.path === SETTINGS)
    expect(sent.map((call) => call.headers['x-csrf-token'])).toEqual([WORKBENCH_SESSION.csrf_token, 'renewed-token'])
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

      const back = page.getByRole('button', { name: IN_EN.back, exact: true })
      await expect(back).toBeFocused()
      await expect(box(page, 'r_max')).toHaveValue('5')
      await expect(page.getByRole('heading', { level: 1, name: SET_EN.set, exact: true })).toBeVisible()
      const head = (await page.locator('.wb-settings header').boundingBox())!
      const top = (await page.locator('.wb-page').boundingBox())!
      expect(Math.abs(head.y - top.y)).toBeLessThan(1)
      expect(head.width).toBe(375)
      const parts = page.getByRole('group', { name: SET_EN.set, exact: true })
      await expect(parts.getByRole('button')).toHaveText([SET_EN.p_rules, SET_EN.p_groups])
      await expect(parts.getByRole('button', { name: SET_EN.p_rules })).toHaveAttribute('aria-pressed', 'true')
      await expect(parts.getByRole('button', { name: SET_EN.p_groups })).toHaveAttribute('aria-pressed', 'false')
      // The part's name is the row's: no second heading for it.
      await expect(page.getByRole('heading', { level: 2, name: SET_EN.p_rules })).toHaveCount(0)
      await expect(page.getByText(SET_EN.r_sub, { exact: true })).toBeVisible()
      await fitsAcross(page)

      await parts.getByRole('button', { name: SET_EN.p_groups }).click()
      await expect(cards(page)).toHaveCount(4)
      await expect(parts.getByRole('button', { name: SET_EN.p_groups })).toHaveAttribute('aria-pressed', 'true')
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
      expect(groupReads(backend)).toBe(2)
    })

    test('back with changes not saved asks first; the changes stay when widened and narrowed again', async ({ page, backend }) => {
      await opened(page, backend)
      await accountButton(page).click()
      await menuOf(page).getByRole('button', { name: SET_EN.set, exact: true }).click()
      await box(page, 'r_max').fill('8')
      await dropOf(page).selectOption('3')

      await page.setViewportSize({ width: 1280, height: 800 })
      await expect(page.locator('.wb-set-side')).toBeVisible()
      await expect(box(page, 'r_max')).toHaveValue('8')
      await expect(dropOf(page)).toHaveValue('3')
      await expect(barWords(page)).toHaveText(SET_EN.unsaved)
      await page.setViewportSize({ width: 375, height: 812 })
      await expect(page.locator('.wb-set-parts')).toBeVisible()
      await expect(box(page, 'r_max')).toHaveValue('8')
      await expect(dropOf(page)).toHaveValue('3')
      // Read once: not read again for the width.
      expect(settingsReads(backend)).toBe(1)

      const back = page.getByRole('button', { name: IN_EN.back, exact: true })
      await back.click()
      await expect(leaveAsk(page)).toBeVisible()
      // Against the bottom edge.
      const sheet = (await leaveAsk(page).boundingBox())!
      expect(Math.abs(sheet.y + sheet.height - 812)).toBeLessThan(1)
      await oneLine(page, '.wb-leave')
      await leaveAsk(page).getByRole('button', { name: SET_EN.stay, exact: true }).click()
      await expect(box(page, 'r_max')).toHaveValue('8')
      await back.click()
      await leaveAsk(page).getByRole('button', { name: SET_EN.leave, exact: true }).click()
      await expect(settingsOf(page)).toHaveCount(0)
      await listed(page)
    })

    test('saving: the back button and the other part are off meanwhile', async ({ page, backend }) => {
      await opened(page, backend)
      await accountButton(page).click()
      await menuOf(page).getByRole('button', { name: SET_EN.set, exact: true }).click()
      await box(page, 'r_max').fill('8')
      const answer = held()
      saving.now = () => answer.reply
      await saveButton(page).click()
      await expect(page.getByRole('button', { name: IN_EN.back, exact: true })).toBeDisabled()
      await expect(partOf(page, 'p_groups')).toBeDisabled()
      await fitsAcross(page)
      await oneLine(page, '.wb-set-bar')
      answer.release(settingsAnswer({ max_auto_assigned: 8 }))
      await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
      await expect(page.getByRole('button', { name: IN_EN.back, exact: true })).toBeEnabled()
      await fitsAcross(page)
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
        settings.now = settingsAnswer({ default_group: { id: 1, name: long } })
        await opened(page, backend)
        if (zh) {
          await accountButton(page, LONG).click()
          await menuOf(page).getByRole('button', { name: '中文', exact: true }).click()
          await menuOf(page, true).getByRole('button', { name: IN_ZH.close, exact: true }).click()
          await expect(page.locator('dialog')).toHaveCount(0)
        }
        const words = zh ? SET_ZH : SET_EN
        await accountButton(page, LONG, zh).click()
        await menuOf(page, zh).getByRole('button', { name: words.set, exact: true }).click()

        // Assignment, the long default group chosen.
        await expect(box(page, 'r_max', zh)).toHaveValue('5')
        await expect(dropOf(page, zh)).toHaveValue('1')
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
        const fits = () =>
          page
            .locator('.wb-set-pane .wb-set-card, .wb-drop, .wb-set-bar')
            .evaluateAll((items) => items.every((item) => item.getBoundingClientRect().right <= document.documentElement.clientWidth))
        expect(await fits()).toBe(true)
        // Written badly, with the bar.
        await box(page, 'r_max', zh).fill('80')
        await saveButton(page, zh).click()
        await expect(page.getByText(rangeOf(1, 50, zh), { exact: true })).toBeVisible()
        await expect(barWords(page)).toHaveText(words.fix)
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
        expect(await fits()).toBe(true)
        // The question to leave.
        await page.getByRole('button', { name: (zh ? IN_ZH : IN_EN).back, exact: true }).click()
        await expect(leaveAsk(page, zh)).toBeVisible()
        await oneLine(page, '.wb-leave')
        await leaveAsk(page, zh).getByRole('button', { name: words.leave, exact: true }).click()

        // The groups.
        await accountButton(page, LONG, zh).click()
        await menuOf(page, zh).getByRole('button', { name: words.set, exact: true }).click()
        await partOf(page, 'p_groups', zh).click()
        await expect(cards(page)).toHaveCount(2)
        await expect(cards(page).nth(0).locator('.wb-role')).toHaveText(words.g_default)
        await expect(cards(page).nth(1).locator('p')).toHaveText(words.g_none)
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
        for (const each of await cards(page).all()) {
          const fitsCard = await each.evaluate((card) => card.getBoundingClientRect().right <= document.documentElement.clientWidth)
          expect(fitsCard).toBe(true)
        }

        // Read and not read fit too.
        await page.getByRole('button', { name: (zh ? IN_ZH : IN_EN).back, exact: true }).click()
        groups.now = UNREACHABLE
        await accountButton(page, LONG, zh).click()
        await menuOf(page, zh).getByRole('button', { name: words.set, exact: true }).click()
        await expect(page.getByRole('heading', { name: words.set_bad, exact: true })).toBeVisible()
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
        await partOf(page, 'p_groups', zh).click()
        await expect(page.getByRole('heading', { name: words.set_bad, exact: true })).toBeVisible()
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
      })
    }
  })
})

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
