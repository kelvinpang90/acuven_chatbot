import { readFileSync } from 'node:fs'
import type { Page, Request } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../src/i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import { WORKBENCH_SETTINGS_TEXT } from '../src/i18n/workbenchSettings'
import type {
  CategoryChange,
  WorkbenchCategory,
  WorkbenchGroup,
  WorkbenchMember,
  WorkbenchSettingsFields,
} from '../src/workbenchApi'
import {
  WORKBENCH_GROUPS,
  WORKBENCH_LIST,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  WORKBENCH_TEAM,
  WORKBENCH_TOPICS,
  workbenchCategory,
  workbenchChanges,
  workbenchDetail,
  workbenchGroup,
  workbenchGroupMember,
  workbenchMessage,
  workbenchMoment,
  workbenchNotice,
  workbenchSettings,
  workbenchTeamMember,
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
// settings-group-gone-phone, settings-leave-phone and settings-not-lead. Since
// CHAT-TASK-122 the groups read with the categories, and created, renamed and
// deleted, held to the boards groups-new, groups-new-phone, groups-delete,
// groups-delete-default and groups-delete-topics-phone. Since CHAT-TASK-123 a
// group's members, read with the team and given whole, held to the boards
// groups-people, groups-people-phone, transfer-loading and transfer-failed. Since
// CHAT-TASK-124 the topics, read with the groups, created, changed, deleted and
// put in order, held to the boards topics-desktop, topics-desktop-zh,
// topics-phone, topics-phone-zh, topics-new, topics-edit-phone, topics-wrong,
// topics-empty, topics-full-phone, topics-delete and topics-order-failed. The
// time moves only when a test moves it, by Playwright's clock.

const SESSION = '/api/workbench/session'
const CONVERSATIONS = '/api/workbench/conversations'
const CHANGES = '/api/workbench/changes'
const GROUPS = '/api/workbench/groups'
const CATEGORIES = '/api/workbench/categories'
const SETTINGS = '/api/workbench/settings'
const NOTICES = '/api/workbench/notices'
const TEAM = '/api/workbench/team'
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

/** The board groups-delete-topics-phone's: one topic, going to Billing. */
const CATEGORY_LIST = [workbenchCategory(1, 'Bills and refunds', { id: 2, name: 'Billing' })]

function categoriesOf(categories: object[] = CATEGORY_LIST): Reply {
  return { status: 200, body: { categories } }
}

function teamOf(members: WorkbenchMember[] = WORKBENCH_TEAM): Reply {
  return { status: 200, body: { members } }
}

function membersPath(id: number): string {
  return `${GROUPS}/${id}/members`
}

/** What PUT /groups/{id}/members answers when it saves: the group as read, its members those sent, named as the boards name them. */
function membersEcho(request: Request, id: number): Reply {
  const sent = (request.postDataJSON() as { account_ids: number[] }).account_ids
  const before = WORKBENCH_GROUPS.find((each) => each.id === id) ?? workbenchGroup(id, 'Night shift')
  const known = [
    ...WORKBENCH_TEAM.map((member) => workbenchGroupMember(member.id, member.username)),
    ...WORKBENCH_GROUPS.flatMap((group) => group.members),
  ]
  return { status: 200, body: { ...before, members: sent.map((each) => known.find((member) => member.id === each)!) } }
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

function categoryReads(backend: FakeBackend): number {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === CATEGORIES).length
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
function partOf(page: Page, part: 'p_rules' | 'p_groups' | 'p_topics', zh = false) {
  return page
    .locator('.wb-set-side, .wb-set-parts')
    .getByRole('button', { name: (zh ? SET_ZH : SET_EN)[part], exact: true })
}

/** Into the settings, and on to the groups. */
async function openGroups(page: Page, zh = false) {
  await setButton(page, zh).click()
  await partOf(page, 'p_groups', zh).click()
}

function newButton(page: Page, zh = false) {
  return page.locator('.wb-set-intro').getByRole('button', { name: (zh ? SET_ZH : SET_EN).g_new, exact: true })
}

function cardOf(page: Page, id: number) {
  return page.locator(`.wb-settings .wb-thing[data-group="${id}"]`)
}

/** A card's button: g_members, g_rename or del. */
function cardButton(page: Page, id: number, key: 'g_members' | 'g_rename' | 'del', zh = false) {
  return cardOf(page, id).getByRole('button', { name: (zh ? SET_ZH : SET_EN)[key], exact: true })
}

/** A group's dialog, by its title. */
function askOf(page: Page, title: string) {
  return page.getByRole('dialog', { name: title, exact: true })
}

function nameBox(page: Page, zh = false) {
  return page.locator('.wb-group-ask').getByRole('textbox', { name: (zh ? SET_ZH : SET_EN).g_name, exact: true })
}

/** A button among the dialog's own at its foot. */
function endButton(page: Page, name: string) {
  return page.locator('.wb-group-ask .wb-ends').getByRole('button', { name, exact: true })
}

function filledIn(words: string, fill: Record<string, string>): string {
  return words.replace(/\{(\w+)\}/g, (all, key: string) => fill[key] ?? all)
}

/** The dialog to choose who is in the group named `group`. */
function membersAsk(page: Page, group: string, zh = false) {
  return askOf(page, filledIn((zh ? SET_ZH : SET_EN).g_mem_h, { group }))
}

/** The colleagues listed to tick, in order: what each says, whether Acuven's, what is beside it, whether ticked. */
function shownPeople(page: Page): Promise<[string, boolean, string | null, boolean][]> {
  return page.locator('.wb-group-ask .wb-picks label').evaluateAll((items) =>
    items.map((item): [string, boolean, string | null, boolean] => [
      item.querySelector('.wb-pick-name > span:first-child')?.textContent ?? '',
      item.querySelector('.wb-staff')?.textContent === 'Acuven',
      item.querySelector('.wb-pick-is')?.textContent ?? null,
      (item.querySelector('input') as HTMLInputElement).checked,
    ]),
  )
}

/** The checkbox of the account `id` in the members' dialog. */
function tickOf(page: Page, id: number) {
  return page.locator(`.wb-group-ask .wb-picks [data-account="${id}"] input[type="checkbox"]`)
}

/** The members given to the group `id` so far, oldest first. */
function memberSaves(backend: FakeBackend, id: number) {
  return backend.calls.filter((call) => call.method === 'PUT' && call.path === membersPath(id))
}

function teamReads(backend: FakeBackend): number {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === TEAM).length
}

/** The members' dialog closed with Cancel, before anything was ticked. */
async function closeMembers(page: Page, zh = false) {
  await endButton(page, common(zh).cancel).click()
  await expect(page.locator('.wb-group-ask')).toHaveCount(0)
}

function creates(backend: FakeBackend) {
  return backend.calls.filter((call) => call.method === 'POST' && call.path === GROUPS)
}

/** The changes of one group made so far: PATCH or DELETE. */
function changesOf(backend: FakeBackend, method: 'PATCH' | 'DELETE', id: number) {
  return backend.calls.filter((call) => call.method === method && call.path === `${GROUPS}/${id}`)
}

/** Neither the page nor the group's dialog scrolls sideways, and the dialog is within the screen. */
async function dialogFits(page: Page) {
  await fitsAcross(page)
  const dialog = await page.locator('.wb-group-ask').evaluate((element) => ({
    across: element.scrollWidth - element.clientWidth,
    right: element.getBoundingClientRect().right,
    width: document.documentElement.clientWidth,
  }))
  expect(dialog.across).toBe(0)
  expect(dialog.right).toBeLessThanOrEqual(dialog.width + 0.5)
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

// -- the topics (CHAT-TASK-124) -------------------------------------------------

/** Into the settings, and on to the topics. */
async function openTopics(page: Page, zh = false) {
  await setButton(page, zh).click()
  await partOf(page, 'p_topics', zh).click()
}

function topicPath(id: number): string {
  return `${CATEGORIES}/${id}`
}

function topicCards(page: Page) {
  return page.locator('.wb-settings .wb-thing[data-topic]')
}

function topicCard(page: Page, id: number) {
  return page.locator(`.wb-settings .wb-thing[data-topic="${id}"]`)
}

/** A topic card's Edit or Delete. */
function topicButton(page: Page, id: number, key: 'edit' | 'del', zh = false) {
  return topicCard(page, id).locator('.wb-does').getByRole('button', { name: (zh ? SET_ZH : SET_EN)[key], exact: true })
}

/** The arrow that moves the topic named `name` up or down. */
function arrowOf(page: Page, name: string, dir: 'up' | 'down', zh = false) {
  const words = zh ? SET_ZH : SET_EN
  return page.getByRole('button', { name: filledIn(dir === 'up' ? words.t_up : words.t_down, { topic: name }), exact: true })
}

function newTopic(page: Page, zh = false) {
  return page.locator('.wb-set-intro').getByRole('button', { name: (zh ? SET_ZH : SET_EN).t_new, exact: true })
}

function topicName(page: Page, zh = false) {
  return page.locator('.wb-group-ask').getByRole('textbox', { name: (zh ? SET_ZH : SET_EN).t_name, exact: true })
}

function topicDescription(page: Page, zh = false) {
  return page.locator('.wb-group-ask').getByRole('textbox', { name: (zh ? SET_ZH : SET_EN).t_desc, exact: true })
}

function topicGroup(page: Page, zh = false) {
  return page.locator('.wb-group-ask').getByRole('combobox', { name: (zh ? SET_ZH : SET_EN).t_group, exact: true })
}

/** The dialog's counts: the name's, then the description's. */
function countsOf(page: Page) {
  return page.locator('.wb-group-ask .wb-tally')
}

function topicCreates(backend: FakeBackend) {
  return backend.calls.filter((call) => call.method === 'POST' && call.path === CATEGORIES)
}

/** The topics' PATCHes so far, oldest first: the topic's id and the body. */
function topicPatches(backend: FakeBackend): [number, unknown][] {
  return backend.calls
    .filter((call) => call.method === 'PATCH' && call.path.startsWith(`${CATEGORIES}/`))
    .map((call) => [Number(call.path.slice(CATEGORIES.length + 1)), call.body])
}

/** The topics listed, by name, in order. */
function topicNames(page: Page) {
  return page.locator('.wb-settings .wb-thing[data-topic] .wb-thing-name')
}

/**
 * PATCH /categories/{id} of each of `topics` saving what is sent, the group
 * named as the boards' groups name it: each answered with the topic as it then is.
 */
function patchesEcho(backend: FakeBackend, topics: WorkbenchCategory[]) {
  for (const topic of topics) {
    let now = topic
    backend.on('PATCH', topicPath(topic.id), (request) => {
      const sent = request.postDataJSON() as CategoryChange
      const group = WORKBENCH_GROUPS.find((each) => each.id === sent.group_id)
      now = {
        ...now,
        ...(sent.name === undefined ? {} : { name: sent.name }),
        ...(sent.description === undefined ? {} : { description: sent.description }),
        ...(group === undefined ? {} : { group: { id: group.id, name: group.name } }),
        ...(sent.position === undefined ? {} : { position: sent.position }),
      }
      return { status: 200, body: now }
    })
  }
}

/** The boards' topics at other positions, in the order given. */
function placedAt(positions: number[]): WorkbenchCategory[] {
  return WORKBENCH_TOPICS.map((topic, index) => ({ ...topic, position: positions[index] }))
}

/** Whether closing or reloading the tab would have the browser ask first. */
function wouldAsk(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    return event.defaultPrevented
  })
}

/** Whether the browser is on the entry of the history the page adds while something covers the list (CHAT-TASK-174). */
function onOwnEntry(page: Page): Promise<boolean | 'moving'> {
  return page
    .evaluate(() => JSON.stringify(window.history.state ?? null).includes('workbenchCovered'))
    .catch(() => 'moving' as const)
}

/** The browser's back, once more: out of the workbench, to the blank page the test started on. */
async function leaves(page: Page) {
  await page.goBack()
  await expect(page).toHaveURL('about:blank')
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
  let categories: { now: Reply | Promise<Reply> }
  let creating: { now: (request: Request) => Reply | Promise<Reply> }
  let settings: { now: Reply | Promise<Reply> }
  let saving: { now: (request: Request) => Reply | Promise<Reply> }
  let team: { now: Reply | Promise<Reply> }
  let membering: { now: (request: Request, id: number) => Reply | Promise<Reply> }

  // The clock stands at 3 pm; a supervisor signed in; nothing changes, nothing
  // unread, the boards' groups, topics, team and settings; a save saves what is
  // sent, a group created is created as named, with the id 9, and a group's
  // members given are given as sent.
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
    categories = { now: categoriesOf() }
    backend.on('GET', CATEGORIES, () => categories.now)
    creating = { now: (request) => ({ status: 201, body: workbenchGroup(9, (request.postDataJSON() as { name: string }).name) }) }
    backend.on('POST', GROUPS, (request) => creating.now(request))
    settings = { now: settingsAnswer() }
    backend.on('GET', SETTINGS, () => settings.now)
    saving = { now: echo }
    backend.on('PUT', SETTINGS, (request) => saving.now(request))
    team = { now: teamOf() }
    backend.on('GET', TEAM, () => team.now)
    membering = { now: membersEcho }
    for (const id of [1, 2, 3, 4, 9, 10]) backend.on('PUT', membersPath(id), (request) => membering.now(request, id))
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
    // Assignment, the groups and the topics: Assignment first, and the one shown.
    const side = page.getByRole('navigation', { name: SET_EN.set, exact: true })
    await expect(side.getByRole('button')).toHaveText([SET_EN.p_rules, SET_EN.p_groups, SET_EN.p_topics])
    await expect(side.getByRole('button', { name: SET_EN.p_rules })).toHaveAttribute('aria-current', 'true')
    await expect(side.getByRole('button', { name: SET_EN.p_groups })).not.toHaveAttribute('aria-current', /.*/)
    await expect(side.getByRole('button', { name: SET_EN.p_topics })).not.toHaveAttribute('aria-current', /.*/)
    for (const absent of [SET_EN.g_new, SET_EN.t_new, SET_EN.g_members, SET_EN.g_rename, SET_EN.del]) {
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
    // People, Rename and Delete on each card (CHAT-TASK-123), and nowhere else.
    for (const card of await cards(page).all()) {
      await expect(card.getByRole('button')).toHaveText([SET_EN.g_members, SET_EN.g_rename, SET_EN.del])
    }
    await expect(page.getByRole('button', { name: SET_EN.g_members })).toHaveCount(4)
    await expect(page.locator('.wb-set-intro').getByRole('button')).toHaveText([SET_EN.g_new])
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

  test('no group at all: g_empty_h and g_empty_sub, and New group', async ({ page, backend }) => {
    groups.now = groupsOf([])
    categories.now = categoriesOf([])
    await opened(page, backend)
    await openGroups(page)
    await expect(page.getByRole('heading', { name: SET_EN.g_empty_h, exact: true })).toBeVisible()
    await expect(page.getByText(SET_EN.g_empty_sub, { exact: true })).toBeVisible()
    await expect(newButton(page)).toBeVisible()
    await expect(cards(page)).toHaveCount(0)
    await page.getByRole('button', { name: '中文', exact: true }).click()
    await expect(page.getByRole('heading', { name: SET_ZH.g_empty_h, exact: true })).toBeVisible()
    await expect(page.getByText(SET_ZH.g_empty_sub, { exact: true })).toBeVisible()
    await expect(newButton(page, true)).toBeVisible()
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

  for (const { what, set } of [
    { what: 'the categories 503', set: () => (categories.now = UNREACHABLE) },
    { what: 'a category without its group', set: () => (categories.now = categoriesOf([{ id: 1, name: 'Bills', description: null, position: 1 }])) },
    {
      what: 'a category whose position is text',
      set: () => (categories.now = categoriesOf([{ ...CATEGORY_LIST[0], position: '1' }])),
    },
    { what: 'no categories at all', set: () => (categories.now = { status: 200, body: { category: [] } }) },
  ]) {
    test(`${what}: the groups are not read; Try again reads both`, async ({ page, backend }) => {
      set()
      await opened(page, backend)
      await openGroups(page)
      await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
      await expect(cards(page)).toHaveCount(0)
      await expect(newButton(page)).toHaveCount(0)
      categories.now = categoriesOf()
      const groupsBefore = groupReads(backend)
      await page.getByRole('button', { name: EN.retry, exact: true }).click()
      await expect(cards(page)).toHaveCount(4)
      expect(groupReads(backend)).toBe(groupsBefore + 1)
      expect(categoryReads(backend)).toBe(2)
    })
  }

  test('shown only once the categories are in too: the bones meanwhile', async ({ page, backend }) => {
    const later = held()
    categories.now = later.reply
    await opened(page, backend)
    await openGroups(page)
    await settle()
    await expect(page.locator('.wb-set-bones')).toBeVisible()
    await expect(cards(page)).toHaveCount(0)
    later.release(categoriesOf())
    await expect(cards(page)).toHaveCount(4)
    expect(backend.calls.find((call) => call.path === CATEGORIES)!.query).toEqual({})
  })

  // -- a new group ----------------------------------------------------------------

  test('New group: exactly the name, trimmed, with the anti-forgery header and as JSON; once; closed only after; the new card last, the focus back', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await expect(cards(page)).toHaveCount(4)
    await newButton(page).click()
    const dialog = askOf(page, SET_EN.g_new)
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('heading', { name: SET_EN.g_new, exact: true })).toBeVisible()
    await expect(nameBox(page)).toHaveValue('')
    await expect(nameBox(page)).toBeFocused()
    await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([EN.cancel, SET_EN.g_create])

    await nameBox(page).fill('　 Night shift \u0085\u001c')
    const answer = held()
    creating.now = () => answer.reply
    // Two presses before the page has drawn the first: one request.
    await endButton(page, SET_EN.g_create).evaluate((button: HTMLElement) => {
      button.click()
      button.click()
    })
    await expect(endButton(page, SET_EN.g_create)).toBeDisabled()
    await expect(endButton(page, EN.cancel)).toBeDisabled()
    // Neither Esc nor the close button closes it meanwhile.
    await page.keyboard.press('Escape')
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: IN_EN.close, exact: true }).dispatchEvent('click')
    await page.keyboard.press('Escape')
    await settle()
    await expect(dialog).toBeVisible()
    const sent = creates(backend)
    expect(sent).toHaveLength(1)
    expect(sent[0].body).toEqual({ name: 'Night shift' })
    expect(sent[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(sent[0].headers['content-type'].split(';')[0].trim()).toBe('application/json')

    groups.now = groupsOf([...WORKBENCH_GROUPS, workbenchGroup(9, 'Night shift')])
    answer.release({ status: 201, body: workbenchGroup(9, 'Night shift') })
    await expect(dialog).toHaveCount(0)
    await expect(cards(page)).toHaveCount(5)
    expect((await shownGroups(page))[4]).toEqual(['Night shift', null, SET_EN.g_none])
    await expect(cardButton(page, 9, 'g_rename')).toBeVisible()
    // Nothing more said; the dialog to choose its members opens by itself (CHAT-TASK-123).
    await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
    const members = membersAsk(page, 'Night shift')
    await expect(members).toBeVisible()
    await expect(page.locator('dialog')).toHaveCount(1)
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(WORKBENCH_TEAM.length)
    // Closed, the group stays made, the focus on New group.
    await closeMembers(page)
    await expect(newButton(page)).toBeFocused()
    await expect(cards(page)).toHaveCount(5)
    expect((await shownGroups(page))[4]).toEqual(['Night shift', null, SET_EN.g_none])
    await expect(page.locator('dialog')).toHaveCount(0)
    expect(creates(backend)).toHaveLength(1)
    expect(memberSaves(backend, 9)).toHaveLength(0)
  })

  test('the name: empty, blanks, 65 characters, 65 emoji, four spaces or full-width spaces in a row are g_bad and not sent; 64 emoji and three spaces are right', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await newButton(page).click()
    const wrong = page.locator('.wb-group-ask .wb-field-error')
    for (const bad of [
      '',
      '   ',
      '　　',
      '\u001c\u0085',
      'x'.repeat(65),
      '😀'.repeat(65),
      'Night    shift',
      'Night　　　　shift',
      'Night 　\t shift',
    ]) {
      await nameBox(page).fill(bad)
      await endButton(page, SET_EN.g_create).click()
      await expect(wrong).toHaveText(SET_EN.g_bad)
      await expect(wrong).toHaveCSS('color', rgb(LIGHT['--wb-error']))
      await expect(nameBox(page)).toHaveAttribute('aria-invalid', 'true')
      await expect(nameBox(page)).toHaveValue(bad)
      // Typing again takes the red away.
      await nameBox(page).fill(`${bad}!`)
      await expect(wrong).toHaveCount(0)
      await expect(nameBox(page)).not.toHaveAttribute('aria-invalid', /.*/)
    }
    await settle()
    expect(creates(backend)).toHaveLength(0)

    // 64 code points, each two UTF-16 units: right. Each made, its members'
    // dialog opens (CHAT-TASK-123), closed here.
    groups.now = groupsOf([...WORKBENCH_GROUPS, workbenchGroup(9, 'Night shift')])
    await nameBox(page).fill(` ${'😀'.repeat(64)} `)
    await endButton(page, SET_EN.g_create).click()
    await expect(askOf(page, SET_EN.g_new)).toHaveCount(0)
    await closeMembers(page)
    await newButton(page).click()
    await nameBox(page).fill('　Night   shift　')
    await endButton(page, SET_EN.g_create).click()
    await expect(askOf(page, SET_EN.g_new)).toHaveCount(0)
    await closeMembers(page)
    await newButton(page).click()
    await nameBox(page).fill('x'.repeat(64))
    await endButton(page, SET_EN.g_create).click()
    await expect(askOf(page, SET_EN.g_new)).toHaveCount(0)
    expect(creates(backend).map((call) => call.body)).toEqual([
      { name: '😀'.repeat(64) },
      { name: 'Night   shift' },
      { name: 'x'.repeat(64) },
    ])
  })

  test('the same name: g_taken in red, the name kept; a 422 is g_bad; Create again creates', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await newButton(page).click()
    await nameBox(page).fill('billing')
    creating.now = () => ({ status: 409, body: { detail: 'name_taken' } })
    await endButton(page, SET_EN.g_create).click()
    const wrong = page.locator('.wb-group-ask .wb-field-error')
    await expect(wrong).toHaveText(SET_EN.g_taken)
    await expect(wrong).toHaveCSS('color', rgb(LIGHT['--wb-error']))
    await expect(nameBox(page)).toHaveAttribute('aria-invalid', 'true')
    await expect(nameBox(page)).toHaveValue('billing')
    await expect(endButton(page, SET_EN.g_create)).toBeEnabled()
    await expect(cards(page)).toHaveCount(4)

    creating.now = () => ({ status: 422, body: { detail: 'invalid_request' } })
    await endButton(page, SET_EN.g_create).click()
    await expect(wrong).toHaveText(SET_EN.g_bad)
    await expect(nameBox(page)).toHaveValue('billing')

    creating.now = (request) => ({ status: 201, body: workbenchGroup(9, (request.postDataJSON() as { name: string }).name) })
    groups.now = groupsOf([...WORKBENCH_GROUPS, workbenchGroup(9, 'Billing two')])
    await nameBox(page).fill('Billing two')
    await endButton(page, SET_EN.g_create).click()
    await expect(askOf(page, SET_EN.g_new)).toHaveCount(0)
    await expect(membersAsk(page, 'Billing two')).toBeVisible()
    await expect(cards(page)).toHaveCount(5)
    expect(creates(backend)).toHaveLength(3)
  })

  test('Esc, Cancel and the close button close it without asking, nothing sent; the focus back on New group; what was typed is gone', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    const dialog = askOf(page, SET_EN.g_new)
    for (const shut of [
      () => page.keyboard.press('Escape'),
      () => endButton(page, EN.cancel).click(),
      () => dialog.getByRole('button', { name: IN_EN.close, exact: true }).click(),
    ]) {
      await newButton(page).click()
      await expect(dialog).toBeVisible()
      await nameBox(page).fill('Half typed')
      await shut()
      await expect(dialog).toHaveCount(0)
      await expect(leaveAsk(page)).toHaveCount(0)
      await expect(newButton(page)).toBeFocused()
    }
    await newButton(page).click()
    await expect(nameBox(page)).toHaveValue('')
    await settle()
    expect(creates(backend)).toHaveLength(0)
  })

  // -- renaming ---------------------------------------------------------------------

  test('Rename: the name as it is in the box; Save sends it, trimmed; done, only that card changes, the focus back on its Rename', async ({
    page,
    backend,
  }) => {
    backend.on('PATCH', `${GROUPS}/2`, (request) => ({
      status: 200,
      body: { ...WORKBENCH_GROUPS[1], name: (request.postDataJSON() as { name: string }).name },
    }))
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 2, 'g_rename').click()
    const dialog = askOf(page, filledIn(SET_EN.g_rename_h, { group: 'Billing' }))
    await expect(dialog).toBeVisible()
    await expect(nameBox(page)).toHaveValue('Billing')
    await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([EN.cancel, SET_EN.keep])
    await nameBox(page).fill(' Bills ')
    await endButton(page, SET_EN.keep).click()
    await expect(dialog).toHaveCount(0)
    expect(await shownGroups(page)).toEqual([
      ['Bookings', SET_EN.g_default, `alex, farah, ${WORKBENCH_SESSION.username}, priya`],
      ['Bills', null, 'acuven-jo, alex'],
      ['Events', null, 'sam'],
      ['Weekend team', null, SET_EN.g_none],
    ])
    await expect(cardButton(page, 2, 'g_rename')).toBeFocused()
    const sent = changesOf(backend, 'PATCH', 2)
    expect(sent.map((call) => call.body)).toEqual([{ name: 'Bills' }])
    expect(sent[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(sent[0].headers['content-type'].split(';')[0].trim()).toBe('application/json')
    await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
  })

  test('Rename, the same name taken: g_taken, the name kept', async ({ page, backend }) => {
    backend.on('PATCH', `${GROUPS}/3`, () => ({ status: 409, body: { detail: 'name_taken' } }))
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_rename').click()
    await nameBox(page).fill('Bookings')
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask .wb-field-error')).toHaveText(SET_EN.g_taken)
    await expect(nameBox(page)).toHaveValue('Bookings')
    await expect(cardOf(page, 3).locator('.wb-thing-name')).toHaveText('Events')
  })

  for (const reread of ['read', 'not read'] as const) {
    test(`Rename a group just deleted: the dialog closes, gone above the list, read again (${reread}), the focus on New group; gone until the next change`, async ({
      page,
      backend,
    }) => {
      backend.on('PATCH', `${GROUPS}/2`, () => ({ status: 404, body: { detail: 'not_found' } }))
      await opened(page, backend)
      await openGroups(page)
      await cardButton(page, 2, 'g_rename').click()
      await nameBox(page).fill('Bills')
      const groupsBefore = groupReads(backend)
      const categoriesBefore = categoryReads(backend)
      groups.now =
        reread === 'read'
          ? groupsOf([...WORKBENCH_GROUPS.filter((group) => group.id !== 2), workbenchGroup(5, 'Late shift')])
          : UNREACHABLE
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      const notice = page.locator('.wb-settings .wb-notice-err')
      await expect(notice).toHaveText(SET_EN.gone)
      await expect(notice).toHaveAttribute('role', 'alert')
      await expect(notice).toHaveCSS('color', rgb(LIGHT['--wb-err-text']))
      await expect(newButton(page)).toBeFocused()
      if (reread === 'read') {
        await expect(page.locator('.wb-settings .wb-thing-name')).toHaveText(['Bookings', 'Events', 'Weekend team', 'Late shift'])
      } else {
        await settle()
        await expect(page.locator('.wb-settings .wb-thing-name')).toHaveText(['Bookings', 'Events', 'Weekend team'])
      }
      expect(groupReads(backend)).toBe(groupsBefore + 1)
      expect(categoryReads(backend)).toBe(categoriesBefore + 1)
      await expect(page.getByRole('heading', { name: SET_EN.set_bad })).toHaveCount(0)

      // The next change: gone goes.
      await newButton(page).click()
      await expect(notice).toHaveCount(0)
    })
  }

  // -- deleting -----------------------------------------------------------------------

  test('Delete the default group: g_stuck_default and Go to Assignment, nothing sent; it goes to Assignment', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 1, 'del').click()
    const dialog = askOf(page, filledIn(SET_EN.g_stuck_h, { group: 'Bookings' }))
    await expect(dialog).toBeVisible()
    await expect(dialog.locator('.wb-group-sub')).toHaveText(SET_EN.g_stuck_default)
    await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([IN_EN.close, SET_EN.g_to_rules])
    // Close: the focus back on its Delete.
    await endButton(page, IN_EN.close).click()
    await expect(dialog).toHaveCount(0)
    await expect(cardButton(page, 1, 'del')).toBeFocused()

    await cardButton(page, 1, 'del').click()
    await endButton(page, SET_EN.g_to_rules).click()
    await expect(page.locator('dialog')).toHaveCount(0)
    await expect(partOf(page, 'p_rules')).toHaveAttribute('aria-current', 'true')
    await expect(box(page, 'r_max')).toHaveValue('5')
    expect(backend.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)
  })

  for (const zh of [false, true]) {
    test(`Delete a group topics go to: g_stuck_topics with their names in the answer's order, Close and Go to Topics, in ${zh ? 'Chinese' : 'English'}`, async ({
      page,
      backend,
    }) => {
      const words = zh ? SET_ZH : SET_EN
      categories.now = categoriesOf([
        workbenchCategory(4, 'Refunds', { id: 2, name: 'Billing' }, 1),
        workbenchCategory(5, 'Events', { id: 3, name: 'Events' }, 2),
        workbenchCategory(1, 'Bills and refunds', { id: 2, name: 'Billing' }, 3),
      ])
      await opened(page, backend)
      if (zh) await page.getByRole('button', { name: '中文', exact: true }).click()
      await openGroups(page, zh)
      await cardButton(page, 2, 'del', zh).click()
      const dialog = askOf(page, filledIn(words.g_stuck_h, { group: 'Billing' }))
      await expect(dialog).toBeVisible()
      await expect(dialog.locator('.wb-group-sub')).toHaveText(
        filledIn(words.g_stuck_topics, { topics: zh ? 'Refunds、Bills and refunds' : 'Refunds, Bills and refunds' }),
      )
      await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([(zh ? IN_ZH : IN_EN).close, words.g_to_topics])
      await expect(page.getByRole('button', { name: words.g_to_rules })).toHaveCount(0)
      await page.keyboard.press('Escape')
      await expect(dialog).toHaveCount(0)
      await expect(cardButton(page, 2, 'del', zh)).toBeFocused()

      // One topic: its name alone.
      await cardButton(page, 3, 'del', zh).click()
      await expect(askOf(page, filledIn(words.g_stuck_h, { group: 'Events' })).locator('.wb-group-sub')).toHaveText(
        filledIn(words.g_stuck_topics, { topics: 'Events' }),
      )
      expect(backend.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)
    })
  }

  test('Delete the default group that topics go to as well: only g_stuck_default', async ({ page, backend }) => {
    categories.now = categoriesOf([workbenchCategory(1, 'Rooms', { id: 1, name: 'Bookings' })])
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 1, 'del').click()
    const dialog = askOf(page, filledIn(SET_EN.g_stuck_h, { group: 'Bookings' }))
    await expect(dialog.locator('.wb-group-sub')).toHaveText(SET_EN.g_stuck_default)
    await expect(dialog.getByText('Rooms')).toHaveCount(0)
  })

  test('Delete one that can go: g_del_h first, naming the default group; Cancel and Esc send nothing; Delete group deletes it once and its card goes', async ({
    page,
    backend,
  }) => {
    const answer = held()
    backend.on('DELETE', `${GROUPS}/4`, () => answer.reply)
    await opened(page, backend)
    await openGroups(page)
    const dialog = askOf(page, filledIn(SET_EN.g_del_h, { group: 'Weekend team' }))
    for (const shut of [() => endButton(page, EN.cancel).click(), () => page.keyboard.press('Escape')]) {
      await cardButton(page, 4, 'del').click()
      await expect(dialog).toBeVisible()
      await expect(dialog.locator('.wb-group-sub')).toHaveText(filledIn(SET_EN.g_del_sub, { default: 'Bookings' }))
      await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([EN.cancel, SET_EN.g_del])
      await expect(endButton(page, SET_EN.g_del)).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
      await shut()
      await expect(dialog).toHaveCount(0)
      await expect(cardButton(page, 4, 'del')).toBeFocused()
    }
    await settle()
    expect(changesOf(backend, 'DELETE', 4)).toHaveLength(0)

    await cardButton(page, 4, 'del').click()
    await endButton(page, SET_EN.g_del).evaluate((button: HTMLElement) => {
      button.click()
      button.click()
    })
    await expect(endButton(page, SET_EN.g_del)).toBeDisabled()
    await page.keyboard.press('Escape')
    await settle()
    await expect(dialog).toBeVisible()
    const sent = changesOf(backend, 'DELETE', 4)
    expect(sent).toHaveLength(1)
    expect(sent[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(sent[0].headers['content-type']).toBeUndefined()
    expect(sent[0].body).toBeNull()
    answer.release(DONE)
    await expect(dialog).toHaveCount(0)
    await expect(page.locator('.wb-settings .wb-thing-name')).toHaveText(['Bookings', 'Billing', 'Events'])
    await expect(newButton(page)).toBeFocused()
    await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
  })

  test('with no default group, the question says g_del_sub_no', async ({ page, backend }) => {
    groups.now = groupsOf(WORKBENCH_GROUPS.map((group) => ({ ...group, default: false })))
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 1, 'del').click()
    await expect(askOf(page, filledIn(SET_EN.g_del_h, { group: 'Bookings' })).locator('.wb-group-sub')).toHaveText(
      SET_EN.g_del_sub_no,
    )
  })

  test('no default group, and the group still has chats: g_stuck_none and Go to Assignment', async ({ page, backend }) => {
    backend.on('DELETE', `${GROUPS}/3`, () => ({ status: 409, body: { detail: 'no_default_group' } }))
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'del').click()
    await endButton(page, SET_EN.g_del).click()
    const dialog = askOf(page, filledIn(SET_EN.g_stuck_h, { group: 'Events' }))
    await expect(dialog.locator('.wb-group-sub')).toHaveText(SET_EN.g_stuck_none)
    await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([IN_EN.close, SET_EN.g_to_rules])
    await expect(cards(page)).toHaveCount(4)
    await endButton(page, SET_EN.g_to_rules).click()
    await expect(box(page, 'r_max')).toHaveValue('5')
  })

  test('someone made it the default group meanwhile: read again, g_stuck_default', async ({ page, backend }) => {
    backend.on('DELETE', `${GROUPS}/3`, () => ({ status: 409, body: { detail: 'default_group' } }))
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'del').click()
    const before = groupReads(backend)
    groups.now = groupsOf(WORKBENCH_GROUPS.map((group) => ({ ...group, default: group.id === 3 })))
    await endButton(page, SET_EN.g_del).click()
    const dialog = askOf(page, filledIn(SET_EN.g_stuck_h, { group: 'Events' }))
    await expect(dialog.locator('.wb-group-sub')).toHaveText(SET_EN.g_stuck_default)
    await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([IN_EN.close, SET_EN.g_to_rules])
    expect(groupReads(backend)).toBe(before + 1)
    // The list as read now.
    await expect(cardOf(page, 3).locator('.wb-role')).toHaveText(SET_EN.g_default)
    await expect(cardOf(page, 1).locator('.wb-role')).toHaveCount(0)
  })

  test('someone gave it a topic meanwhile: read again, g_stuck_topics with it', async ({ page, backend }) => {
    backend.on('DELETE', `${GROUPS}/3`, () => ({ status: 409, body: { detail: 'group_has_categories' } }))
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'del').click()
    const before = categoryReads(backend)
    categories.now = categoriesOf([...CATEGORY_LIST, workbenchCategory(6, 'Weddings', { id: 3, name: 'Events' })])
    await endButton(page, SET_EN.g_del).click()
    const dialog = askOf(page, filledIn(SET_EN.g_stuck_h, { group: 'Events' }))
    await expect(dialog.locator('.wb-group-sub')).toHaveText(filledIn(SET_EN.g_stuck_topics, { topics: 'Weddings' }))
    await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([IN_EN.close, SET_EN.g_to_topics])
    expect(categoryReads(backend)).toBe(before + 1)
  })

  for (const { what, set } of [
    { what: 'read again and no longer there', set: () => (groups.now = groupsOf(WORKBENCH_GROUPS.filter((group) => group.id !== 3))) },
    { what: 'read again and no longer in the way', set: () => {} },
    { what: 'not read again', set: () => (groups.now = UNREACHABLE) },
  ]) {
    test(`refused as default_group, ${what}: not_kept in the dialog, Delete group again`, async ({ page, backend }) => {
      let refused = true
      backend.on('DELETE', `${GROUPS}/3`, () => {
        if (!refused) return DONE
        refused = false
        return { status: 409, body: { detail: 'default_group' } }
      })
      await opened(page, backend)
      await openGroups(page)
      await cardButton(page, 3, 'del').click()
      set()
      await endButton(page, SET_EN.g_del).click()
      const dialog = askOf(page, filledIn(SET_EN.g_del_h, { group: 'Events' }))
      const notice = dialog.locator('.wb-notice-err')
      await expect(notice).toHaveText(SET_EN.not_kept)
      await expect(notice).toHaveAttribute('role', 'alert')
      await expect(endButton(page, SET_EN.g_del)).toBeEnabled()
      await endButton(page, SET_EN.g_del).click()
      await expect(dialog).toHaveCount(0)
      await expect(cardOf(page, 3)).toHaveCount(0)
      expect(changesOf(backend, 'DELETE', 3)).toHaveLength(2)
    })
  }

  test('Delete a group just deleted: the dialog closes, gone, read again', async ({ page, backend }) => {
    backend.on('DELETE', `${GROUPS}/4`, () => ({ status: 404, body: { detail: 'not_found' } }))
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 4, 'del').click()
    const before = groupReads(backend)
    groups.now = groupsOf(WORKBENCH_GROUPS.filter((group) => group.id !== 4))
    await endButton(page, SET_EN.g_del).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(page.locator('.wb-settings .wb-notice-err')).toHaveText(SET_EN.gone)
    await expect(page.locator('.wb-settings .wb-thing-name')).toHaveText(['Bookings', 'Billing', 'Events'])
    await expect(newButton(page)).toBeFocused()
    expect(groupReads(backend)).toBe(before + 1)
  })

  // -- not done -----------------------------------------------------------------------

  for (const { what, reply } of [
    { what: 'a 503', reply: UNREACHABLE },
    { what: 'no network', reply: { offline: true } as Reply },
    { what: 'a 201 not understood', reply: { status: 201, body: { id: 9 } } as Reply },
    { what: 'a 409 of another kind', reply: { status: 409, body: { detail: 'conflict' } } as Reply },
  ]) {
    test(`New group, ${what}: not_kept in the dialog, the name kept, the list read again behind it; Create again creates`, async ({
      page,
      backend,
    }) => {
      await opened(page, backend)
      await openGroups(page)
      await newButton(page).click()
      await nameBox(page).fill('Night shift')
      creating.now = () => reply
      const before = groupReads(backend)
      // Done after all, it seems: the list read again has it.
      groups.now = groupsOf([...WORKBENCH_GROUPS, workbenchGroup(9, 'Night shift')])
      await endButton(page, SET_EN.g_create).click()
      const notice = askOf(page, SET_EN.g_new).locator('.wb-notice-err')
      await expect(notice).toHaveText(SET_EN.not_kept)
      await expect(notice).toHaveCSS('color', rgb(LIGHT['--wb-err-text']))
      await expect(nameBox(page)).toHaveValue('Night shift')
      await expect(endButton(page, SET_EN.g_create)).toBeEnabled()
      await expect(page.locator('.wb-settings .wb-thing-name')).toHaveText(['Bookings', 'Billing', 'Events', 'Weekend team', 'Night shift'])
      expect(groupReads(backend)).toBe(before + 1)

      creating.now = () => ({ status: 201, body: workbenchGroup(10, 'Night shift 2') })
      groups.now = groupsOf([...WORKBENCH_GROUPS, workbenchGroup(9, 'Night shift'), workbenchGroup(10, 'Night shift 2')])
      await nameBox(page).fill('Night shift 2')
      await endButton(page, SET_EN.g_create).click()
      await expect(askOf(page, SET_EN.g_new)).toHaveCount(0)
      await expect(membersAsk(page, 'Night shift 2')).toBeVisible()
      await expect(cards(page)).toHaveCount(6)
      expect(creates(backend)).toHaveLength(2)
    })
  }

  test('Rename, a 503 and the list not read again: not_kept, the list as it was, Save again', async ({ page, backend }) => {
    let failed = false
    backend.on('PATCH', `${GROUPS}/3`, () => {
      if (failed) return { status: 200, body: { ...WORKBENCH_GROUPS[2], name: 'Parties' } }
      failed = true
      return UNREACHABLE
    })
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_rename').click()
    await nameBox(page).fill('Parties')
    groups.now = UNREACHABLE
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
    await settle()
    await expect(cards(page)).toHaveCount(4)
    await expect(page.getByRole('heading', { name: SET_EN.set_bad })).toHaveCount(0)
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(cardOf(page, 3).locator('.wb-thing-name')).toHaveText('Parties')
  })

  test('Delete, a 503: not_kept, read again behind it; Delete group again deletes', async ({ page, backend }) => {
    let failed = false
    backend.on('DELETE', `${GROUPS}/4`, () => {
      if (failed) return DONE
      failed = true
      return UNREACHABLE
    })
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 4, 'del').click()
    const before = groupReads(backend)
    await endButton(page, SET_EN.g_del).click()
    await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
    await expect.poll(() => groupReads(backend)).toBe(before + 1)
    await endButton(page, SET_EN.g_del).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(cardOf(page, 4)).toHaveCount(0)
  })

  test('no answer within 15 seconds: not_kept, closable again, the name kept', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await newButton(page).click()
    await nameBox(page).fill('Night shift')
    const never = held()
    creating.now = () => never.reply
    await endButton(page, SET_EN.g_create).click()
    await expect(endButton(page, SET_EN.g_create)).toBeDisabled()
    await page.clock.runFor(ANSWER_WAIT - 100)
    await settle()
    await expect(endButton(page, SET_EN.g_create)).toBeDisabled()
    await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveCount(0)
    await page.clock.runFor(100)
    await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
    await expect(nameBox(page)).toHaveValue('Night shift')
    await endButton(page, EN.cancel).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(newButton(page)).toBeFocused()
  })

  test('a 401 while creating goes to the sign-in, asking nothing', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await newButton(page).click()
    await nameBox(page).fill('Night shift')
    creating.now = () => ({ status: 401, body: { detail: 'not_authenticated' } })
    await endButton(page, SET_EN.g_create).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.locator('dialog')).toHaveCount(0)
  })

  test('the anti-forgery token not the session’s: not_kept, not sent again behind their back; Create again creates', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await newButton(page).click()
    await nameBox(page).fill('Night shift')
    backend.csrfToken = 'renewed-token'
    backend.on('GET', SESSION, () => ({ status: 200, body: { ...WORKBENCH_SESSION, role: 'supervisor', csrf_token: 'renewed-token' } }))
    await endButton(page, SET_EN.g_create).click()
    await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
    await settle()
    expect(creates(backend)).toHaveLength(1)
    groups.now = groupsOf([...WORKBENCH_GROUPS, workbenchGroup(9, 'Night shift')])
    await endButton(page, SET_EN.g_create).click()
    await expect(askOf(page, SET_EN.g_new)).toHaveCount(0)
    await expect(membersAsk(page, 'Night shift')).toBeVisible()
    expect(creates(backend).map((call) => call.headers['x-csrf-token'])).toEqual([WORKBENCH_SESSION.csrf_token, 'renewed-token'])
  })

  test('a group’s dialog sits in the middle from 1000 pixels', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await newButton(page).click()
    const sheet = (await page.locator('.wb-group-ask').boundingBox())!
    expect(Math.abs(sheet.x + sheet.width / 2 - 640)).toBeLessThan(1)
    expect(Math.abs(sheet.y + sheet.height / 2 - 400)).toBeLessThan(1)
    expect(sheet.width).toBeLessThanOrEqual(480)
  })

  // -- a group's members (CHAT-TASK-123) -------------------------------------------

  const ME = WORKBENCH_SESSION.username
  const ME_EN = AS_EN.me.replaceAll('{name}', ME)
  const NOT_THERE: Reply = { status: 404, body: { detail: 'not_found' } }
  const MEMBER_GONE: Reply = { status: 404, body: { detail: 'member_not_found' } }

  /** Bookings as the boards have it, its members `members`. */
  function bookingsWith(members: [number, string][]): WorkbenchGroup {
    return { ...WORKBENCH_GROUPS[0], members: members.map(([id, username]) => workbenchGroupMember(id, username)) }
  }

  test('People: everyone the team gives and the group’s accounts it does not, by username; me, Acuven, g_off_acc; ticked as in the group; read each time', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await expect(cards(page)).toHaveCount(4)
    const groupsBefore = groupReads(backend)
    await cardButton(page, 1, 'g_members').click()
    const dialog = membersAsk(page, 'Bookings')
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('heading', { name: filledIn(SET_EN.g_mem_h, { group: 'Bookings' }), exact: true })).toBeVisible()
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(7)
    expect(await shownPeople(page)).toEqual([
      ['acuven-jo', true, null, false],
      ['alex', false, null, true],
      ['farah', false, null, true],
      ['left-in-june', false, SET_EN.g_off_acc, true],
      [ME_EN, false, null, true],
      ['priya', false, null, true],
      ['sam', false, null, false],
    ])
    await expect(page.locator('.wb-group-ask .wb-staff')).toHaveText(['Acuven'])
    await expect(page.locator('.wb-group-ask .wb-pick-on')).toHaveCount(5)
    await expect(dialog.getByText(`${SET_EN.g_mem_sub} ${SET_EN.g_mem_ask}`, { exact: true })).toBeVisible()
    await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([EN.cancel, SET_EN.keep])
    await expect(endButton(page, SET_EN.keep)).toBeEnabled()
    expect(groupReads(backend)).toBe(groupsBefore + 1)
    expect(teamReads(backend)).toBe(1)
    expect(categoryReads(backend)).toBe(1)
    await closeMembers(page)
    await expect(cardButton(page, 1, 'g_members')).toBeFocused()

    // Opened again, read again: farah, no longer given by the team, is still
    // in the group, enabled or not; nadia, new, is not.
    team.now = teamOf([...WORKBENCH_TEAM.filter((member) => member.id !== 12), workbenchTeamMember(14, 'nadia')])
    await cardButton(page, 1, 'g_members').click()
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(8)
    expect(await shownPeople(page)).toEqual([
      ['acuven-jo', true, null, false],
      ['alex', false, null, true],
      ['farah', false, SET_EN.g_off_acc, true],
      ['left-in-june', false, SET_EN.g_off_acc, true],
      [ME_EN, false, null, true],
      ['nadia', false, null, false],
      ['priya', false, null, true],
      ['sam', false, null, false],
    ])
    expect(groupReads(backend)).toBe(groupsBefore + 2)
    expect(teamReads(backend)).toBe(2)
    await closeMembers(page)

    // In Chinese.
    team.now = teamOf()
    await page.getByRole('button', { name: '中文', exact: true }).click()
    await cardButton(page, 4, 'g_members', true).click()
    const zh = membersAsk(page, 'Weekend team', true)
    await expect(zh).toBeVisible()
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(7)
    expect(await shownPeople(page)).toEqual([
      ['acuven-jo', true, null, false],
      ['alex', false, null, false],
      ['farah', false, null, false],
      ['left-in-june', false, SET_ZH.g_off_acc, true],
      [WORKBENCH_ASSIGN_TEXT.zh.me.replaceAll('{name}', ME), false, null, false],
      ['priya', false, null, false],
      ['sam', false, null, false],
    ])
    await expect(zh.getByText(`${SET_ZH.g_mem_sub}${SET_ZH.g_mem_ask}`, { exact: true })).toBeVisible()
    await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([ZH.cancel, SET_ZH.keep])
    await expect(cardOf(page, 4).getByRole('button')).toHaveText([SET_ZH.g_members, SET_ZH.g_rename, SET_ZH.del])
  })

  test('me is told by username: another supervisor’s session lists meiling as she is', async ({ page, backend }) => {
    backend.on('GET', SESSION, () => signedIn('supervisor', 'farah'))
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_members').click()
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(6)
    const names = (await shownPeople(page)).map(([name]) => name)
    expect(names).toEqual(['acuven-jo', 'alex', AS_EN.me.replaceAll('{name}', 'farah'), ME, 'priya', 'sam'])
  })

  test('reading is the bones, Save off; not read, team_bad, bad_sub and Try again, which reads both', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await expect(cards(page)).toHaveCount(4)
    const first = held()
    team.now = first.reply
    await cardButton(page, 2, 'g_members').click()
    const dialog = membersAsk(page, 'Billing')
    await expect(dialog.locator('.wb-picks[aria-busy="true"] .wb-pick')).toHaveCount(3)
    await expect(dialog.locator('.wb-picks[aria-busy="true"] .wb-bone').first()).toBeVisible()
    await expect(page.locator('.wb-group-ask input[type="checkbox"]')).toHaveCount(0)
    await expect(endButton(page, SET_EN.keep)).toBeDisabled()
    await expect(endButton(page, EN.cancel)).toBeEnabled()

    first.release(UNREACHABLE)
    await expect(dialog.getByRole('heading', { name: AS_EN.team_bad, exact: true })).toBeVisible()
    await expect(dialog.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(dialog.locator('.wb-picks')).toHaveCount(0)
    await expect(endButton(page, SET_EN.keep)).toBeDisabled()
    // The part behind it is as it was.
    await expect(page.getByRole('heading', { name: SET_EN.set_bad })).toHaveCount(0)
    const groupsBefore = groupReads(backend)
    team.now = teamOf()
    await dialog.getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(6)
    await expect(endButton(page, SET_EN.keep)).toBeEnabled()
    expect(groupReads(backend)).toBe(groupsBefore + 1)
    expect(teamReads(backend)).toBe(2)
    await settle()
    expect(memberSaves(backend, 2)).toHaveLength(0)
  })

  for (const { what, set } of [
    { what: 'the groups 503', set: () => (groups.now = UNREACHABLE) },
    { what: 'a group without members', set: () => (groups.now = { status: 200, body: { groups: [{ id: 2, name: 'Billing', default: false }] } }) },
    { what: 'the team without members', set: () => (team.now = { status: 200, body: { member: [] } }) },
    {
      what: 'a colleague without platform_staff',
      set: () => (team.now = { status: 200, body: { members: [{ ...WORKBENCH_TEAM[0], platform_staff: undefined }] } }),
    },
    { what: 'no network for the team', set: () => (team.now = { offline: true }) },
  ]) {
    test(`${what}: team_bad; Try again reads both`, async ({ page, backend }) => {
      await opened(page, backend)
      await openGroups(page)
      await expect(cards(page)).toHaveCount(4)
      set()
      await cardButton(page, 2, 'g_members').click()
      await expect(membersAsk(page, 'Billing').getByRole('heading', { name: AS_EN.team_bad, exact: true })).toBeVisible()
      groups.now = groupsOf()
      team.now = teamOf()
      const groupsBefore = groupReads(backend)
      const teamBefore = teamReads(backend)
      await page.getByRole('button', { name: EN.retry, exact: true }).click()
      await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(6)
      expect(groupReads(backend)).toBe(groupsBefore + 1)
      expect(teamReads(backend)).toBe(teamBefore + 1)
    })
  }

  test('shown only once the groups are in too; no answer within 15 seconds is not read', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await expect(cards(page)).toHaveCount(4)
    const later = held()
    groups.now = later.reply
    await cardButton(page, 3, 'g_members').click()
    await settle()
    await expect(page.locator('.wb-group-ask .wb-picks[aria-busy="true"]')).toBeVisible()
    later.release(groupsOf())
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(6)
    await closeMembers(page)

    const never = held()
    team.now = never.reply
    await cardButton(page, 3, 'g_members').click()
    await expect(page.locator('.wb-group-ask .wb-picks[aria-busy="true"]')).toBeVisible()
    await page.clock.runFor(ANSWER_WAIT - 100)
    await settle()
    await expect(page.locator('.wb-group-ask .wb-picks[aria-busy="true"]')).toBeVisible()
    await page.clock.runFor(100)
    await expect(page.getByRole('heading', { name: AS_EN.team_bad, exact: true })).toBeVisible()
  })

  test('an answer that comes once the dialog has closed is dropped', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await expect(cards(page)).toHaveCount(4)
    const late = held()
    team.now = late.reply
    await cardButton(page, 3, 'g_members').click()
    await expect(page.locator('.wb-group-ask .wb-picks[aria-busy="true"]')).toBeVisible()
    await closeMembers(page)
    await expect(cardButton(page, 3, 'g_members')).toBeFocused()

    const next = held()
    team.now = next.reply
    await cardButton(page, 3, 'g_members').click()
    late.release(teamOf([workbenchTeamMember(30, 'too-late')]))
    await settle()
    await expect(page.locator('.wb-group-ask .wb-picks[aria-busy="true"]')).toBeVisible()
    await expect(page.getByText('too-late')).toHaveCount(0)
    next.release(teamOf())
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(6)
    await expect(page.getByText('too-late')).toHaveCount(0)
  })

  test('the team’s 401 goes to the sign-in', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await expect(cards(page)).toHaveCount(4)
    team.now = { status: 401, body: { detail: 'not_authenticated' } }
    await cardButton(page, 3, 'g_members').click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('heading', { name: AS_EN.team_bad })).toHaveCount(0)
  })

  test('read and the group no longer there: the dialog closes, gone, read again, the focus on New group', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await expect(cards(page)).toHaveCount(4)
    groups.now = groupsOf(WORKBENCH_GROUPS.filter((group) => group.id !== 3))
    const before = groupReads(backend)
    await cardButton(page, 3, 'g_members').click()
    await expect(page.locator('.wb-settings .wb-notice-err')).toHaveText(SET_EN.gone)
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(page.locator('.wb-settings .wb-thing-name')).toHaveText(['Bookings', 'Billing', 'Weekend team'])
    await expect(newButton(page)).toBeFocused()
    // The dialog's read, and the part's after it.
    await expect.poll(() => groupReads(backend)).toBe(before + 2)
  })

  test('Save: exactly account_ids, those ticked in the list’s order, with the anti-forgery header and as JSON; once; held meanwhile; the card as answered, the focus back', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 4, 'g_members').click()
    const dialog = membersAsk(page, 'Weekend team')
    await expect(tickOf(page, 13)).toBeChecked()
    // The account off taken out, and Acuven's and mine ticked.
    await tickOf(page, 13).uncheck()
    await tickOf(page, 7).check()
    await tickOf(page, 9).check()
    await expect(page.locator('.wb-group-ask .wb-pick-on')).toHaveCount(2)
    const answer = held()
    membering.now = () => answer.reply
    // Two presses before the page has drawn the first: one request.
    await endButton(page, SET_EN.keep).evaluate((button: HTMLElement) => {
      button.click()
      button.click()
    })
    await expect(endButton(page, SET_EN.keep)).toBeDisabled()
    await expect(endButton(page, EN.cancel)).toBeDisabled()
    await expect(tickOf(page, 8)).toBeDisabled()
    await page.keyboard.press('Escape')
    await dialog.getByRole('button', { name: IN_EN.close, exact: true }).dispatchEvent('click')
    await settle()
    await expect(dialog).toBeVisible()
    // Neither the other part nor the way back meanwhile.
    await expect(partOf(page, 'p_rules')).toBeDisabled()
    const sent = memberSaves(backend, 4)
    expect(sent).toHaveLength(1)
    expect(sent[0].body).toEqual({ account_ids: [9, 7] })
    expect(Object.keys(sent[0].body as object)).toEqual(['account_ids'])
    expect(sent[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(sent[0].headers['content-type'].split(';')[0].trim()).toBe('application/json')

    answer.release({
      status: 200,
      body: { ...WORKBENCH_GROUPS[3], members: [workbenchGroupMember(9, 'acuven-jo'), workbenchGroupMember(7, ME)] },
    })
    await expect(dialog).toHaveCount(0)
    expect(await shownGroups(page)).toEqual([
      ['Bookings', SET_EN.g_default, `alex, farah, ${ME}, priya`],
      ['Billing', null, 'acuven-jo, alex'],
      ['Events', null, 'sam'],
      ['Weekend team', null, `acuven-jo, ${ME}`],
    ])
    await expect(cardButton(page, 4, 'g_members')).toBeFocused()
    await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
    await expect(partOf(page, 'p_rules')).toBeEnabled()
    await settle()
    expect(memberSaves(backend, 4)).toHaveLength(1)
  })

  test('Save with nothing changed sends them as read; an account off ticked again goes too; none ticked sends none', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 2, 'g_members').click()
    await expect(tickOf(page, 9)).toBeChecked()
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    expect(memberSaves(backend, 2).map((call) => call.body)).toEqual([{ account_ids: [9, 8] }])

    // Taken out and ticked again before saving.
    await cardButton(page, 1, 'g_members').click()
    await tickOf(page, 13).uncheck()
    await expect(tickOf(page, 13)).not.toBeChecked()
    await expect(page.locator('.wb-group-ask [data-account="13"] .wb-pick-is')).toHaveText(SET_EN.g_off_acc)
    await tickOf(page, 13).check()
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    expect(memberSaves(backend, 1).map((call) => call.body)).toEqual([{ account_ids: [8, 12, 13, 7, 10] }])

    // Everyone taken out, the account off too.
    await cardButton(page, 1, 'g_members').click()
    for (const id of [8, 12, 13, 7, 10]) await tickOf(page, id).uncheck()
    await expect(page.locator('.wb-group-ask input:checked')).toHaveCount(0)
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    expect(memberSaves(backend, 1).map((call) => call.body)).toEqual([
      { account_ids: [8, 12, 13, 7, 10] },
      { account_ids: [] },
    ])
    await expect(cardOf(page, 1).locator('p')).toHaveText(SET_EN.g_none)
    await expect(cardOf(page, 1).locator('p')).toHaveCSS('color', rgb(LIGHT['--wb-warn-text']))

    // The one account off in Weekend team taken out.
    await cardButton(page, 4, 'g_members').click()
    await tickOf(page, 13).uncheck()
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    expect(memberSaves(backend, 4).map((call) => call.body)).toEqual([{ account_ids: [] }])
  })

  test('the keyboard: Space ticks, Tab goes on; Esc and Cancel close without sending, the focus back on People', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_members').click()
    await expect(tickOf(page, 9)).toBeVisible()
    await tickOf(page, 9).focus()
    await page.keyboard.press('Space')
    await expect(tickOf(page, 9)).toBeChecked()
    await page.keyboard.press('Tab')
    await expect(tickOf(page, 8)).toBeFocused()
    await page.keyboard.press('Space')
    await expect(tickOf(page, 8)).toBeChecked()
    await page.keyboard.press('Space')
    await expect(tickOf(page, 8)).not.toBeChecked()

    await page.keyboard.press('Escape')
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(cardButton(page, 3, 'g_members')).toBeFocused()
    await expect(leaveAsk(page)).toHaveCount(0)
    // Opened again, as read: what was ticked is gone.
    await page.keyboard.press('Enter')
    await expect(tickOf(page, 9)).not.toBeChecked()
    await expect(tickOf(page, 11)).toBeChecked()
    await endButton(page, EN.cancel).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(cardButton(page, 3, 'g_members')).toBeFocused()
    await cardButton(page, 3, 'g_members').click()
    await membersAsk(page, 'Events').getByRole('button', { name: IN_EN.close, exact: true }).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(cardButton(page, 3, 'g_members')).toBeFocused()
    await settle()
    expect(memberSaves(backend, 3)).toHaveLength(0)
  })

  test('an account just turned off: g_mem_gone, read again, held meanwhile; those still listed keep their ticks, those gone go, those new as in the group now; Save again saves', async ({
    page,
    backend,
  }) => {
    const names: Record<number, string> = { 8: 'alex', 12: 'farah', 13: 'left-in-june', 7: ME, 14: 'nadia' }
    let tries = 0
    membering.now = (request) => {
      tries += 1
      if (tries === 1) return MEMBER_GONE
      const ids = (request.postDataJSON() as { account_ids: number[] }).account_ids
      // left-in-june's account is still off.
      return {
        status: 200,
        body: { ...WORKBENCH_GROUPS[0], members: ids.map((id) => workbenchGroupMember(id, names[id], id !== 13)) },
      }
    }
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 1, 'g_members').click()
    await expect(tickOf(page, 11)).not.toBeChecked()
    // sam ticked, priya taken out.
    await tickOf(page, 11).check()
    await tickOf(page, 10).uncheck()

    // Read again: sam's account is off, so the team does not give him; nadia
    // and omar are new, nadia put in the group meanwhile, and acuven-jo too.
    const reread = held()
    team.now = reread.reply
    groups.now = groupsOf([
      bookingsWith([
        [8, 'alex'],
        [12, 'farah'],
        [13, 'left-in-june'],
        [7, ME],
        [10, 'priya'],
        [9, 'acuven-jo'],
        [14, 'nadia'],
      ]),
      ...WORKBENCH_GROUPS.slice(1),
    ])
    await endButton(page, SET_EN.keep).click()
    const notice = page.locator('.wb-group-ask .wb-notice-err')
    await expect(notice).toHaveText(SET_EN.g_mem_gone)
    await expect(notice).toHaveAttribute('role', 'alert')
    await expect(notice).toHaveCSS('color', rgb(LIGHT['--wb-err-text']))
    // Held while read again.
    await expect(endButton(page, SET_EN.keep)).toBeDisabled()
    await expect(endButton(page, EN.cancel)).toBeDisabled()
    await page.keyboard.press('Escape')
    await settle()
    await expect(membersAsk(page, 'Bookings')).toBeVisible()
    expect(memberSaves(backend, 1).map((call) => call.body)).toEqual([{ account_ids: [8, 12, 13, 7, 11] }])
    reread.release(
      teamOf([
        ...WORKBENCH_TEAM.filter((member) => member.id !== 11),
        workbenchTeamMember(14, 'nadia'),
        workbenchTeamMember(15, 'omar'),
      ]),
    )
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(8)
    expect(await shownPeople(page)).toEqual([
      ['acuven-jo', true, null, false],
      ['alex', false, null, true],
      ['farah', false, null, true],
      ['left-in-june', false, SET_EN.g_off_acc, true],
      [ME_EN, false, null, true],
      ['nadia', false, null, true],
      ['omar', false, null, false],
      ['priya', false, null, false],
    ])
    await expect(notice).toHaveText(SET_EN.g_mem_gone)
    await expect(endButton(page, SET_EN.keep)).toBeEnabled()

    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    expect(memberSaves(backend, 1).map((call) => call.body)).toEqual([
      { account_ids: [8, 12, 13, 7, 11] },
      { account_ids: [8, 12, 13, 7, 14] },
    ])
    await expect(cardOf(page, 1).locator('p')).toHaveText(`alex, farah, ${ME}, nadia`)
  })

  test('an account just turned off, and not read again: g_mem_gone, the list and the ticks as they were; Save again', async ({
    page,
    backend,
  }) => {
    let tries = 0
    membering.now = (request, id) => {
      tries += 1
      return tries === 1 ? MEMBER_GONE : membersEcho(request, id)
    }
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_members').click()
    await tickOf(page, 10).check()
    team.now = UNREACHABLE
    const before = teamReads(backend)
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.g_mem_gone)
    await expect.poll(() => teamReads(backend)).toBe(before + 1)
    await expect(endButton(page, SET_EN.keep)).toBeEnabled()
    expect(await shownPeople(page)).toEqual([
      ['acuven-jo', true, null, false],
      ['alex', false, null, false],
      ['farah', false, null, false],
      [ME_EN, false, null, false],
      ['priya', false, null, true],
      ['sam', false, null, true],
    ])
    await expect(page.getByRole('heading', { name: AS_EN.team_bad })).toHaveCount(0)
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    expect(memberSaves(backend, 3).map((call) => call.body)).toEqual([{ account_ids: [10, 11] }, { account_ids: [10, 11] }])
    await expect(cardOf(page, 3).locator('p')).toHaveText('priya, sam')
  })

  test('an account just turned off, and the group gone when read again: the dialog closes, gone', async ({ page, backend }) => {
    membering.now = () => MEMBER_GONE
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_members').click()
    await expect(tickOf(page, 11)).toBeChecked()
    groups.now = groupsOf(WORKBENCH_GROUPS.filter((group) => group.id !== 3))
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(page.locator('.wb-settings .wb-notice-err')).toHaveText(SET_EN.gone)
    await expect(page.locator('.wb-settings .wb-thing-name')).toHaveText(['Bookings', 'Billing', 'Weekend team'])
    await expect(newButton(page)).toBeFocused()
  })

  test('Save, the group just deleted: the dialog closes, gone above the list, read again, the focus on New group', async ({
    page,
    backend,
  }) => {
    membering.now = () => NOT_THERE
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_members').click()
    await expect(tickOf(page, 11)).toBeChecked()
    groups.now = groupsOf(WORKBENCH_GROUPS.filter((group) => group.id !== 3))
    const before = groupReads(backend)
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    const notice = page.locator('.wb-settings .wb-notice-err')
    await expect(notice).toHaveText(SET_EN.gone)
    await expect(page.locator('.wb-settings .wb-thing-name')).toHaveText(['Bookings', 'Billing', 'Weekend team'])
    await expect(newButton(page)).toBeFocused()
    await expect.poll(() => groupReads(backend)).toBe(before + 1)
    expect(memberSaves(backend, 3)).toHaveLength(1)
  })

  for (const { what, reply } of [
    { what: 'a 503', reply: UNREACHABLE },
    { what: 'no network', reply: { offline: true } as Reply },
    { what: 'a 200 not understood', reply: { status: 200, body: { id: 3, name: 'Events' } } as Reply },
    { what: 'a 404 of another kind', reply: { status: 404, body: { detail: 'group_not_found' } } as Reply },
    { what: 'a 422', reply: { status: 422, body: { detail: 'invalid_request' } } as Reply },
  ]) {
    test(`Save, ${what}: not_kept in the dialog, the ticks kept; Save again saves`, async ({ page, backend }) => {
      let tries = 0
      membering.now = (request, id) => {
        tries += 1
        return tries === 1 ? reply : membersEcho(request, id)
      }
      await opened(page, backend)
      await openGroups(page)
      await cardButton(page, 3, 'g_members').click()
      await tickOf(page, 8).check()
      await tickOf(page, 11).uncheck()
      await endButton(page, SET_EN.keep).click()
      const notice = page.locator('.wb-group-ask .wb-notice-err')
      await expect(notice).toHaveText(SET_EN.not_kept)
      await expect(notice).toHaveCSS('color', rgb(LIGHT['--wb-err-text']))
      await expect(endButton(page, SET_EN.keep)).toBeEnabled()
      await expect(tickOf(page, 8)).toBeChecked()
      await expect(tickOf(page, 11)).not.toBeChecked()
      await expect(cardOf(page, 3).locator('p')).toHaveText('sam')
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      expect(memberSaves(backend, 3).map((call) => call.body)).toEqual([{ account_ids: [8] }, { account_ids: [8] }])
      await expect(cardOf(page, 3).locator('p')).toHaveText('alex')
    })
  }

  test('Save, no answer within 15 seconds: not_kept, closable again, the ticks kept', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_members').click()
    await tickOf(page, 8).check()
    const never = held()
    membering.now = () => never.reply
    await endButton(page, SET_EN.keep).click()
    await expect(endButton(page, SET_EN.keep)).toBeDisabled()
    await page.clock.runFor(ANSWER_WAIT - 100)
    await settle()
    await expect(endButton(page, SET_EN.keep)).toBeDisabled()
    await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveCount(0)
    await page.clock.runFor(100)
    await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
    await expect(tickOf(page, 8)).toBeChecked()
    await expect(tickOf(page, 11)).toBeChecked()
    await endButton(page, EN.cancel).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    await expect(cardButton(page, 3, 'g_members')).toBeFocused()
  })

  test('Save, a 401 goes to the sign-in, asking nothing', async ({ page, backend }) => {
    membering.now = () => ({ status: 401, body: { detail: 'not_authenticated' } })
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_members').click()
    await tickOf(page, 8).check()
    await endButton(page, SET_EN.keep).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.locator('dialog')).toHaveCount(0)
  })

  test('Save, the anti-forgery token not the session’s: not_kept, not sent again behind their back; Save again saves', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 3, 'g_members').click()
    await tickOf(page, 8).check()
    backend.csrfToken = 'renewed-token'
    backend.on('GET', SESSION, () => ({ status: 200, body: { ...WORKBENCH_SESSION, role: 'supervisor', csrf_token: 'renewed-token' } }))
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
    await settle()
    expect(memberSaves(backend, 3)).toHaveLength(1)
    await endButton(page, SET_EN.keep).click()
    await expect(page.locator('.wb-group-ask')).toHaveCount(0)
    expect(memberSaves(backend, 3).map((call) => call.headers['x-csrf-token'])).toEqual([
      WORKBENCH_SESSION.csrf_token,
      'renewed-token',
    ])
  })

  test('New group, then its members chosen in the dialog that opened by itself: saved, its card says who', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await openGroups(page)
    await newButton(page).click()
    await nameBox(page).fill('Night shift')
    groups.now = groupsOf([...WORKBENCH_GROUPS, workbenchGroup(9, 'Night shift')])
    await endButton(page, SET_EN.g_create).click()
    const dialog = membersAsk(page, 'Night shift')
    await expect(dialog).toBeVisible()
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(6)
    await expect(page.locator('.wb-group-ask input:checked')).toHaveCount(0)
    await expect(cardOf(page, 9).locator('p')).toHaveText(SET_EN.g_none)
    await tickOf(page, 12).check()
    await tickOf(page, 10).check()
    await endButton(page, SET_EN.keep).click()
    await expect(dialog).toHaveCount(0)
    expect(memberSaves(backend, 9).map((call) => call.body)).toEqual([{ account_ids: [12, 10] }])
    await expect(cardOf(page, 9).locator('p')).toHaveText('farah, priya')
    await expect(newButton(page)).toBeFocused()
  })

  test('the members’ dialog sits in the middle from 1000 pixels', async ({ page, backend }) => {
    await opened(page, backend)
    await openGroups(page)
    await cardButton(page, 1, 'g_members').click()
    await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(7)
    const sheet = (await page.locator('.wb-group-ask').boundingBox())!
    expect(Math.abs(sheet.x + sheet.width / 2 - 640)).toBeLessThan(1)
    expect(Math.abs(sheet.y + sheet.height / 2 - 400)).toBeLessThan(1)
    expect(sheet.width).toBeLessThanOrEqual(480)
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

  // -- the topics (CHAT-TASK-124) ---------------------------------------------------

  test.describe('the topics', () => {
    test.beforeEach(() => {
      categories.now = categoriesOf(WORKBENCH_TOPICS)
    })

    test('in the answer’s order: the place, the description only when there is one, the group each goes to; the ends’ arrows off; in Chinese too', async ({
      page,
      backend,
    }) => {
      await opened(page, backend)
      await openTopics(page)
      await expect(partOf(page, 'p_topics')).toHaveAttribute('aria-current', 'true')
      await expect(topicCards(page)).toHaveCount(4)
      await expect(page.getByRole('heading', { level: 2, name: SET_EN.p_topics, exact: true })).toBeVisible()
      await expect(page.getByText(SET_EN.t_sub, { exact: true })).toBeVisible()
      expect(await shownTopics(page)).toEqual([
        ['1', 'Room bookings', 'New bookings, changes, cancellations and check-in times', 'Goes to Bookings'],
        ['2', 'Bills and refunds', 'Invoices, deposits, refunds and failed payments', 'Goes to Billing'],
        ['3', 'Weddings and events', 'Venue hire, catering and groups of 10 or more', 'Goes to Events'],
        ['4', 'Airport pick-up', null, 'Goes to Bookings'],
      ])
      await expect(arrowOf(page, 'Room bookings', 'up')).toBeDisabled()
      await expect(arrowOf(page, 'Room bookings', 'down')).toBeEnabled()
      await expect(arrowOf(page, 'Bills and refunds', 'up')).toBeEnabled()
      await expect(arrowOf(page, 'Bills and refunds', 'down')).toBeEnabled()
      await expect(arrowOf(page, 'Airport pick-up', 'up')).toBeEnabled()
      await expect(arrowOf(page, 'Airport pick-up', 'down')).toBeDisabled()
      for (const card of await topicCards(page).all()) {
        await expect(card.locator('.wb-does button')).toHaveText([SET_EN.edit, SET_EN.del])
      }
      await expect(newTopic(page)).toBeEnabled()
      await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
      await expect(topicCards(page).nth(0).locator('.wb-topic-to')).toHaveCSS('color', rgb(LIGHT['--wb-text']))
      // Read once each: the groups for Assignment as well.
      expect(categoryReads(backend)).toBe(1)
      expect(groupReads(backend)).toBe(2)
      expect(backend.calls.filter((call) => call.path === CATEGORIES).map((call) => call.query)).toEqual([{}])

      await page.getByRole('button', { name: '中文', exact: true }).click()
      await expect(page.getByRole('heading', { level: 2, name: SET_ZH.p_topics, exact: true })).toBeVisible()
      await expect(page.getByText(SET_ZH.t_sub, { exact: true })).toBeVisible()
      expect((await shownTopics(page)).map((each) => each[3])).toEqual(['进「Bookings」', '进「Billing」', '进「Events」', '进「Bookings」'])
      await expect(arrowOf(page, 'Room bookings', 'up', true)).toBeDisabled()
      await expect(arrowOf(page, 'Airport pick-up', 'down', true)).toBeDisabled()
      await expect(topicCards(page).nth(0).locator('.wb-does button')).toHaveText([SET_ZH.edit, SET_ZH.del])
      await expect(newTopic(page, true)).toBeVisible()
      expect(categoryReads(backend)).toBe(1)
    })

    test('shown only once the groups are in too: the bones meanwhile', async ({ page, backend }) => {
      await opened(page, backend)
      await setButton(page).click()
      await expect(box(page, 'r_max')).toHaveValue('5')
      const later = held()
      groups.now = later.reply
      await partOf(page, 'p_topics').click()
      await settle()
      await expect(page.locator('.wb-set-bones')).toBeVisible()
      await expect(topicCards(page)).toHaveCount(0)
      later.release(groupsOf())
      await expect(topicCards(page)).toHaveCount(4)
    })

    for (const { what, set } of [
      { what: 'the categories 503', set: () => (categories.now = UNREACHABLE) },
      { what: 'the groups 503', set: () => (groups.now = UNREACHABLE) },
      {
        what: 'a category without its description',
        set: () => (categories.now = categoriesOf([{ id: 1, name: 'Bills', group: { id: 2, name: 'Billing' }, position: 0 }])),
      },
      { what: 'a category whose group has no name', set: () => (categories.now = categoriesOf([{ ...WORKBENCH_TOPICS[0], group: { id: 1 } }])) },
      { what: 'a position not whole', set: () => (categories.now = categoriesOf([{ ...WORKBENCH_TOPICS[0], position: 0.5 }])) },
    ]) {
      test(`${what}: not read, set_bad; Try again reads both`, async ({ page, backend }) => {
        await opened(page, backend)
        await setButton(page).click()
        await expect(box(page, 'r_max')).toHaveValue('5')
        set()
        await partOf(page, 'p_topics').click()
        await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
        await expect(page.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
        await expect(topicCards(page)).toHaveCount(0)
        await expect(newTopic(page)).toHaveCount(0)
        groups.now = groupsOf()
        categories.now = categoriesOf(WORKBENCH_TOPICS)
        const groupsBefore = groupReads(backend)
        const categoriesBefore = categoryReads(backend)
        await page.getByRole('button', { name: EN.retry, exact: true }).click()
        await expect(topicCards(page)).toHaveCount(4)
        expect(groupReads(backend)).toBe(groupsBefore + 1)
        expect(categoryReads(backend)).toBe(categoriesBefore + 1)
      })
    }

    test('none yet: t_none_h and t_none_sub naming the default group; without one, t_none_sub_no; New topic on', async ({
      page,
      backend,
    }) => {
      categories.now = categoriesOf([])
      await opened(page, backend)
      await openTopics(page)
      await expect(page.getByRole('heading', { name: SET_EN.t_none_h, exact: true })).toBeVisible()
      await expect(page.getByText(filledIn(SET_EN.t_none_sub, { default: 'Bookings' }), { exact: true })).toBeVisible()
      await expect(newTopic(page)).toBeEnabled()
      await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
      await page.getByRole('button', { name: '中文', exact: true }).click()
      await expect(page.getByRole('heading', { name: SET_ZH.t_none_h, exact: true })).toBeVisible()
      await expect(page.getByText('现在所有对话都进「Bookings」。', { exact: true })).toBeVisible()

      await page.getByRole('button', { name: 'English', exact: true }).click()
      await inboxButton(page).click()
      groups.now = groupsOf(WORKBENCH_GROUPS.map((group) => ({ ...group, default: false })))
      await openTopics(page)
      await expect(page.getByRole('heading', { name: SET_EN.t_none_h, exact: true })).toBeVisible()
      await expect(page.getByText(SET_EN.t_none_sub_no, { exact: true })).toBeVisible()
      await expect(newTopic(page)).toBeEnabled()
      await newTopic(page).click()
      await expect(askOf(page, SET_EN.t_new)).toBeVisible()
    })

    test('ten: t_full in yellow and New topic not to be pressed; one deleted, it can be again', async ({ page, backend }) => {
      const ten = [
        ...WORKBENCH_TOPICS,
        ...['Spa', 'Breakfast', 'Parking', 'Long stays', 'Lost property', 'Feedback'].map((name, index) =>
          workbenchCategory(21 + index, name, { id: 1, name: 'Bookings' }, 4 + index),
        ),
      ]
      categories.now = categoriesOf(ten)
      backend.on('DELETE', topicPath(26), () => DONE)
      await opened(page, backend)
      await openTopics(page)
      await expect(topicCards(page)).toHaveCount(10)
      const notice = page.locator('.wb-settings .wb-notice-warn')
      await expect(notice).toHaveText(SET_EN.t_full)
      await expect(notice).toHaveCSS('color', rgb(LIGHT['--wb-warn-text']))
      await expect(newTopic(page)).toHaveAttribute('aria-disabled', 'true')
      await expect(newTopic(page)).toHaveCSS('background-color', rgb(LIGHT['--wb-busy']))
      await newTopic(page).evaluate((button: HTMLElement) => button.click())
      await settle()
      await expect(page.locator('dialog')).toHaveCount(0)
      await expect(page.locator('.wb-place').last()).toHaveText('10')
      await expect(arrowOf(page, 'Feedback', 'down')).toBeDisabled()

      await topicButton(page, 26, 'del').click()
      await endButton(page, SET_EN.t_del).click()
      await expect(page.locator('dialog')).toHaveCount(0)
      await expect(topicCards(page)).toHaveCount(9)
      await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
      await expect(newTopic(page)).not.toHaveAttribute('aria-disabled', /.*/)
      await newTopic(page).click()
      await expect(askOf(page, SET_EN.t_new)).toBeVisible()
    })

    test('no group at all: t_need_group in yellow, New topic not to be pressed', async ({ page, backend }) => {
      groups.now = groupsOf([])
      categories.now = categoriesOf([])
      await opened(page, backend)
      await openTopics(page)
      const notice = page.locator('.wb-settings .wb-notice-warn')
      await expect(notice).toHaveText(SET_EN.t_need_group)
      await expect(notice).toHaveAttribute('role', 'status')
      await expect(page.getByRole('heading', { name: SET_EN.t_none_h, exact: true })).toBeVisible()
      await expect(page.getByText(SET_EN.t_none_sub_no, { exact: true })).toBeVisible()
      await expect(newTopic(page)).toHaveAttribute('aria-disabled', 'true')
      await newTopic(page).evaluate((button: HTMLElement) => button.click())
      await settle()
      await expect(page.locator('dialog')).toHaveCount(0)
      await page.getByRole('button', { name: '中文', exact: true }).click()
      await expect(page.locator('.wb-settings .wb-notice-warn')).toHaveText(SET_ZH.t_need_group)
    })

    test('names and descriptions that look like markup are shown as they are', async ({ page, backend }) => {
      const name = '<b>VIP</b>'
      const description = '<img src=x onerror=alert(1)> & <i>more</i>'
      categories.now = categoriesOf([workbenchCategory(5, name, { id: 3, name: '<u>Events</u>' }, 0, description)])
      await opened(page, backend)
      await openTopics(page)
      await expect(topicCards(page)).toHaveCount(1)
      expect(await shownTopics(page)).toEqual([['1', name, description, 'Goes to <u>Events</u>']])
      await expect(topicCards(page).locator('b, i, img, u')).toHaveCount(0)
    })

    test('from a group topics go to: Go to Topics opens them', async ({ page, backend }) => {
      await opened(page, backend)
      await openGroups(page)
      await cardButton(page, 2, 'del').click()
      await expect(page.locator('.wb-group-ask .wb-group-sub')).toHaveText(filledIn(SET_EN.g_stuck_topics, { topics: 'Bills and refunds' }))
      await endButton(page, SET_EN.g_to_topics).click()
      await expect(page.locator('dialog')).toHaveCount(0)
      await expect(partOf(page, 'p_topics')).toHaveAttribute('aria-current', 'true')
      await expect(topicCards(page)).toHaveCount(4)
      expect(categoryReads(backend)).toBe(2)
      expect(backend.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)
    })

    // -- a new topic, and an edit ---------------------------------------------------

    test('New topic: exactly name, description and group_id, trimmed, the line breaks and tabs as spaces; once; held meanwhile; last, the focus back', async ({
      page,
      backend,
    }) => {
      const answer = held()
      backend.on('POST', CATEGORIES, () => answer.reply)
      await opened(page, backend)
      await openTopics(page)
      await newTopic(page).click()
      const dialog = askOf(page, SET_EN.t_new)
      await expect(dialog).toBeVisible()
      await expect(topicName(page)).toBeFocused()
      await expect(page.locator('.wb-group-ask .wb-label')).toHaveText([SET_EN.t_name, SET_EN.t_desc, SET_EN.t_group])
      await expect(page.locator('.wb-group-ask .wb-hint')).toHaveText([SET_EN.t_name_sub, SET_EN.t_desc_sub])
      await expect(countsOf(page)).toHaveText(['0/24', '0/255'])
      // No group chosen yet: Create topic off, the groups in the answer's order.
      await expect(topicGroup(page)).toHaveValue('')
      await expect(topicGroup(page).locator('option')).toHaveText([SET_EN.r_pick, 'Bookings', 'Billing', 'Events', 'Weekend team'])
      await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([EN.cancel, SET_EN.t_create])
      await expect(endButton(page, SET_EN.t_create)).toBeDisabled()

      await topicName(page).fill('  Spa and massage  ')
      await topicDescription(page).fill(' Opening hours,\ttreatments\nand spa bookings \n')
      await expect(countsOf(page)).toHaveText(['15/24', '42/255'])
      await topicGroup(page).selectOption('1')
      await expect(endButton(page, SET_EN.t_create)).toBeEnabled()
      await endButton(page, SET_EN.t_create).evaluate((button: HTMLElement) => {
        button.click()
        button.click()
      })
      await expect(endButton(page, SET_EN.t_create)).toBeDisabled()
      await expect(topicName(page)).toHaveAttribute('readonly', '')
      await expect(topicGroup(page)).toBeDisabled()
      await expect(partOf(page, 'p_groups')).toBeDisabled()
      await page.keyboard.press('Escape')
      await settle()
      await expect(dialog).toBeVisible()
      const sent = topicCreates(backend)
      expect(sent).toHaveLength(1)
      expect(sent[0].body).toEqual({ name: 'Spa and massage', description: 'Opening hours, treatments and spa bookings', group_id: 1 })
      expect(sent[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
      expect(sent[0].headers['content-type']).toBe('application/json')

      answer.release({
        status: 201,
        body: workbenchCategory(15, 'Spa and massage', { id: 1, name: 'Bookings' }, 4, 'Opening hours, treatments and spa bookings'),
      })
      await expect(dialog).toHaveCount(0)
      await expect(topicNames(page)).toHaveText(['Room bookings', 'Bills and refunds', 'Weddings and events', 'Airport pick-up', 'Spa and massage'])
      expect((await shownTopics(page))[4]).toEqual(['5', 'Spa and massage', 'Opening hours, treatments and spa bookings', 'Goes to Bookings'])
      await expect(newTopic(page)).toBeFocused()
      await expect(arrowOf(page, 'Airport pick-up', 'down')).toBeEnabled()
      await expect(arrowOf(page, 'Spa and massage', 'down')).toBeDisabled()
      await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
      expect(topicCreates(backend)).toHaveLength(1)
    })

    test('New topic, a description of only blanks is sent as null; Esc, Cancel and the close button send nothing, the focus back', async ({
      page,
      backend,
    }) => {
      backend.on('POST', CATEGORIES, () => ({ status: 201, body: workbenchCategory(15, 'Spa', { id: 2, name: 'Billing' }, 4) }))
      await opened(page, backend)
      await openTopics(page)
      for (const shut of [
        () => page.keyboard.press('Escape'),
        () => endButton(page, EN.cancel).click(),
        () => page.locator('.wb-group-ask .wb-close').click(),
      ]) {
        await newTopic(page).click()
        await topicName(page).fill('Spa')
        await shut()
        await expect(page.locator('.wb-group-ask')).toHaveCount(0)
        await expect(newTopic(page)).toBeFocused()
      }
      await settle()
      expect(topicCreates(backend)).toHaveLength(0)

      // What was typed is gone.
      await newTopic(page).click()
      await expect(topicName(page)).toHaveValue('')
      await topicName(page).fill('Spa')
      await topicDescription(page).fill(' \n\t ')
      await expect(countsOf(page)).toHaveText(['3/24', '0/255'])
      await topicGroup(page).selectOption('2')
      await endButton(page, SET_EN.t_create).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      expect(topicCreates(backend).map((call) => call.body)).toEqual([{ name: 'Spa', description: null, group_id: 2 }])
      expect((await shownTopics(page))[4]).toEqual(['5', 'Spa', null, 'Goes to Billing'])
    })

    test('Edit: as read; only what changed is sent; nothing changed sends nothing; a description emptied is null; the card as answered, the focus back on its Edit', async ({
      page,
      backend,
    }) => {
      patchesEcho(backend, WORKBENCH_TOPICS)
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 12, 'edit').click()
      const dialog = askOf(page, SET_EN.t_edit_h)
      await expect(dialog).toBeVisible()
      await expect(topicName(page)).toHaveValue('Bills and refunds')
      await expect(topicDescription(page)).toHaveValue('Invoices, deposits, refunds and failed payments')
      await expect(topicGroup(page)).toHaveValue('2')
      await expect(topicGroup(page).locator('option')).toHaveText(['Bookings', 'Billing', 'Events', 'Weekend team'])
      await expect(countsOf(page)).toHaveText(['17/24', '47/255'])
      await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([EN.cancel, SET_EN.keep])

      // Only blanks around: nothing changed, nothing sent.
      await topicName(page).fill('  Bills and refunds ')
      await topicDescription(page).fill('Invoices, deposits, refunds and failed payments\n')
      await endButton(page, SET_EN.keep).click()
      await expect(dialog).toHaveCount(0)
      await expect(topicButton(page, 12, 'edit')).toBeFocused()
      await settle()
      expect(topicPatches(backend)).toEqual([])

      // The group alone.
      await topicButton(page, 12, 'edit').click()
      await topicGroup(page).selectOption('3')
      await endButton(page, SET_EN.keep).click()
      await expect(dialog).toHaveCount(0)
      await expect(topicCard(page, 12).locator('.wb-topic-to')).toHaveText('Goes to Events')
      await expect(topicButton(page, 12, 'edit')).toBeFocused()

      // The name and the description emptied.
      await topicButton(page, 12, 'edit').click()
      await expect(topicGroup(page)).toHaveValue('3')
      await topicName(page).fill('Bills')
      await topicDescription(page).fill('   ')
      await endButton(page, SET_EN.keep).click()
      await expect(dialog).toHaveCount(0)
      expect(await shownTopics(page)).toEqual([
        ['1', 'Room bookings', 'New bookings, changes, cancellations and check-in times', 'Goes to Bookings'],
        ['2', 'Bills', null, 'Goes to Events'],
        ['3', 'Weddings and events', 'Venue hire, catering and groups of 10 or more', 'Goes to Events'],
        ['4', 'Airport pick-up', null, 'Goes to Bookings'],
      ])

      // A description given to one without, its line breaks as spaces.
      await topicButton(page, 14, 'edit').click()
      await expect(topicDescription(page)).toHaveValue('')
      await topicDescription(page).fill('Flights\nand taxis')
      await endButton(page, SET_EN.keep).click()
      await expect(dialog).toHaveCount(0)
      expect(topicPatches(backend)).toEqual([
        [12, { group_id: 3 }],
        [12, { name: 'Bills', description: null }],
        [14, { description: 'Flights and taxis' }],
      ])
      for (const call of backend.calls.filter((each) => each.method === 'PATCH')) {
        expect(call.headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
        expect(call.headers['content-type']).toBe('application/json')
      }
      await expect(topicCard(page, 14).locator('.wb-about > p:not(.wb-topic-to)')).toHaveText('Flights and taxis')
    })

    test('a topic whose group the answer does not have: none chosen, Save off until one is', async ({ page, backend }) => {
      categories.now = categoriesOf([workbenchCategory(5, 'Night calls', { id: 99, name: 'Night shift' }, 0)])
      patchesEcho(backend, [workbenchCategory(5, 'Night calls', { id: 99, name: 'Night shift' }, 0)])
      await opened(page, backend)
      await openTopics(page)
      await expect(topicCard(page, 5).locator('.wb-topic-to')).toHaveText('Goes to Night shift')
      await topicButton(page, 5, 'edit').click()
      await expect(topicGroup(page)).toHaveValue('')
      await expect(endButton(page, SET_EN.keep)).toBeDisabled()
      await topicName(page).press('Enter')
      await settle()
      expect(topicPatches(backend)).toEqual([])
      await topicGroup(page).selectOption('4')
      await expect(endButton(page, SET_EN.keep)).toBeEnabled()
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      expect(topicPatches(backend)).toEqual([[5, { group_id: 4 }]])
    })

    test('written badly: empty, blanks, 25 characters or emoji are t_long, 24 emoji right; half- and full-width digits t_number; 256 in the description t_desc_long; nothing sent', async ({
      page,
      backend,
    }) => {
      backend.on('POST', CATEGORIES, (request) => {
        const sent = request.postDataJSON() as { name: string; description: string | null }
        return { status: 201, body: workbenchCategory(15, sent.name, { id: 1, name: 'Bookings' }, 4, sent.description) }
      })
      await opened(page, backend)
      await openTopics(page)
      await newTopic(page).click()
      await topicGroup(page).selectOption('1')
      const error = page.locator('.wb-group-ask .wb-field-error')
      for (const { name, count } of [
        { name: '', count: '0/24' },
        { name: '  　 ', count: '0/24' },
        { name: 'x'.repeat(25), count: '25/24' },
        { name: '😀'.repeat(25), count: '25/24' },
      ]) {
        await topicName(page).fill(name)
        await expect(countsOf(page).nth(0)).toHaveText(count)
        await endButton(page, SET_EN.t_create).click()
        await expect(error).toHaveText(SET_EN.t_long)
        await expect(error).toHaveCSS('color', rgb(LIGHT['--wb-error']))
        await expect(topicName(page)).toHaveAttribute('aria-invalid', 'true')
        await expect(topicName(page)).toBeFocused()
        await expect(page.locator('.wb-group-ask .wb-hint')).toHaveText([SET_EN.t_desc_sub])
      }
      await expect(countsOf(page).nth(0)).toHaveCSS('color', rgb(LIGHT['--wb-error']))
      // Typing again: the red goes.
      await topicName(page).fill('😀'.repeat(24))
      await expect(error).toHaveCount(0)
      await expect(topicName(page)).not.toHaveAttribute('aria-invalid', /.*/)
      await expect(countsOf(page).nth(0)).toHaveText('24/24')
      await expect(countsOf(page).nth(0)).toHaveCSS('color', rgb(LIGHT['--wb-dim']))

      for (const name of ['24', ' 24 ', '２４', '0１']) {
        await topicName(page).fill(name)
        await endButton(page, SET_EN.t_create).click()
        await expect(error).toHaveText(SET_EN.t_number)
      }
      await topicName(page).fill('24-hour desk')
      await topicDescription(page).fill(`  ${'y'.repeat(256)}  `)
      await expect(countsOf(page)).toHaveText(['12/24', '256/255'])
      await expect(countsOf(page).nth(1)).toHaveCSS('color', rgb(LIGHT['--wb-error']))
      await endButton(page, SET_EN.t_create).click()
      await expect(error).toHaveText(SET_EN.t_desc_long)
      await expect(topicDescription(page)).toHaveAttribute('aria-invalid', 'true')
      await expect(topicDescription(page)).toBeFocused()
      await settle()
      expect(topicCreates(backend)).toHaveLength(0)

      // In Chinese the same.
      await endButton(page, EN.cancel).click()
      await page.getByRole('button', { name: '中文', exact: true }).click()
      await newTopic(page, true).click()
      await topicGroup(page, true).selectOption('1')
      await topicName(page, true).fill('１２３')
      await endButton(page, SET_ZH.t_create).click()
      await expect(error).toHaveText(SET_ZH.t_number)
      await topicName(page, true).fill('')
      await endButton(page, SET_ZH.t_create).click()
      await expect(error).toHaveText(SET_ZH.t_long)
      await topicName(page, true).fill('😀'.repeat(24))
      await topicDescription(page, true).fill(`${'y'.repeat(255)}  `)
      await endButton(page, SET_ZH.t_create).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      expect(topicCreates(backend).map((call) => call.body)).toEqual([
        { name: '😀'.repeat(24), description: 'y'.repeat(255), group_id: 1 },
      ])
    })

    // -- not done ----------------------------------------------------------------------

    test('the same name: t_taken in red, what was typed kept; Create again creates', async ({ page, backend }) => {
      let refused = true
      backend.on('POST', CATEGORIES, () => {
        if (!refused) return { status: 201, body: workbenchCategory(15, 'Rooms', { id: 1, name: 'Bookings' }, 4) }
        refused = false
        return { status: 409, body: { detail: 'name_taken' } }
      })
      await opened(page, backend)
      await openTopics(page)
      await newTopic(page).click()
      await topicName(page).fill('room bookings')
      await topicDescription(page).fill('Rooms')
      await topicGroup(page).selectOption('1')
      await endButton(page, SET_EN.t_create).click()
      const error = page.locator('.wb-group-ask .wb-field-error')
      await expect(error).toHaveText(SET_EN.t_taken)
      await expect(error).toHaveCSS('color', rgb(LIGHT['--wb-error']))
      await expect(topicName(page)).toHaveValue('room bookings')
      await expect(topicDescription(page)).toHaveValue('Rooms')
      await expect(topicGroup(page)).toHaveValue('1')
      await expect(endButton(page, SET_EN.t_create)).toBeEnabled()
      await topicName(page).fill('Rooms')
      await endButton(page, SET_EN.t_create).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      expect(topicCreates(backend)).toHaveLength(2)
    })

    test('the group just deleted: r_gone under it, the groups read again, none chosen; another chosen, it saves', async ({
      page,
      backend,
    }) => {
      let refused = true
      backend.on('PATCH', topicPath(13), () => {
        if (!refused) return { status: 200, body: { ...WORKBENCH_TOPICS[2], name: 'Weddings', group: { id: 2, name: 'Billing' } } }
        refused = false
        return { status: 404, body: { detail: 'group_not_found' } }
      })
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 13, 'edit').click()
      await topicName(page).fill('Weddings')
      await topicGroup(page).selectOption('4')
      const before = groupReads(backend)
      const categoriesBefore = categoryReads(backend)
      groups.now = groupsOf(WORKBENCH_GROUPS.filter((group) => group.id !== 4))
      await endButton(page, SET_EN.keep).click()
      const error = page.locator('.wb-group-ask .wb-field-error')
      await expect(error).toHaveText(SET_EN.r_gone)
      await expect(error).toHaveCSS('color', rgb(LIGHT['--wb-error']))
      await expect(topicGroup(page)).toHaveValue('')
      await expect(topicGroup(page)).toHaveAttribute('aria-invalid', 'true')
      await expect(topicGroup(page).locator('option')).toHaveText([SET_EN.r_pick, 'Bookings', 'Billing', 'Events'])
      await expect(endButton(page, SET_EN.keep)).toBeDisabled()
      await expect(topicName(page)).toHaveValue('Weddings')
      expect(groupReads(backend)).toBe(before + 1)
      expect(categoryReads(backend)).toBe(categoriesBefore)

      await topicGroup(page).selectOption('2')
      await expect(error).toHaveCount(0)
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      expect(topicPatches(backend)).toEqual([
        [13, { name: 'Weddings', group_id: 4 }],
        [13, { name: 'Weddings', group_id: 2 }],
      ])
    })

    test('the group just deleted, the groups not read again: none chosen all the same', async ({ page, backend }) => {
      backend.on('PATCH', topicPath(13), () => ({ status: 404, body: { detail: 'group_not_found' } }))
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 13, 'edit').click()
      await topicGroup(page).selectOption('4')
      const before = groupReads(backend)
      groups.now = UNREACHABLE
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask .wb-field-error')).toHaveText(SET_EN.r_gone)
      await expect(topicGroup(page)).toHaveValue('')
      await expect(endButton(page, SET_EN.keep)).toBeDisabled()
      await expect.poll(() => groupReads(backend)).toBe(before + 1)
    })

    test('the group just deleted, an earlier reading coming late: the group stays out, the topics read are taken', async ({
      page,
      backend,
    }) => {
      const replies: Reply[] = [UNREACHABLE, { status: 404, body: { detail: 'group_not_found' } }]
      backend.on('PATCH', topicPath(13), () => replies.shift()!)
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 13, 'edit').click()
      await topicGroup(page).selectOption('4')
      const before = groupReads(backend)
      const slow = held()
      groups.now = slow.reply
      categories.now = categoriesOf([...WORKBENCH_TOPICS, workbenchCategory(15, 'Spa', { id: 2, name: 'Billing' }, 4)])
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
      await expect.poll(() => groupReads(backend)).toBe(before + 1)
      groups.now = groupsOf(WORKBENCH_GROUPS.filter((group) => group.id !== 4))
      await endButton(page, SET_EN.keep).click()
      const options = topicGroup(page).locator('option')
      await expect(options).toHaveText([SET_EN.r_pick, 'Bookings', 'Billing', 'Events'])
      await expect(topicCards(page)).toHaveCount(4)
      slow.release(groupsOf())
      await expect(topicCards(page)).toHaveCount(5)
      await expect(options).toHaveText([SET_EN.r_pick, 'Bookings', 'Billing', 'Events'])
    })

    for (const reread of ['as saved', 'not read'] as const) {
      test(`Edit saved but its answer lost, read again ${reread}: put back as it was, each is sent again`, async ({ page, backend }) => {
        const topic = WORKBENCH_TOPICS[1]
        const saved = { ...topic, name: 'Bills', description: null, group: { id: 1, name: 'Bookings' } }
        let lost = true
        backend.on('PATCH', topicPath(12), () => {
          if (!lost) return { status: 200, body: topic }
          lost = false
          return UNREACHABLE
        })
        await opened(page, backend)
        await openTopics(page)
        await topicButton(page, 12, 'edit').click()
        await topicName(page).fill('Bills')
        await topicDescription(page).fill('')
        await topicGroup(page).selectOption('1')
        const before = categoryReads(backend)
        categories.now =
          reread === 'as saved' ? categoriesOf(WORKBENCH_TOPICS.map((each) => (each.id === 12 ? saved : each))) : UNREACHABLE
        await endButton(page, SET_EN.keep).click()
        await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
        await expect.poll(() => categoryReads(backend)).toBe(before + 1)
        await expect(topicCard(page, 12).locator('.wb-thing-name')).toHaveText(reread === 'as saved' ? 'Bills' : topic.name)
        await topicName(page).fill(topic.name)
        await topicDescription(page).fill(topic.description!)
        await topicGroup(page).selectOption('2')
        await endButton(page, SET_EN.keep).click()
        await expect(page.locator('.wb-group-ask')).toHaveCount(0)
        await expect(topicCard(page, 12).locator('.wb-thing-name')).toHaveText(topic.name)
        expect(topicPatches(backend)).toEqual([
          [12, { name: 'Bills', description: null, group_id: 1 }],
          [12, { name: topic.name, description: topic.description, group_id: 2 }],
        ])
      })
    }

    test('Edit not saved, then only another field changed: what was sent before and that, nothing else', async ({ page, backend }) => {
      let failed = false
      backend.on('PATCH', topicPath(12), () => {
        if (failed) return { status: 200, body: { ...WORKBENCH_TOPICS[1], description: 'Invoices' } }
        failed = true
        return UNREACHABLE
      })
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 12, 'edit').click()
      await topicName(page).fill('Bills')
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
      await topicName(page).fill('Bills and refunds')
      await topicDescription(page).fill('Invoices')
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      expect(topicPatches(backend)).toEqual([
        [12, { name: 'Bills' }],
        [12, { name: 'Bills and refunds', description: 'Invoices' }],
      ])
    })

    test('Edit whose answer was lost, then refused for its name and its group: what the first sent is sent each time', async ({
      page,
      backend,
    }) => {
      const topic = WORKBENCH_TOPICS[1]
      const replies: Reply[] = [
        UNREACHABLE,
        { status: 409, body: { detail: 'name_taken' } },
        { status: 404, body: { detail: 'group_not_found' } },
        { status: 200, body: topic },
      ]
      backend.on('PATCH', topicPath(12), () => replies.shift()!)
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 12, 'edit').click()
      await topicName(page).fill('Bills')
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
      await topicName(page).fill('Room bookings')
      await endButton(page, SET_EN.keep).click()
      const error = page.locator('.wb-group-ask .wb-field-error')
      await expect(error).toHaveText(SET_EN.t_taken)
      await topicName(page).fill(topic.name)
      await topicGroup(page).selectOption('4')
      await endButton(page, SET_EN.keep).click()
      await expect(error).toHaveText(SET_EN.r_gone)
      await topicGroup(page).selectOption('2')
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      expect(topicPatches(backend)).toEqual([
        [12, { name: 'Bills' }],
        [12, { name: 'Room bookings' }],
        [12, { name: topic.name, group_id: 4 }],
        [12, { name: topic.name }],
      ])
    })

    test('Edit refused outright, a 422: not_kept; put back as it was, it closes sending nothing', async ({ page, backend }) => {
      backend.on('PATCH', topicPath(12), () => ({ status: 422, body: { detail: 'invalid_request' } }))
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 12, 'edit').click()
      await topicName(page).fill('Bills')
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
      await topicName(page).fill('Bills and refunds')
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      await settle()
      expect(topicPatches(backend)).toEqual([[12, { name: 'Bills' }]])
    })

    test('an earlier reading coming after a save: what was saved stays', async ({ page, backend }) => {
      let failed = false
      backend.on('PATCH', topicPath(12), () => {
        if (failed) return { status: 200, body: { ...WORKBENCH_TOPICS[1], name: 'Bills' } }
        failed = true
        return UNREACHABLE
      })
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 12, 'edit').click()
      await topicName(page).fill('Bills')
      const before = categoryReads(backend)
      const slow = held()
      categories.now = slow.reply
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
      await expect.poll(() => categoryReads(backend)).toBe(before + 1)
      await endButton(page, SET_EN.keep).click()
      await expect(topicCard(page, 12).locator('.wb-thing-name')).toHaveText('Bills')
      slow.release(categoriesOf(WORKBENCH_TOPICS))
      await settle()
      await expect(topicCard(page, 12).locator('.wb-thing-name')).toHaveText('Bills')
    })

    for (const reread of ['ten', 'nine', 'not read'] as const) {
      test(`too_many_categories, read again and ${reread}: ${reread === 'ten' ? 'closed, t_full' : 'not_kept, Create again'}`, async ({
        page,
        backend,
      }) => {
        const nine = [
          ...WORKBENCH_TOPICS,
          ...['Spa', 'Breakfast', 'Parking', 'Long stays', 'Lost property'].map((name, index) =>
            workbenchCategory(21 + index, name, { id: 1, name: 'Bookings' }, 4 + index),
          ),
        ]
        categories.now = categoriesOf(nine)
        let refused = true
        backend.on('POST', CATEGORIES, () => {
          if (!refused) return { status: 201, body: workbenchCategory(30, 'Feedback', { id: 1, name: 'Bookings' }, 9) }
          refused = false
          return { status: 409, body: { detail: 'too_many_categories' } }
        })
        await opened(page, backend)
        await openTopics(page)
        await expect(topicCards(page)).toHaveCount(9)
        await newTopic(page).click()
        await topicName(page).fill('Feedback')
        await topicGroup(page).selectOption('1')
        const before = categoryReads(backend)
        categories.now =
          reread === 'ten'
            ? categoriesOf([...nine, workbenchCategory(29, 'Gifts', { id: 2, name: 'Billing' }, 9)])
            : reread === 'nine'
              ? categoriesOf(nine)
              : UNREACHABLE
        await endButton(page, SET_EN.t_create).click()
        if (reread === 'ten') {
          await expect(page.locator('.wb-group-ask')).toHaveCount(0)
          await expect(topicCards(page)).toHaveCount(10)
          await expect(page.locator('.wb-settings .wb-notice-warn')).toHaveText(SET_EN.t_full)
          await expect(newTopic(page)).toHaveAttribute('aria-disabled', 'true')
          await expect(newTopic(page)).toBeFocused()
        } else {
          const notice = page.locator('.wb-group-ask .wb-notice-err')
          await expect(notice).toHaveText(SET_EN.not_kept)
          await expect(notice).toHaveAttribute('role', 'alert')
          await expect(topicName(page)).toHaveValue('Feedback')
          await expect(endButton(page, SET_EN.t_create)).toBeEnabled()
          await expect(topicCards(page)).toHaveCount(9)
          await endButton(page, SET_EN.t_create).click()
          await expect(page.locator('.wb-group-ask')).toHaveCount(0)
          await expect(topicCards(page)).toHaveCount(10)
        }
        expect(categoryReads(backend)).toBe(before + 1)
        await expect(page.getByRole('heading', { name: SET_EN.set_bad })).toHaveCount(0)
      })
    }

    for (const { what, reply } of [
      { what: 'a 503', reply: UNREACHABLE },
      { what: 'no network', reply: { offline: true } as Reply },
      { what: 'a 201 not understood', reply: { status: 201, body: { id: 15, name: 'Spa' } } as Reply },
      { what: 'a 422', reply: { status: 422, body: { detail: 'invalid_request' } } as Reply },
      { what: 'a 409 of another kind', reply: { status: 409, body: { detail: 'conflict' } } as Reply },
    ]) {
      test(`New topic, ${what}: not_kept, what was typed kept, the part read again behind it; Create again creates`, async ({
        page,
        backend,
      }) => {
        let failed = false
        backend.on('POST', CATEGORIES, () => {
          if (failed) return { status: 201, body: workbenchCategory(16, 'Spa', { id: 2, name: 'Billing' }, 5) }
          failed = true
          return reply
        })
        await opened(page, backend)
        await openTopics(page)
        await newTopic(page).click()
        await topicName(page).fill('Spa')
        await topicDescription(page).fill('Massages')
        await topicGroup(page).selectOption('2')
        const before = categoryReads(backend)
        const groupsBefore = groupReads(backend)
        // Done after all, it seems: the part read again has it.
        categories.now = categoriesOf([...WORKBENCH_TOPICS, workbenchCategory(15, 'Spa', { id: 2, name: 'Billing' }, 4, 'Massages')])
        await endButton(page, SET_EN.t_create).click()
        const notice = askOf(page, SET_EN.t_new).locator('.wb-notice-err')
        await expect(notice).toHaveText(SET_EN.not_kept)
        await expect(notice).toHaveCSS('color', rgb(LIGHT['--wb-err-text']))
        await expect(topicName(page)).toHaveValue('Spa')
        await expect(topicDescription(page)).toHaveValue('Massages')
        await expect(topicGroup(page)).toHaveValue('2')
        await expect(endButton(page, SET_EN.t_create)).toBeEnabled()
        await expect(topicCards(page)).toHaveCount(5)
        expect(categoryReads(backend)).toBe(before + 1)
        expect(groupReads(backend)).toBe(groupsBefore + 1)

        await endButton(page, SET_EN.t_create).click()
        await expect(page.locator('.wb-group-ask')).toHaveCount(0)
        expect(topicCreates(backend)).toHaveLength(2)
      })
    }

    test('New topic, no answer within 15 seconds: not_kept, closable again, what was typed kept', async ({ page, backend }) => {
      const never = held()
      backend.on('POST', CATEGORIES, () => never.reply)
      await opened(page, backend)
      await openTopics(page)
      await newTopic(page).click()
      await topicName(page).fill('Spa')
      await topicGroup(page).selectOption('1')
      await endButton(page, SET_EN.t_create).click()
      await expect(endButton(page, SET_EN.t_create)).toBeDisabled()
      await page.clock.runFor(ANSWER_WAIT - 100)
      await settle()
      await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveCount(0)
      await page.clock.runFor(100)
      await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
      await expect(topicName(page)).toHaveValue('Spa')
      await expect(endButton(page, SET_EN.t_create)).toBeEnabled()
      await endButton(page, EN.cancel).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      await expect(newTopic(page)).toBeFocused()
    })

    test('Edit a topic just deleted: the dialog closes, its card goes, gone above the list, read again, the focus on New topic', async ({
      page,
      backend,
    }) => {
      backend.on('PATCH', topicPath(12), () => ({ status: 404, body: { detail: 'not_found' } }))
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 12, 'edit').click()
      await topicName(page).fill('Bills')
      const before = categoryReads(backend)
      categories.now = categoriesOf(WORKBENCH_TOPICS.filter((topic) => topic.id !== 12))
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      const notice = page.locator('.wb-settings .wb-notice-err')
      await expect(notice).toHaveText(SET_EN.gone)
      await expect(notice).toHaveAttribute('role', 'alert')
      await expect(topicNames(page)).toHaveText(['Room bookings', 'Weddings and events', 'Airport pick-up'])
      await expect(newTopic(page)).toBeFocused()
      expect(categoryReads(backend)).toBe(before + 1)
      // The next change: gone goes.
      await newTopic(page).click()
      await expect(notice).toHaveCount(0)
    })

    test('gone goes when a topic is moved, t_not_moved when a dialog is opened', async ({ page, backend }) => {
      backend.on('PATCH', topicPath(14), () => ({ status: 404, body: { detail: 'not_found' } }))
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 14, 'edit').click()
      await topicName(page).fill('Airport')
      categories.now = categoriesOf(WORKBENCH_TOPICS.slice(0, 3))
      await endButton(page, SET_EN.keep).click()
      const notice = page.locator('.wb-settings .wb-notice-err')
      await expect(notice).toHaveText(SET_EN.gone)
      const pending = held()
      backend.on('PATCH', topicPath(12), () => pending.reply)
      await arrowOf(page, 'Room bookings', 'down').click()
      await expect(notice).toHaveCount(0)
      pending.release(UNREACHABLE)
      await expect(notice).toHaveText(SET_EN.t_not_moved)
      await newTopic(page).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(1)
      await expect(notice).toHaveCount(0)
    })

    test('a 401 while saving goes to the sign-in, asking nothing', async ({ page, backend }) => {
      backend.on('PATCH', topicPath(12), () => ({ status: 401, body: { detail: 'not_authenticated' } }))
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 12, 'edit').click()
      await topicName(page).fill('Bills')
      await endButton(page, SET_EN.keep).click()
      await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
      await expect(page.locator('dialog')).toHaveCount(0)
    })

    test('the anti-forgery token not the session’s: not_kept, not sent again behind their back; Save again saves', async ({
      page,
      backend,
    }) => {
      patchesEcho(backend, WORKBENCH_TOPICS)
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 12, 'edit').click()
      await topicName(page).fill('Bills')
      backend.csrfToken = 'renewed-token'
      backend.on('GET', SESSION, () => ({ status: 200, body: { ...WORKBENCH_SESSION, role: 'supervisor', csrf_token: 'renewed-token' } }))
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
      await settle()
      expect(topicPatches(backend)).toHaveLength(1)
      await endButton(page, SET_EN.keep).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      await expect(topicCard(page, 12).locator('.wb-thing-name')).toHaveText('Bills')
      const sent = backend.calls.filter((call) => call.method === 'PATCH')
      expect(sent.map((call) => call.headers['x-csrf-token'])).toEqual([WORKBENCH_SESSION.csrf_token, 'renewed-token'])
    })

    // -- deleting -----------------------------------------------------------------------

    test('Delete: t_del_h first; Cancel and Esc send nothing; Delete topic deletes it once, its card goes, the focus on New topic', async ({
      page,
      backend,
    }) => {
      const answer = held()
      backend.on('DELETE', topicPath(14), () => answer.reply)
      await opened(page, backend)
      await openTopics(page)
      const dialog = askOf(page, filledIn(SET_EN.t_del_h, { topic: 'Airport pick-up' }))
      for (const shut of [() => endButton(page, EN.cancel).click(), () => page.keyboard.press('Escape')]) {
        await topicButton(page, 14, 'del').click()
        await expect(dialog).toBeVisible()
        await expect(dialog.locator('.wb-group-sub')).toHaveText(SET_EN.t_del_sub)
        await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([EN.cancel, SET_EN.t_del])
        await expect(endButton(page, SET_EN.t_del)).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
        await shut()
        await expect(dialog).toHaveCount(0)
        await expect(topicButton(page, 14, 'del')).toBeFocused()
      }
      await settle()
      expect(backend.calls.filter((call) => call.method === 'DELETE')).toHaveLength(0)

      await topicButton(page, 14, 'del').click()
      await endButton(page, SET_EN.t_del).evaluate((button: HTMLElement) => {
        button.click()
        button.click()
      })
      await expect(endButton(page, SET_EN.t_del)).toBeDisabled()
      await page.keyboard.press('Escape')
      await settle()
      await expect(dialog).toBeVisible()
      const sent = backend.calls.filter((call) => call.method === 'DELETE' && call.path === topicPath(14))
      expect(sent).toHaveLength(1)
      expect(sent[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
      expect(sent[0].headers['content-type']).toBeUndefined()
      expect(sent[0].body).toBeNull()
      answer.release(DONE)
      await expect(dialog).toHaveCount(0)
      await expect(topicNames(page)).toHaveText(['Room bookings', 'Bills and refunds', 'Weddings and events'])
      await expect(arrowOf(page, 'Weddings and events', 'down')).toBeDisabled()
      await expect(newTopic(page)).toBeFocused()
      await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
    })

    test('Delete, in Chinese: the question names it', async ({ page, backend }) => {
      await opened(page, backend)
      await page.getByRole('button', { name: '中文', exact: true }).click()
      await openTopics(page, true)
      await topicButton(page, 11, 'del', true).click()
      const dialog = askOf(page, '删除「Room bookings」？')
      await expect(dialog.locator('.wb-group-sub')).toHaveText(SET_ZH.t_del_sub)
      await expect(page.locator('.wb-group-ask .wb-ends button')).toHaveText([ZH.cancel, SET_ZH.t_del])
    })

    test('Delete one just deleted: the dialog closes, gone, read again', async ({ page, backend }) => {
      backend.on('DELETE', topicPath(13), () => ({ status: 404, body: { detail: 'not_found' } }))
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 13, 'del').click()
      const before = categoryReads(backend)
      categories.now = categoriesOf(WORKBENCH_TOPICS.filter((topic) => topic.id !== 13))
      await endButton(page, SET_EN.t_del).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      await expect(page.locator('.wb-settings .wb-notice-err')).toHaveText(SET_EN.gone)
      await expect(topicNames(page)).toHaveText(['Room bookings', 'Bills and refunds', 'Airport pick-up'])
      await expect(newTopic(page)).toBeFocused()
      expect(categoryReads(backend)).toBe(before + 1)
    })

    test('Delete, a 503: not_kept, read again behind it; Delete topic again deletes', async ({ page, backend }) => {
      let failed = false
      backend.on('DELETE', topicPath(13), () => {
        if (failed) return DONE
        failed = true
        return UNREACHABLE
      })
      await opened(page, backend)
      await openTopics(page)
      await topicButton(page, 13, 'del').click()
      const before = categoryReads(backend)
      await endButton(page, SET_EN.t_del).click()
      await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(SET_EN.not_kept)
      await expect.poll(() => categoryReads(backend)).toBe(before + 1)
      await endButton(page, SET_EN.t_del).click()
      await expect(page.locator('.wb-group-ask')).toHaveCount(0)
      await expect(topicCard(page, 13)).toHaveCount(0)
    })

    // -- the order ----------------------------------------------------------------------

    test('down and up: moved at once, then the two whose place changed, only position, one after the other; nothing in the part to be pressed meanwhile; the focus kept', async ({
      page,
      backend,
    }) => {
      const first = held()
      const second = held()
      backend.on('PATCH', topicPath(12), () => first.reply)
      backend.on('PATCH', topicPath(11), () => second.reply)
      await opened(page, backend)
      await openTopics(page)
      await arrowOf(page, 'Room bookings', 'down').click()
      // At once, before any answer.
      await expect(topicNames(page)).toHaveText(['Bills and refunds', 'Room bookings', 'Weddings and events', 'Airport pick-up'])
      await expect(page.locator('.wb-settings .wb-place')).toHaveText(['1', '2', '3', '4'])
      await expect(arrowOf(page, 'Room bookings', 'down')).toBeFocused()
      // Nothing in the part can be pressed, by aria-disabled; nor the other parts.
      const inPart = await page.locator('.wb-set-pane button').all()
      expect(inPart.length).toBe(17)
      for (const button of inPart) {
        await expect(button).toHaveAttribute('aria-disabled', 'true')
        expect(await button.evaluate((element) => (element as HTMLButtonElement).disabled)).toBe(false)
      }
      await expect(partOf(page, 'p_rules')).toBeDisabled()
      await expect(partOf(page, 'p_groups')).toBeDisabled()
      // One arrow only: two could undo each other.
      for (const button of [arrowOf(page, 'Weddings and events', 'down'), newTopic(page), topicButton(page, 13, 'edit')]) {
        await button.evaluate((element: HTMLElement) => element.click())
      }
      await settle()
      await expect(topicNames(page)).toHaveText(['Bills and refunds', 'Room bookings', 'Weddings and events', 'Airport pick-up'])
      await expect(page.locator('dialog')).toHaveCount(0)
      expect(topicPatches(backend)).toEqual([[12, { position: 0 }]])
      const patch = backend.calls.find((call) => call.method === 'PATCH')!
      expect(patch.headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
      expect(patch.headers['content-type']).toBe('application/json')

      first.release({ status: 200, body: { ...WORKBENCH_TOPICS[1], position: 0 } })
      await expect.poll(() => topicPatches(backend).length).toBe(2)
      expect(topicPatches(backend)).toEqual([
        [12, { position: 0 }],
        [11, { position: 1 }],
      ])
      await expect(arrowOf(page, 'Room bookings', 'down')).toHaveAttribute('aria-disabled', 'true')
      second.release({ status: 200, body: { ...WORKBENCH_TOPICS[0], position: 1 } })
      await expect(arrowOf(page, 'Room bookings', 'down')).not.toHaveAttribute('aria-disabled', /.*/)
      await expect(arrowOf(page, 'Room bookings', 'down')).toBeFocused()
      await expect(arrowOf(page, 'Bills and refunds', 'up')).toBeDisabled()
      await expect(partOf(page, 'p_rules')).toBeEnabled()
      await expect(topicNames(page)).toHaveText(['Bills and refunds', 'Room bookings', 'Weddings and events', 'Airport pick-up'])
      await expect(page.locator('.wb-settings .wb-notice')).toHaveCount(0)
      const reads = categoryReads(backend)

      // Back up to the top: its up arrow off now, the focus on its down arrow; by the keyboard.
      patchesEcho(backend, [
        { ...WORKBENCH_TOPICS[1], position: 0 },
        { ...WORKBENCH_TOPICS[0], position: 1 },
      ])
      await arrowOf(page, 'Room bookings', 'up').focus()
      await page.keyboard.press('Enter')
      await expect(topicNames(page)).toHaveText(['Room bookings', 'Bills and refunds', 'Weddings and events', 'Airport pick-up'])
      await expect(arrowOf(page, 'Room bookings', 'up')).toBeDisabled()
      await expect(arrowOf(page, 'Room bookings', 'down')).toBeFocused()
      expect(topicPatches(backend).slice(2)).toEqual([
        [11, { position: 0 }],
        [12, { position: 1 }],
      ])
      // Nothing read again, nothing else sent.
      expect(categoryReads(backend)).toBe(reads)
      expect(topicCreates(backend)).toHaveLength(0)
    })

    for (const end of ['done', 'not done'] as const) {
      test(`the focus moved elsewhere while the order is on its way stays there: ${end}`, async ({ page, backend }) => {
        const first = held()
        const second = held()
        backend.on('PATCH', topicPath(12), () => first.reply)
        backend.on('PATCH', topicPath(11), () => second.reply)
        await opened(page, backend)
        await openTopics(page)
        await arrowOf(page, 'Room bookings', 'down').click()
        await expect(arrowOf(page, 'Room bookings', 'down')).toBeFocused()
        // The language, by the keyboard: the page drawn again.
        const language = page.getByRole('button', { name: '中文', exact: true })
        await language.focus()
        await page.keyboard.press('Enter')
        await expect(page.getByRole('heading', { level: 2, name: SET_ZH.p_topics, exact: true })).toBeVisible()
        await expect(language).toBeFocused()
        first.release({ status: 200, body: { ...WORKBENCH_TOPICS[1], position: 0 } })
        await expect.poll(() => topicPatches(backend).length).toBe(2)
        await expect(language).toBeFocused()
        second.release(end === 'done' ? { status: 200, body: { ...WORKBENCH_TOPICS[0], position: 1 } } : UNREACHABLE)
        await expect(partOf(page, 'p_rules', true)).toBeEnabled()
        if (end === 'not done') await expect(page.locator('.wb-settings .wb-notice-err')).toHaveText(SET_ZH.t_not_moved)
        await expect(language).toBeFocused()
      })
    }

    for (const from of ['nowhere', 'another button'] as const) {
      test(`an arrow pressed without taking the focus, from ${from}: the focus on it all the same`, async ({ page, backend }) => {
        const first = held()
        patchesEcho(backend, WORKBENCH_TOPICS)
        backend.on('PATCH', topicPath(12), () => first.reply)
        await opened(page, backend)
        await openTopics(page)
        const arrow = arrowOf(page, 'Room bookings', 'down')
        await expect(arrow).toBeEnabled()
        if (from === 'another button') await topicButton(page, 14, 'edit').focus()
        else await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
        await arrow.evaluate((element: HTMLElement) => element.click())
        await expect(arrow).toBeFocused()
        first.release({ status: 200, body: { ...WORKBENCH_TOPICS[1], position: 0 } })
        await expect(partOf(page, 'p_rules')).toBeEnabled()
        await expect(arrow).toBeFocused()
      })
    }

    test('signed out midway: those not sent are not sent', async ({ page, backend }) => {
      const first = held()
      backend.on('PATCH', topicPath(12), () => first.reply)
      backend.on('PATCH', topicPath(11), () => UNREACHABLE)
      backend.on('DELETE', SESSION, () => DONE)
      await opened(page, backend)
      await openTopics(page)
      await arrowOf(page, 'Room bookings', 'down').click()
      await expect.poll(() => topicPatches(backend).length).toBe(1)
      await page.getByRole('button', { name: EN.out, exact: true }).click()
      await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
      first.release({ status: 200, body: { ...WORKBENCH_TOPICS[1], position: 0 } })
      await settle()
      expect(topicPatches(backend)).toEqual([[12, { position: 0 }]])
    })

    test('to the bottom: its down arrow off, the focus on its up arrow', async ({ page, backend }) => {
      patchesEcho(backend, WORKBENCH_TOPICS)
      await opened(page, backend)
      await openTopics(page)
      await arrowOf(page, 'Weddings and events', 'down').click()
      await expect(topicNames(page)).toHaveText(['Room bookings', 'Bills and refunds', 'Airport pick-up', 'Weddings and events'])
      await expect(arrowOf(page, 'Weddings and events', 'down')).toBeDisabled()
      await expect(arrowOf(page, 'Weddings and events', 'up')).toBeFocused()
      expect(topicPatches(backend)).toEqual([
        [14, { position: 2 }],
        [13, { position: 3 }],
      ])
    })

    for (const { what, positions, sent } of [
      { what: 'all the same', positions: [0, 0, 0, 0], sent: [[13, { position: 1 }], [12, { position: 2 }], [14, { position: 3 }]] },
      { what: 'with gaps', positions: [2, 5, 9, 9], sent: [[11, { position: 0 }], [13, { position: 1 }], [12, { position: 2 }], [14, { position: 3 }]] },
    ]) {
      test(`positions ${what}: moved right, those not at their place sent theirs from the top`, async ({ page, backend }) => {
        categories.now = categoriesOf(placedAt(positions))
        patchesEcho(backend, placedAt(positions))
        await opened(page, backend)
        await openTopics(page)
        await arrowOf(page, 'Weddings and events', 'up').click()
        await expect(topicNames(page)).toHaveText(['Room bookings', 'Weddings and events', 'Bills and refunds', 'Airport pick-up'])
        await expect.poll(() => topicPatches(backend).length).toBe(sent.length)
        await expect(arrowOf(page, 'Weddings and events', 'up')).toBeEnabled()
        await expect(arrowOf(page, 'Weddings and events', 'up')).toBeFocused()
        expect(topicPatches(backend)).toEqual(sent)
        // The numbers as answered: moving again sends only the two.
        await arrowOf(page, 'Weddings and events', 'up').click()
        await expect(topicNames(page)).toHaveText(['Weddings and events', 'Room bookings', 'Bills and refunds', 'Airport pick-up'])
        await expect.poll(() => topicPatches(backend).length).toBe(sent.length + 2)
        expect(topicPatches(backend).slice(sent.length)).toEqual([
          [13, { position: 0 }],
          [11, { position: 1 }],
        ])
        await expect(arrowOf(page, 'Weddings and events', 'down')).toBeFocused()
      })
    }

    test('one not done midway: stopped, the rest not sent, the part read again, its order shown under t_not_moved; the focus kept', async ({
      page,
      backend,
    }) => {
      const topics = placedAt([0, 1, 2, 5])
      categories.now = categoriesOf(topics)
      patchesEcho(backend, topics)
      backend.on('PATCH', topicPath(12), () => UNREACHABLE)
      await opened(page, backend)
      await openTopics(page)
      // Read before the answer changes, or the page may start from the changed one.
      await expect(topicCards(page)).toHaveCount(4)
      const before = categoryReads(backend)
      // As read now: Weddings and events moved, Bills and refunds not, Airport pick-up as it was.
      categories.now = categoriesOf([topics[0], { ...topics[1], position: 1 }, { ...topics[2], position: 1 }, topics[3]])
      await arrowOf(page, 'Bills and refunds', 'down').click()
      const notice = page.locator('.wb-settings .wb-notice-err')
      await expect(notice).toHaveText(SET_EN.t_not_moved)
      await expect(notice).toHaveAttribute('role', 'alert')
      await expect(notice).toHaveCSS('color', rgb(LIGHT['--wb-err-text']))
      await expect(topicNames(page)).toHaveText(['Room bookings', 'Bills and refunds', 'Weddings and events', 'Airport pick-up'])
      expect(topicPatches(backend)).toEqual([
        [13, { position: 1 }],
        [12, { position: 2 }],
      ])
      expect(categoryReads(backend)).toBe(before + 1)
      await expect(arrowOf(page, 'Bills and refunds', 'down')).toBeFocused()
      await expect(arrowOf(page, 'Bills and refunds', 'down')).toBeEnabled()
      // The next change: it goes.
      const pending = held()
      backend.on('PATCH', topicPath(12), () => pending.reply)
      await arrowOf(page, 'Bills and refunds', 'down').click()
      await expect(notice).toHaveCount(0)
      pending.release({ status: 200, body: { ...topics[1], position: 2 } })
    })

    for (const { what, set } of [
      { what: 'the card no longer there', set: () => (categories.now = categoriesOf(WORKBENCH_TOPICS.filter((topic) => topic.id !== 11))) },
      { what: 'its arrows both off', set: () => (categories.now = categoriesOf([WORKBENCH_TOPICS[0]])) },
      { what: 'the part not read', set: () => (categories.now = UNREACHABLE) },
    ]) {
      test(`not done, ${what} when read again: the focus on Topics on the left`, async ({ page, backend }) => {
        backend.on('PATCH', topicPath(12), () => ({ status: 409, body: { detail: 'conflict' } }))
        await opened(page, backend)
        await openTopics(page)
        // Read before the answer changes, or the page may start from the changed one.
        await expect(topicCards(page)).toHaveCount(4)
        set()
        await arrowOf(page, 'Room bookings', 'down').click()
        if (what === 'the part not read') {
          await expect(page.getByRole('heading', { name: SET_EN.set_bad, exact: true })).toBeVisible()
          await expect(topicCards(page)).toHaveCount(0)
        } else {
          await expect(page.locator('.wb-settings .wb-notice-err')).toHaveText(SET_EN.t_not_moved)
        }
        await expect(partOf(page, 'p_topics')).toBeFocused()
        expect(topicPatches(backend)).toEqual([[12, { position: 0 }]])
      })
    }

    test('a 401 while moving goes to the sign-in', async ({ page, backend }) => {
      backend.on('PATCH', topicPath(12), () => ({ status: 401, body: { detail: 'not_authenticated' } }))
      await opened(page, backend)
      await openTopics(page)
      await arrowOf(page, 'Room bookings', 'down').click()
      await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
      expect(topicPatches(backend)).toHaveLength(1)
    })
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
      await expect(parts.getByRole('button')).toHaveText([SET_EN.p_rules, SET_EN.p_groups, SET_EN.p_topics])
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

    // -- the browser's back (CHAT-TASK-174) ------------------------------------------

    async function intoSettings(page: Page, backend: FakeBackend) {
      await opened(page, backend)
      await accountButton(page).click()
      await menuOf(page).getByRole('button', { name: SET_EN.set, exact: true }).click()
      await expect(box(page, 'r_max')).toHaveValue('5')
      await expect.poll(() => onOwnEntry(page)).toBe(true)
    }

    test('the browser’s back from the settings goes to the chats, the focus on the account button; once more it leaves', async ({
      page,
      backend,
    }) => {
      await intoSettings(page, backend)
      await page.goBack()
      await expect(settingsOf(page)).toHaveCount(0)
      await listed(page)
      await expect(accountButton(page)).toBeFocused()
      await leaves(page)
    })

    test('the browser’s back with changes not saved asks leave_h, and again after keep editing; leave goes', async ({
      page,
      backend,
    }) => {
      await intoSettings(page, backend)
      await box(page, 'r_max').fill('8')
      for (let round = 0; round < 2; round += 1) {
        await page.goBack()
        await expect(leaveAsk(page)).toBeVisible()
        await leaveAsk(page).getByRole('button', { name: SET_EN.stay, exact: true }).click()
        await expect(leaveAsk(page)).toHaveCount(0)
        await expect(box(page, 'r_max')).toHaveValue('8')
        await expect(barWords(page)).toHaveText(SET_EN.unsaved)
        await expect.poll(() => onOwnEntry(page)).toBe(true)
      }
      await page.goBack()
      await leaveAsk(page).getByRole('button', { name: SET_EN.leave, exact: true }).click()
      await expect(settingsOf(page)).toHaveCount(0)
      await listed(page)
      await expect.poll(() => onOwnEntry(page)).toBe(false)
      expect(saves(backend)).toHaveLength(0)
      await leaves(page)
    })

    test('the browser’s back while saving does nothing, as the back button is off; saved, it goes back', async ({
      page,
      backend,
    }) => {
      await intoSettings(page, backend)
      await box(page, 'r_max').fill('8')
      const answer = held()
      saving.now = () => answer.reply
      await saveButton(page).click()
      await expect(page.getByRole('button', { name: IN_EN.back, exact: true })).toBeDisabled()
      await page.goBack()
      await settle()
      await expect(settingsOf(page)).toBeVisible()
      await expect(leaveAsk(page)).toHaveCount(0)
      await expect.poll(() => onOwnEntry(page)).toBe(true)

      answer.release(settingsAnswer({ max_auto_assigned: 8 }))
      await expect(barOf(page).locator('.wb-notice-ok')).toHaveText(SET_EN.saved)
      await expect(page.getByRole('button', { name: IN_EN.back, exact: true })).toBeEnabled()
      await page.goBack()
      await expect(settingsOf(page)).toHaveCount(0)
      await listed(page)
      expect(saves(backend)).toHaveLength(1)
    })

    test('opened wide over a chat, then narrowed: back goes to the chat, back again to the list, once more it leaves', async ({
      page,
      backend,
    }) => {
      await page.setViewportSize({ width: 1280, height: 800 })
      await opened(page, backend)
      await rowOf(page, 101).click()
      await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000101')
      await setButton(page).click()
      await expect(box(page, 'r_max')).toHaveValue('5')
      expect(await onOwnEntry(page)).toBe(false)

      await page.setViewportSize({ width: 375, height: 812 })
      await expect.poll(() => onOwnEntry(page)).toBe(true)
      await page.goBack()
      await expect(settingsOf(page)).toHaveCount(0)
      await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000101')
      await expect.poll(() => onOwnEntry(page)).toBe(true)

      await page.goBack()
      await expect(page.locator('.wb-conversation')).toHaveCount(0)
      await listed(page)
      await expect(rowOf(page, 101)).toBeFocused()
      await leaves(page)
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

      test(`the groups' dialogs fit across with long names, against the bottom edge, in ${zh ? 'Chinese' : 'English'}, and no button's words wrap`, async ({
        page,
        backend,
      }) => {
        const long = 'Weekend-and-public-holiday-bookings-team-for-the-east-coast-'.padEnd(64, 'x')
        const words = zh ? SET_ZH : SET_EN
        const inbox = zh ? IN_ZH : IN_EN
        backend.on('GET', SESSION, () => signedIn('supervisor', LONG))
        groups.now = groupsOf([
          workbenchGroup(1, long, { default: true, members: [workbenchGroupMember(7, LONG), workbenchGroupMember(8, 'x'.repeat(64))] }),
          workbenchGroup(2, `${long.slice(0, 60)} two`),
          workbenchGroup(3, 'Events'),
        ])
        categories.now = categoriesOf([
          workbenchCategory(1, 'y'.repeat(24), { id: 2, name: `${long.slice(0, 60)} two` }),
          workbenchCategory(2, 'Bills and refunds', { id: 2, name: `${long.slice(0, 60)} two` }),
        ])
        await opened(page, backend)
        if (zh) {
          await accountButton(page, LONG).click()
          await menuOf(page).getByRole('button', { name: '中文', exact: true }).click()
          await menuOf(page, true).getByRole('button', { name: IN_ZH.close, exact: true }).click()
          await expect(page.locator('dialog')).toHaveCount(0)
        }
        await accountButton(page, LONG, zh).click()
        await menuOf(page, zh).getByRole('button', { name: words.set, exact: true }).click()
        await partOf(page, 'p_groups', zh).click()
        await expect(cards(page)).toHaveCount(3)
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
        // New group the column's width.
        const pane = (await page.locator('.wb-set-intro').boundingBox())!
        expect(Math.abs((await newButton(page, zh).boundingBox())!.width - pane.width)).toBeLessThan(1)

        // New group, a name too long typed, against the bottom edge.
        await newButton(page, zh).click()
        await nameBox(page, zh).fill(long + long)
        await endButton(page, words.g_create).click()
        await expect(page.locator('.wb-group-ask .wb-field-error')).toHaveText(words.g_bad)
        const sheet = (await page.locator('.wb-group-ask').boundingBox())!
        expect(Math.abs(sheet.y + sheet.height - 812)).toBeLessThan(1)
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        await endButton(page, common(zh).cancel).click()

        // Renaming the long one, refused as not saved.
        backend.on('PATCH', `${GROUPS}/1`, () => UNREACHABLE)
        await cardButton(page, 1, 'g_rename', zh).click()
        await expect(nameBox(page, zh)).toHaveValue(long)
        await endButton(page, words.keep).click()
        await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(words.not_kept)
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        await endButton(page, common(zh).cancel).click()

        // The default one, the one topics go to, and one that can go.
        await cardButton(page, 1, 'del', zh).click()
        await expect(page.locator('.wb-group-ask .wb-group-sub')).toHaveText(words.g_stuck_default)
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        await endButton(page, inbox.close).click()
        await cardButton(page, 2, 'del', zh).click()
        await expect(page.locator('.wb-group-ask .wb-group-sub')).toHaveText(
          filledIn(words.g_stuck_topics, { topics: ['y'.repeat(24), 'Bills and refunds'].join(zh ? '、' : ', ') }),
        )
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        await endButton(page, inbox.close).click()
        await cardButton(page, 3, 'del', zh).click()
        await expect(page.locator('.wb-group-ask .wb-group-sub')).toHaveText(filledIn(words.g_del_sub, { default: long }))
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        await endButton(page, common(zh).cancel).click()
        await expect(page.locator('dialog')).toHaveCount(0)

        // Gone above the list fits too.
        backend.on('DELETE', `${GROUPS}/3`, () => ({ status: 404, body: { detail: 'not_found' } }))
        await cardButton(page, 3, 'del', zh).click()
        await endButton(page, words.g_del).click()
        await expect(page.locator('.wb-settings .wb-notice-err')).toHaveText(words.gone)
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
      })

      test(`the members' dialog fits across with long names, against the bottom edge, in ${zh ? 'Chinese' : 'English'}, and no button's words wrap`, async ({
        page,
        backend,
      }) => {
        const long = 'Weekend-and-public-holiday-bookings-team-for-the-east-coast-'.padEnd(64, 'x')
        const staff = `acuven-${'z'.repeat(57)}`
        const words = zh ? SET_ZH : SET_EN
        const assign = WORKBENCH_ASSIGN_TEXT[zh ? 'zh' : 'en']
        backend.on('GET', SESSION, () => signedIn('supervisor', LONG))
        groups.now = groupsOf([
          workbenchGroup(1, long, {
            default: true,
            members: [workbenchGroupMember(7, LONG), workbenchGroupMember(20, 'y'.repeat(64), false)],
          }),
        ])
        categories.now = categoriesOf([])
        team.now = teamOf([
          workbenchTeamMember(7, LONG, { role: 'supervisor' }),
          workbenchTeamMember(8, 'x'.repeat(64)),
          workbenchTeamMember(9, staff, { platform_staff: true }),
          ...WORKBENCH_TEAM.filter((member) => member.id >= 10),
        ])
        await opened(page, backend)
        if (zh) {
          await accountButton(page, LONG).click()
          await menuOf(page).getByRole('button', { name: '中文', exact: true }).click()
          await menuOf(page, true).getByRole('button', { name: IN_ZH.close, exact: true }).click()
          await expect(page.locator('dialog')).toHaveCount(0)
        }
        await accountButton(page, LONG, zh).click()
        await menuOf(page, zh).getByRole('button', { name: words.set, exact: true }).click()
        await partOf(page, 'p_groups', zh).click()
        await expect(cards(page)).toHaveCount(1)
        await expect(cards(page).getByRole('button')).toHaveText([words.g_members, words.g_rename, words.del])
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')

        await cardButton(page, 1, 'g_members', zh).click()
        const dialog = membersAsk(page, long, zh)
        await expect(dialog).toBeVisible()
        await expect(page.locator('.wb-group-ask .wb-picks label')).toHaveCount(7)
        expect(await shownPeople(page)).toEqual([
          [staff, true, null, false],
          ['farah', false, null, false],
          ['priya', false, null, false],
          ['sam', false, null, false],
          [assign.me.replaceAll('{name}', LONG), false, null, true],
          ['x'.repeat(64), false, null, false],
          ['y'.repeat(64), false, words.g_off_acc, true],
        ])
        const sheet = (await page.locator('.wb-group-ask').boundingBox())!
        expect(Math.abs(sheet.y + sheet.height - 812)).toBeLessThan(1)
        const rowsFit = () =>
          page
            .locator('.wb-group-ask .wb-pick')
            .evaluateAll((items) =>
              items.every(
                (item) => item.getBoundingClientRect().right <= document.documentElement.clientWidth && item.scrollWidth <= item.clientWidth,
              ),
            )
        expect(await rowsFit()).toBe(true)
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        await expect(page.locator('.wb-group-ask .wb-pick-is')).toHaveCSS('white-space', 'nowrap')

        // Refused, and not read again: g_mem_gone over the list as it was.
        membering.now = () => MEMBER_GONE
        team.now = UNREACHABLE
        await tickOf(page, 8).check()
        await endButton(page, words.keep).click()
        await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(words.g_mem_gone)
        await expect(endButton(page, words.keep)).toBeEnabled()
        expect(await rowsFit()).toBe(true)
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')

        // Not read.
        await endButton(page, common(zh).cancel).click()
        await expect(page.locator('.wb-group-ask')).toHaveCount(0)
        await cardButton(page, 1, 'g_members', zh).click()
        await expect(dialog.getByRole('heading', { name: assign.team_bad, exact: true })).toBeVisible()
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
      })

      test(`the topics and their dialogs fit across with long names, against the bottom edge, in ${zh ? 'Chinese' : 'English'}, and no button's words wrap`, async ({
        page,
        backend,
      }) => {
        const long = 'Weekend-and-public-holiday-bookings-team-for-the-east-coast-'.padEnd(64, 'x')
        const two = `${long.slice(0, 60)} two`
        const words = zh ? SET_ZH : SET_EN
        backend.on('GET', SESSION, () => signedIn('supervisor', LONG))
        groups.now = groupsOf([
          workbenchGroup(1, long, { default: true, members: [workbenchGroupMember(7, LONG), workbenchGroupMember(8, 'x'.repeat(64))] }),
          workbenchGroup(2, two),
        ])
        categories.now = categoriesOf([
          workbenchCategory(11, 'y'.repeat(24), { id: 1, name: long }, 0, 'z'.repeat(255)),
          workbenchCategory(12, '😀'.repeat(24), { id: 2, name: two }, 1, 'Invoices, deposits, refunds and failed payments'),
          workbenchCategory(13, 'Airport pick-up', { id: 1, name: long }, 2),
        ])
        await opened(page, backend)
        if (zh) {
          await accountButton(page, LONG).click()
          await menuOf(page).getByRole('button', { name: '中文', exact: true }).click()
          await menuOf(page, true).getByRole('button', { name: IN_ZH.close, exact: true }).click()
          await expect(page.locator('dialog')).toHaveCount(0)
        }
        await accountButton(page, LONG, zh).click()
        await menuOf(page, zh).getByRole('button', { name: words.set, exact: true }).click()
        await partOf(page, 'p_topics', zh).click()
        await expect(topicCards(page)).toHaveCount(3)
        await expect(partOf(page, 'p_topics', zh)).toHaveAttribute('aria-pressed', 'true')
        // The part's name is the row's: no second heading for it.
        await expect(page.getByRole('heading', { level: 2, name: words.p_topics })).toHaveCount(0)
        await expect(page.getByText(words.t_sub, { exact: true })).toBeVisible()
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
        const cardsFit = () =>
          topicCards(page).evaluateAll((items) =>
            items.every((item) => item.getBoundingClientRect().right <= document.documentElement.clientWidth),
          )
        expect(await cardsFit()).toBe(true)
        // New topic the column's width; each card's buttons a row of their own.
        const pane = (await page.locator('.wb-set-intro').boundingBox())!
        expect(Math.abs((await newTopic(page, zh).boundingBox())!.width - pane.width)).toBeLessThan(1)
        const first = topicCard(page, 11)
        const about = (await first.locator('.wb-about').boundingBox())!
        const does = (await first.locator('.wb-does').boundingBox())!
        expect(does.y).toBeGreaterThanOrEqual(about.y + about.height - 0.5)

        // Edit the first, against the bottom edge; written badly; not saved.
        await topicButton(page, 11, 'edit', zh).click()
        await expect(topicGroup(page, zh)).toHaveValue('1')
        const sheet = (await page.locator('.wb-group-ask').boundingBox())!
        expect(Math.abs(sheet.y + sheet.height - 812)).toBeLessThan(1)
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        await topicName(page, zh).fill('x'.repeat(30))
        await endButton(page, words.keep).click()
        await expect(page.locator('.wb-group-ask .wb-field-error')).toHaveText(words.t_long)
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        backend.on('PATCH', topicPath(11), () => UNREACHABLE)
        await topicName(page, zh).fill('Rooms')
        await endButton(page, words.keep).click()
        await expect(page.locator('.wb-group-ask .wb-notice-err')).toHaveText(words.not_kept)
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        await endButton(page, common(zh).cancel).click()
        await expect(page.locator('dialog')).toHaveCount(0)

        // The question to delete.
        await topicButton(page, 12, 'del', zh).click()
        await expect(page.locator('.wb-group-ask .wb-group-sub')).toHaveText(words.t_del_sub)
        await dialogFits(page)
        await oneLine(page, '.wb-group-ask')
        await endButton(page, common(zh).cancel).click()
        await expect(page.locator('dialog')).toHaveCount(0)

        // The order not saved.
        backend.on('PATCH', topicPath(12), () => UNREACHABLE)
        await arrowOf(page, '😀'.repeat(24), 'up', zh).click()
        await expect(page.locator('.wb-settings .wb-notice-err')).toHaveText(words.t_not_moved)
        await expect(arrowOf(page, '😀'.repeat(24), 'up', zh)).toBeFocused()
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
        expect(await cardsFit()).toBe(true)
      })

      test(`ten topics and no group at all fit across, in ${zh ? 'Chinese' : 'English'}`, async ({ page, backend }) => {
        const words = zh ? SET_ZH : SET_EN
        categories.now = categoriesOf(
          Array.from({ length: 10 }, (_, index) => workbenchCategory(index + 1, `Topic ${index + 1}`, { id: 1, name: 'Bookings' }, index)),
        )
        await opened(page, backend)
        if (zh) {
          await accountButton(page).click()
          await menuOf(page).getByRole('button', { name: '中文', exact: true }).click()
          await menuOf(page, true).getByRole('button', { name: IN_ZH.close, exact: true }).click()
          await expect(page.locator('dialog')).toHaveCount(0)
        }
        await accountButton(page, WORKBENCH_SESSION.username, zh).click()
        await menuOf(page, zh).getByRole('button', { name: words.set, exact: true }).click()
        await partOf(page, 'p_topics', zh).click()
        await expect(page.locator('.wb-settings .wb-notice-warn')).toHaveText(words.t_full)
        await expect(newTopic(page, zh)).toHaveAttribute('aria-disabled', 'true')
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')

        await page.getByRole('button', { name: (zh ? IN_ZH : IN_EN).back, exact: true }).click()
        groups.now = groupsOf([])
        categories.now = categoriesOf([])
        await accountButton(page, WORKBENCH_SESSION.username, zh).click()
        await menuOf(page, zh).getByRole('button', { name: words.set, exact: true }).click()
        await partOf(page, 'p_topics', zh).click()
        await expect(page.locator('.wb-settings .wb-notice-warn')).toHaveText(words.t_need_group)
        await expect(page.getByRole('heading', { name: words.t_none_h, exact: true })).toBeVisible()
        await fitsAcross(page)
        await oneLine(page, '.wb-settings')
      })
    }
  })
})

/** The workbench's own words, by language. */
function common(zh: boolean) {
  return zh ? ZH : EN
}

/** The topics listed: each card's place, name, description (null without one), and the group it goes to. */
function shownTopics(page: Page): Promise<[string, string, string | null, string][]> {
  return topicCards(page).evaluateAll((items) =>
    items.map((item): [string, string, string | null, string] => [
      item.querySelector('.wb-place')?.textContent ?? '',
      item.querySelector('.wb-thing-name')?.textContent ?? '',
      item.querySelector('.wb-about > p:not(.wb-topic-to)')?.textContent ?? null,
      item.querySelector('.wb-topic-to')?.textContent ?? '',
    ]),
  )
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
