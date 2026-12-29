import { readFileSync } from 'node:fs'
import type { Locator, Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../src/i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import type {
  WorkbenchConversations,
  WorkbenchMember,
  WorkbenchNamed,
  WorkbenchNotice,
  WorkbenchSummary,
} from '../src/workbenchApi'
import {
  WORKBENCH_CHANNELS,
  WORKBENCH_LIST,
  WORKBENCH_MESSAGES,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  workbenchChanges,
  workbenchDetail,
  workbenchEvent,
  workbenchMessage,
  workbenchMoment,
  workbenchNotice,
  workbenchSummary,
  workbenchUnsent,
  type WorkbenchEventAnswer,
} from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// Online or away at the top of the list (CHAT-TASK-113), held to the boards
// assign-desktop, assign-desktop-zh, assign-phone, assign-phone-zh,
// assign-auto-away-phone and assign-status-failed-phone, to the README's
// rules for the assignment, and the words to COPY-ASSIGN.md. The page's clock
// moves only when a test moves it, by Playwright's clock. Since CHAT-TASK-114
// the queue and the time to reply by too, held to assign-queue,
// assign-queue-empty-phone, and the rows and chat headers of assign-desktop,
// assign-phone, assign-chat-phone and assign-take. Since CHAT-TASK-115 taking a
// chat, and the chat no longer one's own while writing, held to assign-take,
// assign-take-phone, assign-take-lost, assign-timed-out, assign-moved-off and
// assign-chat-phone's reply box. Since CHAT-TASK-116 transferring and assigning
// a chat to a colleague, held to transfer-desktop, transfer-desktop-zh,
// transfer-phone, transfer-loading, transfer-failed, transfer-nobody-phone,
// transfer-refused, transfer-done, assign-supervisor and assign-actions-phone.
// Since CHAT-TASK-117 sending a chat to a group, held to transfer-queue,
// transfer-done-queue, and the tabs of transfer-desktop, transfer-phone and
// transfer-nobody-phone. Since CHAT-TASK-118 the assignment records among the
// messages, held to the README's table and the small grey lines of
// assign-desktop, assign-desktop-zh, assign-take, assign-timed-out,
// transfer-done and transfer-done-queue. Since CHAT-TASK-119 the alerts in the
// header, held to alerts-desktop, alerts-phone, alerts-phone-zh, alerts-empty
// and alerts-failed.

const SESSION = '/api/workbench/session'
const CONVERSATIONS = '/api/workbench/conversations'
const CHANGES = '/api/workbench/changes'
const PRESENCE = '/api/workbench/presence'
const EN = WORKBENCH_TEXT.en
const IN_EN = WORKBENCH_INBOX_TEXT.en
const IN_ZH = WORKBENCH_INBOX_TEXT.zh
const AS_EN = WORKBENCH_ASSIGN_TEXT.en
const AS_ZH = WORKBENCH_ASSIGN_TEXT.zh

const NOW = workbenchMoment('15:00')
const ANSWER_WAIT = 15_000
const USERNAME = WORKBENCH_SESSION.username
const NEW_TOKEN = 'new-csrf-token'

const SIGNED_IN: Reply = { status: 200, body: WORKBENCH_SESSION }
const SIGNED_OUT: Reply = { status: 401, body: { detail: 'not_authenticated' } }
const TEMPORARY: Reply = { status: 200, body: { ...WORKBENCH_SESSION, must_change_password: true } }
const UNREACHABLE: Reply = { status: 503, body: { detail: 'database_unreachable' } }
const OFFLINE: Reply = { offline: true }

type Presence = 'online' | 'away'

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

/** The table in COPY-ASSIGN.md, by language. */
function copyTable(): { en: Record<string, string>; zh: Record<string, string> } {
  const en: Record<string, string> = {}
  const zh: Record<string, string> = {}
  for (const line of repo('docs/design/workbench/COPY-ASSIGN.md').split(/\r?\n/)) {
    const key = /^\|\s*`(\w+)`\s*\|/.exec(line)?.[1]
    if (key === undefined) continue
    const cells = line.split('|').map((cell) => cell.trim())
    en[key] = cells[3]
    zh[key] = cells[4]
  }
  return { en, zh }
}

/** The list over the two numbers, the first assigning chats by itself. */
const ASSIGNED: WorkbenchConversations = {
  ...WORKBENCH_LIST,
  channels: [{ ...WORKBENCH_CHANNELS[0], assignment_enabled: true }, WORKBENCH_CHANNELS[1]],
}

function list(changed: Partial<WorkbenchConversations> = {}): Reply {
  return { status: 200, body: { ...ASSIGNED, ...changed } }
}

/** The changes, nothing changed, the one signed in `presence` (absent when null) beside a colleague online. */
function team(presence: Presence | null): Reply {
  const alex = { id: 8, username: 'alex', presence: 'online', in_hand: 2 }
  const me = { id: 7, username: USERNAME, presence: presence ?? 'online', in_hand: 1 }
  return { status: 200, body: workbenchChanges({ colleagues: presence === null ? [alex] : [me, alex] }) }
}

/** A 200 to going online or away, as workbench_desk.py answers it. */
function set(presence: Presence): Reply {
  const was = presence === 'online' ? 'away' : 'online'
  return { status: 200, body: { account_id: 7, refused: null, was, presence, openings: null } }
}

function sessionWith(fields: Partial<typeof WORKBENCH_SESSION>): Reply {
  return { status: 200, body: { ...WORKBENCH_SESSION, ...fields } }
}

function signedInAs(role: 'agent' | 'supervisor'): Reply {
  return sessionWith({ role })
}

/** A reply the test lets go of when it is ready. */
function held() {
  let release!: (reply: Reply) => void
  const reply = new Promise<Reply>((resolve) => {
    release = resolve
  })
  return { reply, release: (answer: Reply) => release(answer) }
}

/** The changes answered with what `now` is when each is asked. */
function answering(backend: FakeBackend, first: Reply | Promise<Reply>) {
  const answer = { now: first }
  backend.on('GET', CHANGES, () => answer.now)
  return answer
}

function asks(backend: FakeBackend): number {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === CHANGES).length
}

function puts(backend: FakeBackend) {
  return backend.calls.filter((call) => call.method === 'PUT' && call.path === PRESENCE)
}

/** The requests made, in order, the list's reads and the changes not counted. */
function paths(backend: FakeBackend): string[] {
  return backend.calls
    .filter((call) => !(call.method === 'GET' && [CONVERSATIONS, CHANGES].includes(call.path)))
    .map((call) => `${call.method} ${call.path}`)
}

function chatPath(id: number): string {
  return `${CONVERSATIONS}/${id}`
}

function chatReads(backend: FakeBackend, id: number): Record<string, string>[] {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === chatPath(id)).map((call) => call.query)
}

/** Real time enough for a request the page might have made to reach the test, and its answer the page. */
function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 300))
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

function row(page: Page) {
  return page.locator('.wb-status')
}

function rowButton(page: Page) {
  return row(page).getByRole('button')
}

function notSet(page: Page) {
  return page.locator('.wb-list').getByRole('alert')
}

/** The list is up, in the language given. */
async function listed(page: Page, zh = false) {
  await expect(page.getByRole('group', { name: zh ? WORKBENCH_TEXT.zh.inbox : EN.inbox, exact: true })).toBeVisible()
  await expect(page.getByText('+60100000103', { exact: true })).toBeVisible()
}

/** The row says `presence`, set by someone else when `auto`, in the language given. */
async function isRow(page: Page, presence: Presence, { auto = false, zh = false } = {}) {
  const words = zh ? AS_ZH : AS_EN
  const online = presence === 'online'
  await expect(row(page)).toHaveCount(1)
  await expect(row(page).locator('b')).toHaveText(online ? words.on : words.off)
  await expect(row(page).locator('p')).toHaveText(online ? words.on_sub : auto ? words.auto_off : words.off_sub)
  await expect(rowButton(page)).toHaveText(online ? words.go_off : words.go_on)
  await expect(row(page)).toHaveCSS('background-color', auto ? rgb(LIGHT['--wb-warn-bg']) : 'rgba(0, 0, 0, 0)')
}

/** Opened, the list read and the first round answered. */
async function opened(page: Page, backend: FakeBackend) {
  await page.goto('/workbench')
  await listed(page)
  await nextAsk(page, backend)
}

/** How many lines the words of an element take. */
function lines(page: Page, selector: string): Promise<number> {
  return page.locator(selector).evaluate((element) => {
    const range = document.createRange()
    range.selectNodeContents(element)
    return new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size
  })
}

/** Neither the document nor the page's own box scrolls sideways, nor the list. */
async function fitsAcross(page: Page) {
  const widths = await page.evaluate(() =>
    [document.documentElement, document.querySelector('.wb-page'), document.querySelector('.wb-list')].map((each) =>
      each ? each.scrollWidth - each.clientWidth : null,
    ),
  )
  expect(widths).toEqual([0, 0, 0])
}

// -- the words ----------------------------------------------------------------

test('the assignment words are COPY-ASSIGN.md, key for key and letter for letter', () => {
  const table = copyTable()
  expect(Object.keys(table.en).length).toBeGreaterThan(70)
  expect(WORKBENCH_ASSIGN_TEXT.en).toEqual(table.en)
  expect(WORKBENCH_ASSIGN_TEXT.zh).toEqual(table.zh)
})

test.describe('online or away', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  let answer: { now: Reply | Promise<Reply> }

  // The clock stands at 3 pm; the list has a number that assigns chats, and the changes say the one signed in is online.
  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', CONVERSATIONS, () => list())
    answer = answering(backend, team('online'))
  })

  // -- when it shows ----------------------------------------------------------

  test('with no number that assigns chats there is no row, whatever the changes say', async ({ page, backend }) => {
    backend.on('GET', CONVERSATIONS, () => ({ status: 200, body: WORKBENCH_LIST }))
    await opened(page, backend)
    answer.now = team('away')
    await nextAsk(page, backend)
    await expect(row(page)).toHaveCount(0)
    for (const words of [AS_EN.go_on, AS_EN.go_off, AS_EN.on, AS_EN.off]) {
      await expect(page.getByText(words, { exact: true })).toHaveCount(0)
    }
    // The list is the first thing under the header, as before.
    await expect(page.locator('.wb-list > :first-child')).toHaveClass('wb-filters')
    expect(puts(backend)).toEqual([])
  })

  test('the row waits for the changes to name the one signed in, and goes when they do not', async ({ page, backend }) => {
    answer.now = team(null)
    await page.goto('/workbench')
    await listed(page)
    await expect(row(page)).toHaveCount(0)
    await nextAsk(page, backend)
    await expect(row(page)).toHaveCount(0)

    answer.now = team('online')
    await nextAsk(page, backend)
    await isRow(page, 'online')
    await expect(page.locator('.wb-list > :first-child')).toHaveClass('wb-status')

    answer.now = team(null)
    await nextAsk(page, backend)
    await expect(row(page)).toHaveCount(0)
  })

  test('the row follows the last answer of the list that worked: one being read, or failed, leaves it', async ({
    page,
    backend,
  }) => {
    const unassigned = { channels: WORKBENCH_CHANNELS }
    const reading = held()
    backend.on('GET', CONVERSATIONS, (request) => {
      const view = new URL(request.url()).searchParams.get('view')
      if (view === 'requested') return list(unassigned)
      if (view === 'human') return UNREACHABLE
      if (view === 'mine') return reading.reply
      return list()
    })
    await opened(page, backend)
    await isRow(page, 'online')

    // Being read, and failed: still there.
    await page.getByRole('button', { name: IN_EN.mine, exact: true }).click()
    await settle()
    await isRow(page, 'online')
    await page.getByRole('button', { name: IN_EN.team, exact: true }).click()
    await expect(page.getByText(IN_EN.list_bad, { exact: true })).toBeVisible()
    await isRow(page, 'online')

    // An answer with no number assigning: gone, and the failure after it leaves it gone.
    await page.getByRole('button', { name: IN_EN.waiting, exact: true }).click()
    await expect(row(page)).toHaveCount(0)
    await page.getByRole('button', { name: IN_EN.team, exact: true }).click()
    await expect(page.getByText(IN_EN.list_bad, { exact: true })).toBeVisible()
    await expect(row(page)).toHaveCount(0)

    await page.getByRole('button', { name: IN_EN.all, exact: true }).click()
    await isRow(page, 'online')
  })

  for (const role of ['agent', 'supervisor'] as const) {
    test(`away and online, each with its words and button, in either language, for ${
      role === 'agent' ? 'an agent' : 'a supervisor'
    }`, async ({ page, backend }) => {
      backend.on('GET', SESSION, () => signedInAs(role))
      answer.now = team('away')
      await opened(page, backend)
      await isRow(page, 'away')
      await expect(rowButton(page)).toHaveCSS('background-color', rgb(LIGHT['--wb-accent']))
      await expect(row(page).locator('.wb-presence-dot')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
      await expect(row(page)).toHaveAttribute('role', 'status')

      answer.now = team('online')
      await nextAsk(page, backend)
      await isRow(page, 'online')
      await expect(rowButton(page)).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
      await expect(row(page).locator('.wb-presence-dot')).toHaveCSS('background-color', rgb(LIGHT['--wb-passed']))

      await page.getByRole('button', { name: '中文', exact: true }).click()
      await listed(page, true)
      await isRow(page, 'online', { zh: true })
      await expect(page.getByRole('button', { name: IN_ZH.all, exact: true })).toBeVisible()
      expect(puts(backend)).toEqual([])
    })
  }

  // -- pressing ---------------------------------------------------------------

  test('Set as away: the presence alone, as JSON with the token; disabled on its way, sent once, and the 200 at once', async ({
    page,
    backend,
  }) => {
    const put = held()
    backend.on('PUT', PRESENCE, () => put.reply)
    await opened(page, backend)
    await isRow(page, 'online')

    await rowButton(page).dblclick()
    await expect(rowButton(page)).toBeDisabled()
    await rowButton(page).click({ force: true })
    await settle()
    expect(puts(backend)).toHaveLength(1)
    const [call] = puts(backend)
    expect(call.body).toEqual({ presence: 'away' })
    expect(call.headers['content-type']).toBe('application/json')
    expect(call.headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)

    const before = asks(backend)
    put.release(set('away'))
    await isRow(page, 'away')
    await expect(rowButton(page)).toBeEnabled()
    expect(asks(backend)).toBe(before)

    // Go online, the same way.
    backend.on('PUT', PRESENCE, () => set('online'))
    await rowButton(page).click()
    await isRow(page, 'online')
    expect(puts(backend).map((each) => each.body)).toEqual([{ presence: 'away' }, { presence: 'online' }])
    await expect(notSet(page)).toHaveCount(0)
  })

  test('the changes asked before the answer, before the press or on its way, neither undo it nor count as someone else', async ({
    page,
    backend,
  }) => {
    let put = held()
    backend.on('PUT', PRESENCE, () => put.reply)
    await opened(page, backend)

    // Asked before the press, answered after the 200: online, a moment old.
    const early = held()
    answer.now = early.reply
    await nextAsk(page, backend)
    await rowButton(page).click()
    put.release(set('away'))
    await isRow(page, 'away')
    answer.now = team('away')
    early.release(team('online'))
    await settle()
    await isRow(page, 'away')

    // Asked after: away, and this page's.
    await nextAsk(page, backend)
    await isRow(page, 'away')

    // On the way online: one asked and answered meanwhile, one asked meanwhile and answered after, both away.
    put = held()
    await rowButton(page).click()
    await nextAsk(page, backend)
    await expect(rowButton(page)).toBeDisabled()
    const late = held()
    answer.now = late.reply
    await nextAsk(page, backend)
    put.release(set('online'))
    await isRow(page, 'online')
    late.release(team('away'))
    await settle()
    await isRow(page, 'online')

    answer.now = team('online')
    await nextAsk(page, backend)
    await isRow(page, 'online')
    expect(puts(backend)).toHaveLength(2)
  })

  // -- not set ----------------------------------------------------------------

  for (const { name, reply } of [
    { name: 'a 503', reply: UNREACHABLE },
    { name: 'no network', reply: OFFLINE },
    { name: 'no answer in 15 seconds', reply: null },
  ]) {
    test(`${name}: not_set in red under the row, the button ready again, and gone when pressed again`, async ({
      page,
      backend,
    }) => {
      backend.on('PUT', PRESENCE, () => reply ?? held().reply)
      await opened(page, backend)
      await rowButton(page).click()
      if (reply === null) {
        await page.clock.runFor(ANSWER_WAIT - 100)
        await settle()
        await expect(rowButton(page)).toBeDisabled()
        await expect(notSet(page)).toHaveCount(0)
        await page.clock.runFor(100)
      }
      await expect(notSet(page)).toHaveText(AS_EN.not_set)
      await expect(notSet(page)).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
      const status = (await row(page).boundingBox())!
      const alert = (await notSet(page).boundingBox())!
      expect(alert.y).toBeGreaterThanOrEqual(status.y + status.height)
      await isRow(page, 'online')
      await expect(rowButton(page)).toBeEnabled()

      const put = held()
      backend.on('PUT', PRESENCE, () => put.reply)
      await rowButton(page).click()
      await expect(notSet(page)).toHaveCount(0)
      put.release(set('away'))
      await isRow(page, 'away')
      expect(puts(backend)).toHaveLength(2)
    })
  }

  // Away pressed and no answer had may have landed: the away the changes give then is this page's. Not after a refusal.
  for (const { name, reply, landed } of [
    { name: 'a 502', reply: { status: 502, text: 'Bad Gateway' } as Reply, landed: true },
    { name: 'a 504', reply: { status: 504, text: 'Gateway Timeout' } as Reply, landed: true },
    { name: 'a 200 that is not JSON', reply: { status: 200, text: '<!doctype html>' } as Reply, landed: true },
    { name: 'a 200 with no presence', reply: { status: 200, body: { presence: 'busy' } } as Reply, landed: true },
    { name: 'no network', reply: OFFLINE, landed: true },
    { name: 'no answer in 15 seconds', reply: null, landed: true },
    { name: 'a 503', reply: UNREACHABLE, landed: false },
    { name: 'a 422', reply: { status: 422, body: { detail: 'invalid_request' } } as Reply, landed: false },
  ]) {
    test(`Set as away and ${name}: not_set, and the away the changes give then is ${
      landed ? 'this page’s' : 'someone else’s'
    }`, async ({ page, backend }) => {
      backend.on('PUT', PRESENCE, () => reply ?? held().reply)
      await opened(page, backend)
      await rowButton(page).click()
      if (reply === null) await page.clock.runFor(ANSWER_WAIT)
      await expect(notSet(page)).toHaveText(AS_EN.not_set)
      await isRow(page, 'online')

      // The status now the one asked for: not_set goes.
      answer.now = team('away')
      await nextAsk(page, backend)
      await isRow(page, 'away', { auto: !landed })
      await expect(notSet(page)).toHaveCount(0)
      await nextAsk(page, backend)
      await isRow(page, 'away', { auto: !landed })

      // Seen online again, this page no longer has pressed anything.
      answer.now = team('online')
      await nextAsk(page, backend)
      answer.now = team('away')
      await nextAsk(page, backend)
      await isRow(page, 'away', { auto: true })
      expect(puts(backend)).toHaveLength(1)
    })
  }

  // -- the session ------------------------------------------------------------

  test('a 401 goes to the sign-in, told the session has ended', async ({ page, backend }) => {
    backend.on('PUT', PRESENCE, () => SIGNED_OUT)
    await opened(page, backend)
    await rowButton(page).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(EN.expired)
    await expect(row(page)).toHaveCount(0)
  })

  test('a 403 password_change_required reads the session again and goes where it says', async ({ page, backend }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => reading)
    backend.on('PUT', PRESENCE, () => ({ status: 403, body: { detail: 'password_change_required' } }))
    await opened(page, backend)
    reading = TEMPORARY
    await rowButton(page).click()
    await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `PUT ${PRESENCE}`, `GET ${SESSION}`])
  })

  for (const open of [false, true]) {
    test(`403 csrf_failed, the same person, checked by ${
      open ? 'the chat open' : 'the list’s first chat'
    }: not_set, the new token taken, and nothing pressed again for them`, async ({ page, backend }) => {
      let reading: Reply = SIGNED_IN
      backend.on('GET', SESSION, () => reading)
      backend.on('GET', chatPath(101), () => ({ status: 200, body: workbenchDetail(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES) }))
      backend.on('GET', chatPath(103), () => ({ status: 200, body: workbenchDetail(WORKBENCH_ROWS[2], WORKBENCH_MESSAGES) }))
      backend.on('PUT', PRESENCE, () => set('away'))
      await opened(page, backend)
      if (open) {
        await page.locator('[data-conversation="103"]').click()
        await expect(page.locator('.wb-conversation')).toBeVisible()
      }
      const id = open ? 103 : 101

      reading = sessionWith({ csrf_token: NEW_TOKEN })
      backend.csrfToken = NEW_TOKEN
      await rowButton(page).click()
      await expect(notSet(page)).toHaveText(AS_EN.not_set)
      const opening = open ? [`GET ${chatPath(103)}`] : []
      expect(paths(backend)).toEqual([`GET ${SESSION}`, ...opening, `PUT ${PRESENCE}`, `GET ${SESSION}`, `GET ${chatPath(id)}`])
      expect(chatReads(backend, id).at(-1)).toEqual({ background: '1' })
      await isRow(page, 'online')
      await expect(rowButton(page)).toBeEnabled()
      await settle()
      expect(puts(backend)).toHaveLength(1)

      await rowButton(page).click()
      await isRow(page, 'away')
      await expect(notSet(page)).toHaveCount(0)
      expect(puts(backend).map((call) => call.headers['x-csrf-token'])).toEqual([WORKBENCH_SESSION.csrf_token, NEW_TOKEN])
    })
  }

  for (const { name, session, empty } of [
    { name: 'another username', session: sessionWith({ username: 'alex', csrf_token: NEW_TOKEN }), empty: false },
    { name: 'no chat to check by', session: sessionWith({ csrf_token: NEW_TOKEN }), empty: true },
  ]) {
    test(`403 csrf_failed, ${name}: the page starts over`, async ({ page, backend }) => {
      let reading: Reply = SIGNED_IN
      backend.on('GET', SESSION, () => reading)
      if (empty) backend.on('GET', CONVERSATIONS, () => list({ conversations: [] }))
      backend.on('PUT', PRESENCE, () => set('away'))
      await page.goto('/workbench')
      await expect(page.getByRole('heading', { name: IN_EN.empty_h, exact: true }).or(page.getByText('+60100000103'))).toBeVisible()
      await nextAsk(page, backend)
      await isRow(page, 'online')

      reading = session
      backend.csrfToken = NEW_TOKEN
      await rowButton(page).click()
      await expect
        .poll(() => paths(backend))
        .toEqual([`GET ${SESSION}`, `PUT ${PRESENCE}`, `GET ${SESSION}`, `GET ${SESSION}`])
      if (!empty) await expect(page.locator('.wb-home-bar .wb-user')).toHaveText('alex')
      await expect(notSet(page)).toHaveCount(0)
      await settle()
      expect(puts(backend)).toHaveLength(1)
    })
  }

  test('403 csrf_failed and the person not checked: not_set, and the next press checks first, the token not sent until then', async ({
    page,
    backend,
  }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => reading)
    backend.on('GET', chatPath(101), () => ({ status: 200, body: workbenchDetail(WORKBENCH_ROWS[0], WORKBENCH_MESSAGES) }))
    backend.on('PUT', PRESENCE, () => set('away'))
    await opened(page, backend)

    reading = UNREACHABLE
    backend.csrfToken = NEW_TOKEN
    await rowButton(page).click()
    await expect(notSet(page)).toHaveText(AS_EN.not_set)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `PUT ${PRESENCE}`, `GET ${SESSION}`])

    // Still not checked: nothing sent.
    await rowButton(page).click()
    await expect.poll(() => paths(backend)).toHaveLength(4)
    await expect(notSet(page)).toHaveText(AS_EN.not_set)
    await expect(rowButton(page)).toBeEnabled()
    expect(puts(backend)).toHaveLength(1)

    // Checked: sent, with the new token.
    reading = sessionWith({ csrf_token: NEW_TOKEN })
    await rowButton(page).click()
    await isRow(page, 'away')
    await expect(notSet(page)).toHaveCount(0)
    expect(paths(backend).slice(4)).toEqual([`GET ${SESSION}`, `GET ${chatPath(101)}`, `PUT ${PRESENCE}`])
    expect(puts(backend)[1].headers['x-csrf-token']).toBe(NEW_TOKEN)
  })

  // -- set to away by someone else ----------------------------------------------

  test('seen online, then away not by this page: auto_off and yellow, until online again; forgotten with the page', async ({
    page,
    backend,
  }) => {
    backend.on('PUT', PRESENCE, () => set('online'))
    await opened(page, backend)
    await isRow(page, 'online')

    answer.now = team('away')
    await nextAsk(page, backend)
    await isRow(page, 'away', { auto: true })
    await expect(row(page).locator('b')).toHaveCSS('color', rgb(LIGHT['--wb-warn-text']))
    await expect(row(page).locator('p')).toHaveCSS('color', rgb(LIGHT['--wb-warn-text']))
    await nextAsk(page, backend)
    await isRow(page, 'away', { auto: true })

    // Online again from this page: as it was; the changes then say online too.
    answer.now = team('online')
    await rowButton(page).click()
    await isRow(page, 'online')
    await nextAsk(page, backend)
    await isRow(page, 'online')

    // Opened again, the page has not seen them online: away is only away.
    answer.now = team('away')
    await page.reload()
    await listed(page)
    await nextAsk(page, backend)
    await isRow(page, 'away')
  })

  test('online by this page, then away not by it, is auto_off too; away by it is not', async ({ page, backend }) => {
    answer.now = team('away')
    backend.on('PUT', PRESENCE, () => set('online'))
    await opened(page, backend)
    await isRow(page, 'away')
    await nextAsk(page, backend)
    await isRow(page, 'away')

    await rowButton(page).click()
    await isRow(page, 'online')
    await nextAsk(page, backend)
    await isRow(page, 'away', { auto: true })

    backend.on('PUT', PRESENCE, () => set('away'))
    answer.now = team('online')
    await nextAsk(page, backend)
    await isRow(page, 'online')
    answer.now = team('away')
    await rowButton(page).click()
    await isRow(page, 'away')
    await nextAsk(page, backend)
    await isRow(page, 'away')
  })

  // -- on a phone ---------------------------------------------------------------

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    test('the row fits across in either language, its button on one line, with auto_off and not_set too', async ({
      page,
      backend,
    }) => {
      backend.on('PUT', PRESENCE, () => UNREACHABLE)
      await opened(page, backend)
      await isRow(page, 'online')
      await fitsAcross(page)
      expect(await lines(page, '.wb-status button')).toBe(1)

      answer.now = team('away')
      await nextAsk(page, backend)
      await isRow(page, 'away', { auto: true })
      await rowButton(page).click()
      await expect(notSet(page)).toHaveText(AS_EN.not_set)
      await fitsAcross(page)
      expect(await lines(page, '.wb-status button')).toBe(1)

      await page.getByRole('button', { name: `${IN_EN.account}: ${USERNAME}`, exact: true }).click()
      const menu = page.getByRole('dialog', { name: IN_EN.account })
      await menu.getByRole('button', { name: '中文', exact: true }).click()
      await page.getByRole('dialog', { name: IN_ZH.account }).getByRole('button', { name: IN_ZH.close, exact: true }).click()
      await listed(page, true)
      await isRow(page, 'away', { auto: true, zh: true })
      await expect(notSet(page)).toHaveText(AS_ZH.not_set)
      await fitsAcross(page)
      expect(await lines(page, '.wb-status button')).toBe(1)

      answer.now = team('online')
      await nextAsk(page, backend)
      await isRow(page, 'online', { zh: true })
      await fitsAcross(page)
      expect(await lines(page, '.wb-status button')).toBe(1)
    })
  })
})

// -- the queue and the time to reply by (CHAT-TASK-114) --------------------------

const ME = { id: 7, name: USERNAME }
const ALEX = { id: 8, name: 'alex' }
const BOOKINGS = { id: 1, name: 'Bookings' }
const BILLING = { id: 2, name: 'Billing' }
const EVENTS = { id: 3, name: 'Events' }

/** One nobody has, in the Bookings queue since `time` today, its round begun then too. */
function queued(id: number, time: string, fields: Partial<WorkbenchSummary> = {}): WorkbenchSummary {
  const at = workbenchMoment(time)
  return workbenchSummary(id, { state: 'requested', since: at, queued_at: at, group: BOOKINGS, assigning: true, ...fields })
}

/** The queries of the list's reads, oldest first. */
function listReads(backend: FakeBackend): Record<string, string>[] {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === CONVERSATIONS).map((call) => call.query)
}

function rowOf(page: Page, id: number) {
  return page.locator(`.wb-rows [data-conversation="${id}"]`)
}

function rowIds(page: Page): Promise<number[]> {
  return page
    .locator('.wb-rows [data-conversation]')
    .evaluateAll((rows) => rows.map((each) => Number(each.getAttribute('data-conversation'))))
}

function tabs(page: Page) {
  return page.locator('.wb-tabs > button')
}

function numbersPick(page: Page, zh = false) {
  return page.getByRole('combobox', { name: (zh ? IN_ZH : IN_EN).numbers, exact: true })
}

function groupsPick(page: Page, zh = false) {
  return page.getByRole('combobox', { name: (zh ? AS_ZH : AS_EN).queues, exact: true })
}

function queueTab(page: Page, zh = false) {
  return page.getByRole('button', { name: (zh ? AS_ZH : AS_EN).queue, exact: true })
}

/** The list showing `rows` only, each opening as itself. */
async function shownWith(page: Page, backend: FakeBackend, rows: WorkbenchSummary[]) {
  backend.on('GET', CONVERSATIONS, () => list({ conversations: rows }))
  for (const each of rows) {
    backend.on('GET', chatPath(each.id), () => ({ status: 200, body: workbenchDetail(each, WORKBENCH_MESSAGES) }))
  }
  await page.goto('/workbench')
  await expect(rowOf(page, rows[0].id)).toBeVisible()
}

const TONES = { you: '--wb-chip-text', waiting: '--wb-warn-text', other: '--wb-dim' }

/** The row's tag, in its tone, and what is where the group's name goes, in the warning's colour when `due`. */
async function rowSays(page: Page, id: number, tone: keyof typeof TONES, tag: string, meta: string, due = false) {
  const badge = rowOf(page, id).locator('.wb-badge')
  await expect(badge).toHaveClass(`wb-badge wb-badge-${tone}`)
  await expect(badge).toHaveText(tag)
  await expect(badge).toHaveCSS('color', rgb(LIGHT[TONES[tone]]))
  const said = rowOf(page, id).locator('.wb-meta')
  await expect(said).toHaveText(meta)
  await expect(said).toHaveCSS('color', rgb(LIGHT[due ? '--wb-warn-text' : '--wb-dim']))
}

/** The chat opened from its row, its header saying `text`, in the warning's colour when `due`. */
async function headSays(page: Page, id: number, text: string, due = false) {
  await rowOf(page, id).click()
  await expect(page.locator('.wb-chat-heads h1')).toHaveText(`+60100000${id}`)
  const said = page.locator('.wb-chat-heads p')
  await expect(said).toHaveText(text)
  await expect(said).toHaveCSS('color', rgb(LIGHT[due ? '--wb-warn-text' : '--wb-dim']))
}

test.describe('the queue and the time to reply by', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  let answer: { now: Reply | Promise<Reply> }

  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', CONVERSATIONS, () => list())
    answer = answering(backend, team('online'))
  })

  // -- tags and headers ---------------------------------------------------------

  test('mine to reply to, mine replied to, queued, and another’s with a time: each its words and colours, in either language', async ({
    page,
    backend,
  }) => {
    const due = workbenchMoment('14:24')
    const rows = [
      workbenchSummary(201, { state: 'requested', assignee: ME, group: BOOKINGS, reply_due_at: due, assigning: true }),
      workbenchSummary(202, { state: 'human', assignee: ME, group: BOOKINGS, assigning: true }),
      queued(203, '14:16', { group: EVENTS }),
      workbenchSummary(204, { state: 'requested', assignee: ALEX, group: BILLING, reply_due_at: due, assigning: true }),
    ]
    await shownWith(page, backend, rows)

    // As the boards write them.
    await rowSays(page, 201, 'you', IN_EN.t_you, 'Reply by 2:24 pm', true)
    await rowSays(page, 202, 'you', IN_EN.t_you, 'Bookings')
    await rowSays(page, 203, 'waiting', AS_EN.t_queue, 'Events · since 2:16 pm')
    await rowSays(page, 204, 'other', 'With alex', 'Billing')
    await headSays(page, 201, 'Reply by 2:24 pm to keep this chat', true)
    await headSays(page, 202, IN_EN.s_you)
    await headSays(page, 203, 'In the Events queue since 2:16 pm')
    await headSays(page, 204, 'alex is handling this')

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await rowSays(page, 201, 'you', IN_ZH.t_you, AS_ZH.due.replace('{time}', '下午 2:24'), true)
    await rowSays(page, 202, 'you', IN_ZH.t_you, 'Bookings')
    await rowSays(page, 203, 'waiting', AS_ZH.t_queue, 'Events · 下午 2:16 起')
    await rowSays(page, 204, 'other', IN_ZH.t_who.replace('{name}', 'alex'), 'Billing')
    await expect(page.locator('.wb-chat-heads p')).toHaveText(IN_ZH.s_who.replace('{name}', 'alex'))
    await headSays(page, 201, '下午 2:24 前没回复，对话会被收回', true)
    await headSays(page, 202, IN_ZH.s_you)
    await headSays(page, 203, '下午 2:16 起在「Events」排队')
  })

  test('a moment not today has its day before it; a queue with no name writes the time alone, and the header falls back to s_wait', async ({
    page,
    backend,
  }) => {
    const rows = [
      workbenchSummary(211, {
        state: 'requested',
        assignee: ME,
        group: BOOKINGS,
        reply_due_at: workbenchMoment('09:05', '2026-12-21'),
        assigning: true,
      }),
      queued(212, '16:40', {
        since: workbenchMoment('16:40', '2026-12-19'),
        queued_at: workbenchMoment('16:40', '2026-12-19'),
        group: EVENTS,
      }),
      queued(213, '14:16', { group: { id: 4, name: null } }),
      queued(214, '14:16', { since: workbenchMoment('14:10'), group: null }),
    ]
    await shownWith(page, backend, rows)

    await rowSays(page, 211, 'you', IN_EN.t_you, 'Reply by Dec 21, 9:05 am', true)
    await rowSays(page, 212, 'waiting', AS_EN.t_queue, 'Events · since Dec 19, 4:40 pm')
    await rowSays(page, 213, 'waiting', AS_EN.t_queue, 'since 2:16 pm')
    await rowSays(page, 214, 'waiting', AS_EN.t_queue, 'since 2:16 pm')
    await headSays(page, 211, 'Reply by Dec 21, 9:05 am to keep this chat', true)
    await headSays(page, 212, 'In the Events queue since Dec 19, 4:40 pm')
    await headSays(page, 213, 'Asked for a person at 2:16 pm')
    await headSays(page, 214, 'Asked for a person at 2:10 pm')

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await rowSays(page, 211, 'you', IN_ZH.t_you, '12月21日 上午 9:05 前回复', true)
    await rowSays(page, 212, 'waiting', AS_ZH.t_queue, 'Events · 12月19日 下午 4:40 起')
    await rowSays(page, 213, 'waiting', AS_ZH.t_queue, '下午 2:16 起')
    await rowSays(page, 214, 'waiting', AS_ZH.t_queue, '下午 2:16 起')
    await expect(page.locator('.wb-chat-heads p')).toHaveText(IN_ZH.s_wait.replace('{time}', '下午 2:10'))
    await headSays(page, 211, '12月21日 上午 9:05 前没回复，对话会被收回', true)
    await headSays(page, 212, '12月19日 下午 4:40 起在「Events」排队')
    await headSays(page, 213, IN_ZH.s_wait.replace('{time}', '下午 2:16'))
  })

  // -- the filter -----------------------------------------------------------------

  test('Queue is the last filter, a button, only while a number assigns chats', async ({ page, backend }) => {
    backend.on('GET', CONVERSATIONS, () => ({ status: 200, body: WORKBENCH_LIST }))
    await page.goto('/workbench')
    await listed(page)
    await expect(tabs(page)).toHaveText([IN_EN.all, IN_EN.waiting, IN_EN.team, IN_EN.mine])
    await expect(queueTab(page)).toHaveCount(0)

    backend.on('GET', CONVERSATIONS, () => list())
    await page.reload()
    await listed(page)
    await expect(tabs(page)).toHaveText([IN_EN.all, IN_EN.waiting, IN_EN.team, IN_EN.mine, AS_EN.queue])
    expect(await tabs(page).last().evaluate((each) => each.tagName)).toBe('BUTTON')
    await expect(queueTab(page)).toHaveAttribute('aria-pressed', 'false')
  })

  test('the queue asks for view=queue and the group picked, never the number, and the number comes back after it', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await numbersPick(page).selectOption('2')
    await expect.poll(() => listReads(backend).at(-1)).toEqual({ view: 'all', channel: '2' })

    await queueTab(page).click()
    await expect.poll(() => listReads(backend).at(-1)).toEqual({ view: 'queue' })
    await expect(queueTab(page)).toHaveAttribute('aria-pressed', 'true')
    await expect(numbersPick(page)).toHaveCount(0)
    await expect(groupsPick(page)).toHaveValue('')
    await expect(groupsPick(page).locator('option')).toHaveText([AS_EN.queues, 'Bookings', 'Billing'])

    await groupsPick(page).selectOption('2')
    await expect.poll(() => listReads(backend).at(-1)).toEqual({ view: 'queue', group: '2' })

    await page.getByRole('button', { name: IN_EN.mine, exact: true }).click()
    await expect.poll(() => listReads(backend).at(-1)).toEqual({ view: 'mine', channel: '2' })
    await expect(groupsPick(page)).toHaveCount(0)
    await expect(numbersPick(page)).toHaveValue('2')
    expect(listReads(backend).filter((query) => query.view === 'queue' && 'channel' in query)).toEqual([])
  })

  test('a group picked that the answer no longer gives goes back to all of them', async ({ page, backend }) => {
    backend.on('GET', CONVERSATIONS, (request) => {
      const query = new URL(request.url()).searchParams
      return query.get('group') === '2' ? list({ groups: [BOOKINGS] }) : list()
    })
    await opened(page, backend)
    await queueTab(page).click()
    await expect(groupsPick(page)).toBeVisible()
    await groupsPick(page).selectOption('2')
    await expect.poll(() => listReads(backend).slice(-2)).toEqual([{ view: 'queue', group: '2' }, { view: 'queue' }])
    await expect(groupsPick(page)).toHaveValue('')
    await settle()
    expect(listReads(backend).at(-1)).toEqual({ view: 'queue' })
  })

  test('read again with no number assigning, the queue goes back to All', async ({ page, backend }) => {
    let channels = ASSIGNED.channels
    backend.on('GET', CONVERSATIONS, () => list({ channels }))
    await opened(page, backend)
    await queueTab(page).click()
    await expect(groupsPick(page)).toBeVisible()

    channels = WORKBENCH_CHANNELS
    await groupsPick(page).selectOption('1')
    await expect.poll(() => listReads(backend).slice(-2)).toEqual([{ view: 'queue', group: '1' }, { view: 'all' }])
    await expect(page.getByRole('button', { name: IN_EN.all, exact: true })).toHaveAttribute('aria-pressed', 'true')
    await expect(queueTab(page)).toHaveCount(0)
    await expect(groupsPick(page)).toHaveCount(0)
    await expect(row(page)).toHaveCount(0)
  })

  // -- the order and the changes ----------------------------------------------------

  test('earliest round first, then the smaller id; the changes put a new one in place, take out one taken, and leave out another group’s and one past the page', async ({
    page,
    backend,
  }) => {
    const first = [queued(301, '14:02'), queued(302, '14:05'), queued(305, '14:05')]
    const second = [queued(306, '14:05'), queued(304, '14:20')]
    backend.on('GET', CONVERSATIONS, (request) => {
      const query = new URL(request.url()).searchParams
      if (query.get('view') !== 'queue') return list()
      if (query.get('cursor') === 'second') return list({ conversations: second, next_page: null })
      return list({ conversations: first, next_page: 'second' })
    })
    await opened(page, backend)
    await queueTab(page).click()
    await groupsPick(page).selectOption('1')
    await expect.poll(() => rowIds(page)).toEqual([301, 302, 305])
    await rowSays(page, 301, 'waiting', AS_EN.t_queue, 'Bookings · since 2:02 pm')

    const taken = { ...first[1], assignee: ALEX, queued_at: null, updated_at: workbenchMoment('15:00') }
    answer.now = {
      status: 200,
      body: workbenchChanges({
        colleagues: [{ id: 7, username: USERNAME, presence: 'online', in_hand: 1 }],
        conversations: [queued(303, '14:03'), taken, queued(306, '14:05'), queued(308, '14:04', { group: BILLING })],
      }),
    }
    await nextAsk(page, backend)
    await expect.poll(() => rowIds(page)).toEqual([301, 303, 305])

    // Nothing more changed: as it is.
    answer.now = team('online')
    await nextAsk(page, backend)
    expect(await rowIds(page)).toEqual([301, 303, 305])

    await page.getByRole('button', { name: IN_EN.more, exact: true }).click()
    await expect.poll(() => rowIds(page)).toEqual([301, 303, 305, 306, 304])
    expect(listReads(backend).at(-1)).toEqual({ view: 'queue', group: '1', cursor: 'second' })
    await expect(page.getByRole('button', { name: IN_EN.more, exact: true })).toHaveCount(0)

    // All the pages read, one queued later joins at the end; another group's still stays out.
    answer.now = {
      status: 200,
      body: workbenchChanges({ conversations: [queued(309, '14:40'), queued(310, '14:01', { group: BILLING })] }),
    }
    await nextAsk(page, backend)
    await expect.poll(() => rowIds(page)).toEqual([301, 303, 305, 306, 304, 309])
  })

  test('with all of the queues, any group’s comes in where its round began', async ({ page, backend }) => {
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.get('view') === 'queue'
        ? list({ conversations: [queued(301, '14:02'), queued(305, '14:05')] })
        : list(),
    )
    await opened(page, backend)
    await queueTab(page).click()
    await expect.poll(() => rowIds(page)).toEqual([301, 305])

    answer.now = {
      status: 200,
      body: workbenchChanges({
        conversations: [queued(310, '14:01', { group: BILLING }), queued(303, '14:05', { group: EVENTS })],
      }),
    }
    await nextAsk(page, backend)
    await expect.poll(() => rowIds(page)).toEqual([310, 301, 303, 305])
  })

  // -- empty, failed ------------------------------------------------------------------

  test('an empty queue says empty_q; one not read says so with a retry, which asks for the queue again', async ({
    page,
    backend,
  }) => {
    let queue: Reply = UNREACHABLE
    backend.on('GET', CONVERSATIONS, (request) =>
      new URL(request.url()).searchParams.get('view') === 'queue' ? queue : list(),
    )
    await opened(page, backend)
    await queueTab(page).click()
    await expect(page.getByRole('heading', { name: IN_EN.list_bad, exact: true })).toBeVisible()
    await expect(page.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()

    queue = list({ conversations: [] })
    await page.getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(page.getByRole('heading', { name: AS_EN.empty_q, exact: true })).toBeVisible()
    await expect(page.getByText(AS_EN.empty_q_sub, { exact: true })).toBeVisible()
    expect(listReads(backend).slice(-2)).toEqual([{ view: 'queue' }, { view: 'queue' }])
    await expect(page.getByText(IN_EN.empty_h, { exact: true })).toHaveCount(0)
  })

  // -- on a phone ---------------------------------------------------------------------

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    /** Nothing across scrolls sideways: the page, the filters, the drop-down, the rows, each tab. */
    async function fitsAll(page: Page) {
      await fitsAcross(page)
      const over = await page.evaluate(() =>
        [...document.querySelectorAll('.wb-filters, .wb-tabs, .wb-tabs button, .wb-numbers select, .wb-rows, .wb-row')].map(
          (each) => each.scrollWidth - each.clientWidth,
        ),
      )
      expect(over.length).toBeGreaterThan(5)
      expect(over.every((each) => each <= 0)).toBe(true)
    }

    test('the filters, the groups’ drop-down and the rows fit across in either language', async ({ page, backend }) => {
      const long = { id: 5, name: 'Corporate events and large group bookings' }
      const rows = [
        workbenchSummary(201, {
          state: 'requested',
          assignee: ME,
          group: BOOKINGS,
          reply_due_at: workbenchMoment('09:05', '2026-12-21'),
          assigning: true,
        }),
        queued(212, '16:40', {
          since: workbenchMoment('16:40', '2026-12-19'),
          queued_at: workbenchMoment('16:40', '2026-12-19'),
          group: long,
        }),
        ...WORKBENCH_ROWS,
      ]
      backend.on('GET', CONVERSATIONS, () => list({ conversations: rows, groups: [BOOKINGS, long] }))
      await opened(page, backend)
      await fitsAll(page)

      await queueTab(page).click()
      await expect(groupsPick(page)).toBeVisible()
      await groupsPick(page).selectOption('5')
      await expect(rowOf(page, 212)).toBeVisible()
      await fitsAll(page)

      await page.getByRole('button', { name: `${IN_EN.account}: ${USERNAME}`, exact: true }).click()
      const menu = page.getByRole('dialog', { name: IN_EN.account })
      await menu.getByRole('button', { name: '中文', exact: true }).click()
      await page.getByRole('dialog', { name: IN_ZH.account }).getByRole('button', { name: IN_ZH.close, exact: true }).click()
      await expect(queueTab(page, true)).toHaveAttribute('aria-pressed', 'true')
      await expect(groupsPick(page, true)).toHaveValue('5')
      await rowSays(page, 212, 'waiting', AS_ZH.t_queue, `${long.name} · 12月19日 下午 4:40 起`)
      await fitsAll(page)

      await page.getByRole('button', { name: IN_ZH.all, exact: true }).click()
      await expect(numbersPick(page, true)).toBeVisible()
      await rowSays(page, 201, 'you', IN_ZH.t_you, '12月21日 上午 9:05 前回复', true)
      await fitsAll(page)
    })

    test('an empty queue fits across too, as assign-queue-empty-phone', async ({ page, backend }) => {
      backend.on('GET', CONVERSATIONS, (request) =>
        new URL(request.url()).searchParams.get('view') === 'queue' ? list({ conversations: [] }) : list(),
      )
      await opened(page, backend)
      await queueTab(page).click()
      await expect(page.getByRole('heading', { name: AS_EN.empty_q, exact: true })).toBeVisible()
      await expect(groupsPick(page)).toHaveValue('')
      await fitsAcross(page)
    })
  })
})

// -- taking a chat, and the chat no longer one's own while writing (CHAT-TASK-115) --

const HALF = 'Half a reply, still being written'
const OTHERS = IN_EN.others.replaceAll('{name}', 'alex')
const DUE_AT = workbenchMoment('14:58')

function claimPath(id: number): string {
  return `${chatPath(id)}/claim`
}

function claims(backend: FakeBackend, id: number) {
  return backend.calls.filter((call) => call.method === 'POST' && call.path === claimPath(id))
}

function replies(backend: FakeBackend, id: number) {
  return backend.calls.filter((call) => call.method === 'POST' && call.path === `${chatPath(id)}/reply`)
}

function backgroundReads(backend: FakeBackend, id: number): number {
  return chatReads(backend, id).filter((query) => query.background === '1').length
}

function composer(page: Page) {
  return page.locator('.wb-conversation .wb-composer')
}

function takeButton(page: Page, zh = false) {
  return composer(page).getByRole('button', { name: (zh ? AS_ZH : AS_EN).take, exact: true })
}

function replyBox(page: Page, zh = false) {
  return composer(page).getByRole('textbox', { name: (zh ? IN_ZH : IN_EN).write, exact: true })
}

function sendButton(page: Page) {
  return composer(page).getByRole('button', { name: IN_EN.send, exact: true })
}

function copyButton(page: Page) {
  return composer(page).getByRole('button', { name: IN_EN.copy, exact: true })
}

function alertOf(page: Page) {
  return composer(page).getByRole('alert')
}

function notes(page: Page) {
  return composer(page).locator('.wb-compose-note')
}

function header(page: Page) {
  return page.locator('.wb-chat-heads p')
}

/** A first page of `summary`, with `events` for its records, its window open until 2:21 pm tomorrow unless said. */
function detailOf(
  summary: WorkbenchSummary,
  events: WorkbenchEventAnswer[] = [],
  window: string | null = workbenchMoment('14:21', '2026-12-21'),
): Reply {
  return { status: 200, body: { ...workbenchDetail(summary, WORKBENCH_MESSAGES), events, window_closes_at: window } }
}

function claimed(summary: WorkbenchSummary | null): Reply {
  return { status: 200, body: { summary } }
}

function refused(status: number, detail: string, summary: WorkbenchSummary | null = null): Reply {
  return { status, body: { detail, summary } }
}

function giving(...summaries: WorkbenchSummary[]): Reply {
  return { status: 200, body: workbenchChanges({ conversations: summaries }) }
}

/** Mine since 2:20 pm, to be replied to by 2:58 pm. */
function mineDue(id: number, fields: Partial<WorkbenchSummary> = {}): WorkbenchSummary {
  return workbenchSummary(id, {
    state: 'requested',
    since: workbenchMoment('14:16'),
    assignee: ME,
    group: BOOKINGS,
    assigned_at: workbenchMoment('14:20'),
    reply_due_at: DUE_AT,
    updated_at: workbenchMoment('14:20'),
    assigning: true,
    ...fields,
  })
}

/** `summary` as the one signed in's from 3 pm. */
function takenBy(summary: WorkbenchSummary, who = ME): WorkbenchSummary {
  const at = workbenchMoment('15:00')
  return { ...summary, assignee: who, assigned_at: at, queued_at: null, reply_due_at: workbenchMoment('15:10'), updated_at: at }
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

/** The list showing `summary` alone, and its chat opened, read as `detail` is when each read comes. */
async function openChat(
  page: Page,
  backend: FakeBackend,
  summary: WorkbenchSummary,
  detail: { now: Reply } = { now: detailOf(summary) },
) {
  backend.on('GET', CONVERSATIONS, () => list({ conversations: [summary] }))
  backend.on('GET', chatPath(summary.id), () => detail.now)
  await page.goto('/workbench')
  await rowOf(page, summary.id).click()
  await expect(page.locator('.wb-chat-heads h1')).toHaveText(`+60100000${summary.id}`)
  return detail
}

test.describe('taking a chat', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  let answer: { now: Reply | Promise<Reply> }

  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    answer = answering(backend, team('online'))
  })

  // -- the button -------------------------------------------------------------------

  for (const role of ['agent', 'supervisor'] as const) {
    test(`Take this chat, for ${role === 'agent' ? 'an agent' : 'a supervisor'}: only nobody’s and assigning, beside what replying does`, async ({
      page,
      backend,
    }) => {
      backend.on('GET', SESSION, () => signedInAs(role))
      const cases: { summary: WorkbenchSummary; take: boolean; note: string | null }[] = [
        { summary: workbenchSummary(401, { assigning: true }), take: true, note: IN_EN.take_ai },
        { summary: queued(402, '14:16'), take: true, note: AS_EN.take_queue },
        {
          summary: workbenchSummary(403, {
            state: 'requested',
            since: workbenchMoment('14:12'),
            waiting_for_group: true,
            assigning: true,
          }),
          take: true,
          note: IN_EN.take_wait,
        },
        {
          summary: workbenchSummary(404, { state: 'human', phone_touched: true, group: BOOKINGS, assigning: true }),
          take: true,
          note: null,
        },
        {
          summary: workbenchSummary(405, { state: 'human', assignee: ME, group: BOOKINGS, assigning: true }),
          take: false,
          note: null,
        },
        {
          summary: workbenchSummary(406, { state: 'human', assignee: ALEX, group: BOOKINGS, assigning: true }),
          take: false,
          note: role === 'agent' ? OTHERS : null,
        },
        { summary: workbenchSummary(407), take: false, note: IN_EN.take_ai },
      ]
      await shownWith(page, backend, cases.map((each) => each.summary))
      for (const each of cases) {
        await rowOf(page, each.summary.id).click()
        await expect(page.locator('.wb-chat-heads h1')).toHaveText(`+60100000${each.summary.id}`)
        if (each.note === null) await expect(notes(page)).toHaveCount(0)
        else await expect(notes(page)).toHaveText([each.note])
        await expect(takeButton(page)).toHaveCount(each.take ? 1 : 0)
        if (!each.take) continue
        await expect(takeButton(page)).toHaveClass('wb-secondary')
        await expect(takeButton(page)).toBeEnabled()
        const button = (await takeButton(page).boundingBox())!
        const box = (await replyBox(page).boundingBox())!
        expect(button.y + button.height).toBeLessThanOrEqual(box.y)
        expect(button.x + button.width).toBeGreaterThan(box.x + box.width - 2)
        if (each.note === null) continue
        // On the line of what replying does, after it.
        const note = (await notes(page).boundingBox())!
        expect(note.x + note.width).toBeLessThanOrEqual(button.x)
        expect(Math.abs(note.y + note.height / 2 - (button.y + button.height / 2))).toBeLessThan(12)
      }
      expect(paths(backend).filter((each) => each.startsWith('POST'))).toEqual([])
    })
  }

  test('with the window closed the line stays, and shut_sub goes under it, in either language', async ({ page, backend }) => {
    const summary = queued(402, '14:16')
    await openChat(page, backend, summary, { now: detailOf(summary, [], null) })
    await expect(notes(page)).toHaveText([AS_EN.take_queue, IN_EN.shut_sub])
    await expect(takeButton(page)).toBeEnabled()
    await expect(replyBox(page)).toBeDisabled()

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await expect(notes(page)).toHaveText([AS_ZH.take_queue, IN_ZH.shut_sub])
    await expect(takeButton(page, true)).toBeEnabled()
  })

  // -- pressing -----------------------------------------------------------------------

  test('Take: no body, the token, sent once for a double click, Send off on its way; the 200 changes header, tag and box, the words kept', async ({
    page,
    backend,
  }) => {
    const summary = queued(402, '14:16')
    const claim = held()
    backend.on('POST', claimPath(402), () => claim.reply)
    await openChat(page, backend, summary)
    await replyBox(page).fill(HALF)

    await takeButton(page).dblclick()
    await expect(takeButton(page)).toBeDisabled()
    await expect(sendButton(page)).toBeDisabled()
    await takeButton(page).click({ force: true })
    await sendButton(page).click({ force: true })
    await replyBox(page).press('Control+Enter')
    await settle()
    expect(claims(backend, 402)).toHaveLength(1)
    const [call] = claims(backend, 402)
    expect(call.body).toBeNull()
    expect(call.headers['content-type']).toBeUndefined()
    expect(call.headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(replies(backend, 402)).toHaveLength(0)

    claim.release(claimed(takenBy(summary)))
    await expect(header(page)).toHaveText('Reply by 3:10 pm to keep this chat')
    await expect(rowOf(page, 402).locator('.wb-badge')).toHaveText(IN_EN.t_you)
    await expect(takeButton(page)).toHaveCount(0)
    await expect(notes(page)).toHaveCount(0)
    await expect(replyBox(page)).toHaveValue(HALF)
    await expect(replyBox(page)).toBeEnabled()
    await expect(sendButton(page)).toBeEnabled()
    await expect(alertOf(page)).toHaveCount(0)
  })

  test('while a reply is on its way Take is off, and sends nothing', async ({ page, backend }) => {
    const summary = workbenchSummary(401, { assigning: true })
    const reply = held()
    backend.on('POST', `${chatPath(401)}/reply`, () => reply.reply)
    await openChat(page, backend, summary)
    await replyBox(page).fill(HALF)
    await sendButton(page).click()
    await expect(takeButton(page)).toBeDisabled()
    await takeButton(page).click({ force: true })
    await settle()
    expect(claims(backend, 401)).toHaveLength(0)

    const mine = { ...takenBy(summary), state: 'human', reply_due_at: null }
    reply.release({ status: 200, body: { status: 'sent', reply_id: 900, claimed: true, summary: mine } })
    await expect(takeButton(page)).toHaveCount(0)
    await expect(header(page)).toHaveText(IN_EN.s_you)
  })

  test('a 200 with no summary is taken as one’s own until the changes give it', async ({ page, backend }) => {
    const summary = queued(402, '14:16')
    backend.on('POST', claimPath(402), () => claimed(null))
    await openChat(page, backend, summary)
    await takeButton(page).click()
    await expect(header(page)).toHaveText(IN_EN.s_you)
    await expect(rowOf(page, 402).locator('.wb-badge')).toHaveText(IN_EN.t_you)
    await expect(takeButton(page)).toHaveCount(0)
    await expect(alertOf(page)).toHaveCount(0)

    answer.now = giving(takenBy(summary))
    await nextAsk(page, backend)
    await expect(header(page)).toHaveText('Reply by 3:10 pm to keep this chat')
  })

  test('409 already_assigned naming the one signed in is taken', async ({ page, backend }) => {
    const summary = queued(402, '14:16')
    backend.on('POST', claimPath(402), () => refused(409, 'already_assigned', takenBy(summary)))
    await openChat(page, backend, summary)
    await replyBox(page).fill(HALF)
    await takeButton(page).click()
    await expect(header(page)).toHaveText('Reply by 3:10 pm to keep this chat')
    await expect(alertOf(page)).toHaveCount(0)
    await expect(replyBox(page)).toHaveValue(HALF)
    await expect(replyBox(page)).toBeEnabled()
  })

  // -- not taken ------------------------------------------------------------------------

  for (const { name, role, written } of [
    { name: 'words written', role: 'agent', written: true },
    { name: 'nothing written', role: 'agent', written: false },
    { name: 'a supervisor, words written', role: 'supervisor', written: true },
  ] as const) {
    test(`taken first by someone else, ${name}: claim_lost, in red, and who has it`, async ({ page, backend }) => {
      await recordClipboard(page)
      backend.on('GET', SESSION, () => signedInAs(role))
      const summary = queued(402, '14:16')
      backend.on('POST', claimPath(402), () => refused(409, 'already_assigned', takenBy(summary, ALEX)))
      await openChat(page, backend, summary)
      if (written) await replyBox(page).fill(`${HALF}\nand a second line`)
      await takeButton(page).click()

      await expect(alertOf(page)).toHaveText('alex took this chat first.')
      await expect(alertOf(page)).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
      await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
      await expect(takeButton(page)).toHaveCount(0)
      if (role === 'supervisor') {
        await expect(replyBox(page)).toBeEnabled()
        await expect(replyBox(page)).not.toHaveAttribute('readonly')
        await expect(sendButton(page)).toBeEnabled()
      } else if (written) {
        await expect(replyBox(page)).toHaveAttribute('readonly', '')
        await expect(sendButton(page)).toHaveCount(0)
        await copyButton(page).click()
        await expect.poll(() => copied(page)).toEqual([`${HALF}\nand a second line`])
      } else {
        await expect(notes(page)).toHaveText([OTHERS])
        await expect(replyBox(page)).toHaveCount(0)
      }
      expect(claims(backend, 402)).toHaveLength(1)
    })
  }

  for (const { name, reply } of [
    { name: 'a 503', reply: UNREACHABLE },
    { name: 'no network', reply: OFFLINE },
    { name: 'another 409', reply: refused(409, 'round_in_progress', queued(402, '14:16')) },
    { name: '409 already_assigned with no summary', reply: refused(409, 'already_assigned') },
    { name: 'a 200 that is not JSON', reply: { status: 200, text: '<!doctype html>' } as Reply },
    { name: 'no answer in 15 seconds', reply: null },
  ]) {
    test(`${name}: not_taken, in red, the chat read again, and Take ready to press again`, async ({ page, backend }) => {
      const summary = queued(402, '14:16')
      backend.on('POST', claimPath(402), () => reply ?? held().reply)
      await openChat(page, backend, summary)
      await replyBox(page).fill(HALF)
      await takeButton(page).click()
      if (reply === null) {
        await page.clock.runFor(ANSWER_WAIT - 100)
        await settle()
        await expect(takeButton(page)).toBeDisabled()
        await expect(alertOf(page)).toHaveCount(0)
        await page.clock.runFor(100)
      }
      await expect(alertOf(page)).toHaveText(AS_EN.not_taken)
      await expect(alertOf(page)).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
      await expect(takeButton(page)).toBeEnabled()
      await expect(replyBox(page)).toHaveValue(HALF)
      await expect.poll(() => chatReads(backend, 402).at(-1)).toEqual({ background: '1' })

      const again = held()
      backend.on('POST', claimPath(402), () => again.reply)
      await takeButton(page).click()
      await expect(alertOf(page)).toHaveCount(0)
      again.release(claimed(takenBy(summary)))
      await expect(takeButton(page)).toHaveCount(0)
      expect(claims(backend, 402)).toHaveLength(2)
    })
  }

  test('a 404: the chat is no longer to be seen, and its row leaves the list', async ({ page, backend }) => {
    backend.on('POST', claimPath(402), () => ({ status: 404, body: { detail: 'not_found' } }))
    await openChat(page, backend, queued(402, '14:16'))
    await takeButton(page).click()
    await expect(page.getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    await expect(rowOf(page, 402)).toHaveCount(0)
  })

  test('403 csrf_failed, the same person: not_taken, and the next press goes with the new token', async ({ page, backend }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => reading)
    const summary = queued(402, '14:16')
    backend.on('POST', claimPath(402), () => claimed(takenBy(summary)))
    await openChat(page, backend, summary)

    reading = sessionWith({ csrf_token: NEW_TOKEN })
    backend.csrfToken = NEW_TOKEN
    await takeButton(page).click()
    await expect(alertOf(page)).toHaveText(AS_EN.not_taken)
    await settle()
    expect(claims(backend, 402)).toHaveLength(1)

    await takeButton(page).click()
    await expect(takeButton(page)).toHaveCount(0)
    expect(claims(backend, 402).map((call) => call.headers['x-csrf-token'])).toEqual([WORKBENCH_SESSION.csrf_token, NEW_TOKEN])
  })

  // -- taken back while writing ---------------------------------------------------------

  const TIMED_OUT = workbenchEvent(31, { created_at: DUE_AT })
  const BACK_IN_QUEUE: Partial<WorkbenchSummary> = {
    assignee: null,
    assigned_at: null,
    reply_due_at: null,
    queued_at: DUE_AT,
    updated_at: DUE_AT,
  }
  const BACK_TO_AI: Partial<WorkbenchSummary> = { ...BACK_IN_QUEUE, state: 'ai', since: null, group: null, queued_at: null }
  const BOSS = { id: 9, name: 'boss' }

  for (const { name, after, events, said } of [
    { name: 'back in the queue', after: BACK_IN_QUEUE, events: [TIMED_OUT], said: AS_EN.timed_out },
    { name: 'back with the AI', after: BACK_TO_AI, events: [TIMED_OUT], said: AS_EN.timed_out_ai },
    {
      name: 'moved to another group’s queue by a supervisor',
      after: { ...BACK_IN_QUEUE, group: BILLING },
      events: [
        workbenchEvent(32, {
          kind: 'transferred',
          reason: null,
          actor_kind: 'supervisor',
          actor_account: BOSS,
          to_group: BILLING,
          created_at: DUE_AT,
        }),
      ],
      said: null,
    },
    {
      name: 'handed back',
      after: BACK_TO_AI,
      events: [
        workbenchEvent(33, {
          kind: 'round_ended',
          reason: 'handback',
          from_account: null,
          actor_kind: 'agent',
          actor_account: ME,
          created_at: DUE_AT,
        }),
      ],
      said: null,
    },
    {
      name: 'taken back before it was theirs',
      after: BACK_IN_QUEUE,
      events: [workbenchEvent(34, { created_at: workbenchMoment('14:10') })],
      said: null,
    },
    {
      name: 'someone else taken back',
      after: BACK_IN_QUEUE,
      events: [workbenchEvent(35, { from_account: ALEX, created_at: DUE_AT })],
      said: null,
    },
  ]) {
    for (const skew of [-3_600_000, 3_600_000]) {
      test(`mine, then nobody’s, ${name}, the browser’s clock ${skew < 0 ? 'an hour slow' : 'an hour fast'}: ${
        said === null ? 'nothing said' : 'said, in yellow'
      }, the words kept and the box open`, async ({ page, backend }) => {
        await page.clock.setSystemTime(new Date(Date.parse(NOW) + skew))
        const before = mineDue(411)
        const now = { ...before, ...after }
        const detail = await openChat(page, backend, before)
        await replyBox(page).fill(HALF)
        await nextAsk(page, backend)

        detail.now = detailOf(now, events)
        answer.now = giving(now)
        await nextAsk(page, backend)
        answer.now = team('online')
        await expect.poll(() => backgroundReads(backend, 411)).toBeGreaterThan(0)
        await settle()
        if (said === null) await expect(alertOf(page)).toHaveCount(0)
        else {
          await expect(alertOf(page)).toHaveText(said)
          await expect(alertOf(page)).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
        }
        await expect(replyBox(page)).toHaveValue(HALF)
        await expect(replyBox(page)).toBeEnabled()
        await expect(sendButton(page)).toBeEnabled()
        await expect(takeButton(page)).toBeEnabled()

        // Sent: taken back, and what was said goes.
        backend.on('POST', `${chatPath(411)}/reply`, () => ({
          status: 200,
          body: { status: 'sent', reply_id: 900, claimed: true, summary: takenBy(now) },
        }))
        await sendButton(page).click()
        await expect(alertOf(page)).toHaveCount(0)
        await expect(takeButton(page)).toHaveCount(0)
        expect(replies(backend, 411)).toHaveLength(1)
      })
    }
  }

  test('taken back: a read that fails leaves it to the next; nothing written says nothing; who has it changing takes it away', async ({
    page,
    backend,
  }) => {
    const before = mineDue(411)
    const now = { ...before, ...BACK_IN_QUEUE }
    const detail = await openChat(page, backend, before)
    await replyBox(page).fill(HALF)

    detail.now = UNREACHABLE
    answer.now = giving(now)
    await nextAsk(page, backend)
    answer.now = team('online')
    await expect.poll(() => backgroundReads(backend, 411)).toBe(1)
    await settle()
    await expect(alertOf(page)).toHaveCount(0)

    detail.now = detailOf(now, [TIMED_OUT])
    await nextAsk(page, backend)
    await expect(alertOf(page)).toHaveText(AS_EN.timed_out)

    // Someone takes it: what was said goes.
    const alexHas = { ...takenBy(now, ALEX), updated_at: workbenchMoment('15:00') }
    detail.now = detailOf(alexHas, [TIMED_OUT])
    answer.now = giving(alexHas)
    await nextAsk(page, backend)
    await expect(alertOf(page)).toHaveText(IN_EN.taken.replaceAll('{name}', 'alex'))

    // Another chat of mine, taken back with nothing written: nothing said.
    const other = mineDue(412)
    const otherNow = { ...other, ...BACK_IN_QUEUE }
    const otherDetail = await openChat(page, backend, other)
    otherDetail.now = detailOf(otherNow, [TIMED_OUT])
    answer.now = giving(otherNow)
    await nextAsk(page, backend)
    await expect.poll(() => backgroundReads(backend, 412)).toBeGreaterThan(0)
    await settle()
    await expect(alertOf(page)).toHaveCount(0)
    await expect(notes(page)).toHaveText([AS_EN.take_queue])
  })

  // -- someone else's while writing -------------------------------------------------------

  for (const { name, role, before, written, said } of [
    { name: 'mine, words written', role: 'agent', before: mineDue(421), written: true, said: 'moved_off' },
    { name: 'mine, nothing written', role: 'agent', before: mineDue(421), written: false, said: 'others' },
    { name: 'nobody’s, words written', role: 'agent', before: queued(421, '14:16'), written: true, said: 'taken' },
    { name: 'mine, a supervisor, words written', role: 'supervisor', before: mineDue(421), written: true, said: 'moved_off' },
  ] as const) {
    test(`someone else’s while writing, ${name}: ${said}`, async ({ page, backend }) => {
      await recordClipboard(page)
      backend.on('GET', SESSION, () => signedInAs(role))
      const alexHas = { ...takenBy(before, ALEX), updated_at: workbenchMoment('14:59') }
      const detail = await openChat(page, backend, before)
      const text = `${HALF}\n${'and more '.repeat(20)}`
      if (written) await replyBox(page).fill(text)

      detail.now = detailOf(alexHas)
      answer.now = giving(alexHas)
      await nextAsk(page, backend)
      answer.now = team('online')
      await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
      if (said === 'others') {
        await expect(notes(page)).toHaveText([OTHERS])
        await expect(replyBox(page)).toHaveCount(0)
        await expect(alertOf(page)).toHaveCount(0)
        return
      }
      const red = said === 'taken'
      await expect(alertOf(page)).toHaveText((red ? IN_EN.taken : AS_EN.moved_off).replaceAll('{name}', 'alex'))
      await expect(alertOf(page)).toHaveCSS('background-color', rgb(LIGHT[red ? '--wb-err-bg' : '--wb-warn-bg']))
      await expect(replyBox(page)).toHaveValue(text)
      if (role === 'supervisor') {
        await expect(replyBox(page)).not.toHaveAttribute('readonly')
        await expect(sendButton(page)).toBeEnabled()
        return
      }
      await expect(replyBox(page)).toHaveAttribute('readonly', '')
      await expect(sendButton(page)).toHaveCount(0)
      await copyButton(page).click()
      await expect.poll(() => copied(page)).toEqual([text])
    })
  }

  // -- on a phone -------------------------------------------------------------------------

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    /** Nothing scrolls sideways, the box and the buttons within the screen, Take on one line. */
    async function fits(page: Page) {
      const over = await page.evaluate(() =>
        [document.documentElement, document.querySelector('.wb-composer')].map((each) =>
          each ? each.scrollWidth - each.clientWidth : null,
        ),
      )
      expect(over).toEqual([0, 0])
      for (const part of [replyBox(page), composer(page).getByRole('button')]) {
        for (const each of await part.all()) {
          const rect = (await each.boundingBox())!
          expect(rect.x).toBeGreaterThanOrEqual(0)
          expect(rect.x + rect.width).toBeLessThanOrEqual(375)
        }
      }
    }

    test('Take beside take_queue, and claim_lost with the words, fit across in either language', async ({ page, backend }) => {
      const summary = queued(402, '14:16')
      backend.on('POST', claimPath(402), () => refused(409, 'already_assigned', takenBy(summary, ALEX)))
      await openChat(page, backend, summary)
      await expect(notes(page)).toHaveText([AS_EN.take_queue])
      await fits(page)
      expect(await lines(page, '.wb-offer .wb-secondary')).toBe(1)

      await page.getByRole('button', { name: IN_EN.back, exact: true }).click()
      await page.getByRole('button', { name: `${IN_EN.account}: ${USERNAME}`, exact: true }).click()
      await page.getByRole('dialog', { name: IN_EN.account }).getByRole('button', { name: '中文', exact: true }).click()
      await page.getByRole('dialog', { name: IN_ZH.account }).getByRole('button', { name: IN_ZH.close, exact: true }).click()
      await rowOf(page, 402).click()
      await expect(notes(page)).toHaveText([AS_ZH.take_queue])
      await fits(page)
      expect(await lines(page, '.wb-offer .wb-secondary')).toBe(1)

      await replyBox(page, true).fill(`${'w'.repeat(200)} ${'长'.repeat(100)}`)
      await takeButton(page, true).click()
      await expect(alertOf(page)).toHaveText(AS_ZH.claim_lost.replaceAll('{name}', 'alex'))
      await expect(replyBox(page, true)).toHaveAttribute('readonly', '')
      await fits(page)
    })
  })
})

// -- transferring and assigning (CHAT-TASK-116) ------------------------------------

const TEAM = '/api/workbench/team'
const ZH = WORKBENCH_TEXT.zh
const PRIYA = { id: 10, name: 'priya' }

function member(id: number, username: string, fields: Partial<WorkbenchMember> = {}): WorkbenchMember {
  return { id, username, role: 'agent', platform_staff: false, presence: 'online', in_hand: 0, groups: [BOOKINGS], ...fields }
}

/** The team as the backend gives it, in its order: the one signed in first, away with three chats. */
const MEMBERS: WorkbenchMember[] = [
  member(7, USERNAME, { presence: 'away', in_hand: 3 }),
  member(12, 'acuven-jo', { presence: 'away', platform_staff: true, groups: [BILLING] }),
  member(8, 'alex', { in_hand: 1, groups: [BOOKINGS, BILLING] }),
  member(11, 'farah', { presence: 'away' }),
  member(10, 'priya'),
  member(13, 'sam', { presence: 'away', groups: [EVENTS] }),
  member(14, 'nadia', { presence: 'away', in_hand: 2, groups: [] }),
]

/** As an agent sees them: online first, then the rest in the team's order, without themselves. */
const AGENT_NAMES = ['alex', 'priya', 'acuven-jo', 'farah', 'sam', 'nadia']

function teamOf(members: WorkbenchMember[] = MEMBERS): Reply {
  return { status: 200, body: { members } }
}

type Verb = 'transfer' | 'assign'

function movePath(id: number, verb: Verb): string {
  return `${chatPath(id)}/${verb}`
}

function moves(backend: FakeBackend, id: number, verb: Verb) {
  return backend.calls.filter((call) => call.method === 'POST' && call.path === movePath(id, verb))
}

function teamReads(backend: FakeBackend): number {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === TEAM).length
}

/** The header's buttons, Back and More actions aside. */
function headButtons(page: Page) {
  return page.locator('.wb-chat-head .wb-secondary')
}

function moveButton(page: Page, supervisor = false, zh = false) {
  const words = zh ? AS_ZH : AS_EN
  return page.locator('.wb-chat-head').getByRole('button', { name: supervisor ? words.assign : words.transfer, exact: true })
}

function actsButton(page: Page, zh = false) {
  return page.locator('.wb-chat-head').getByRole('button', { name: (zh ? AS_ZH : AS_EN).acts, exact: true })
}

function actsSheet(page: Page, zh = false) {
  return page.getByRole('dialog', { name: (zh ? AS_ZH : AS_EN).acts, exact: true })
}

function moveDialog(page: Page, supervisor = false, zh = false) {
  const words = zh ? AS_ZH : AS_EN
  return page.getByRole('dialog', { name: supervisor ? words.assign_h : words.transfer_h, exact: true })
}

function picks(dialog: Locator) {
  return dialog.locator('.wb-pick')
}

function pickOf(dialog: Locator, name: string) {
  return picks(dialog).filter({ hasText: name })
}

function names(dialog: Locator) {
  return dialog.locator('.wb-pick-name > span:first-child')
}

function mainButton(dialog: Locator) {
  return dialog.locator('.wb-ends .wb-send')
}

/** The dialog's tab of that name: people or groups (CHAT-TASK-117). */
function tabOf(dialog: Locator, name: string) {
  return dialog.locator('.wb-tabs').getByRole('button', { name, exact: true })
}

/** The chat open, as `openChat`, with words in the box when given, and the dialog opened from the header. */
async function openMove(
  page: Page,
  backend: FakeBackend,
  summary: WorkbenchSummary,
  { supervisor = false, words = '' }: { supervisor?: boolean; words?: string } = {},
) {
  const detail = await openChat(page, backend, summary)
  if (words !== '') await replyBox(page).fill(words)
  await moveButton(page, supervisor).click()
  const dialog = moveDialog(page, supervisor)
  await expect(dialog).toBeVisible()
  return { dialog, detail }
}

/** Nothing written down that names the customer or a colleague. */
async function nothingKept(page: Page) {
  const kept = await page.evaluate(() =>
    JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage), window.location.href]),
  )
  for (const secret of ['60100000', 'alex', 'priya', 'farah', 'acuven-jo']) expect(kept).not.toContain(secret)
}

/** Each case: who should see what in the header, Back aside. */
function moveCases(): { summary: WorkbenchSummary; agent: string[]; supervisor: string[] }[] {
  return [
    // With the AI, assigning.
    { summary: workbenchSummary(601, { assigning: true }), agent: [], supervisor: [AS_EN.assign] },
    { summary: queued(602, '14:16'), agent: [], supervisor: [AS_EN.assign, IN_EN.handback] },
    { summary: mineDue(603), agent: [AS_EN.transfer, IN_EN.handback], supervisor: [AS_EN.assign, IN_EN.handback] },
    {
      summary: workbenchSummary(604, { state: 'human', assignee: ALEX, group: BOOKINGS, assigning: true }),
      agent: [],
      supervisor: [AS_EN.assign, IN_EN.handback],
    },
    // Mine, on a number not assigning.
    {
      summary: workbenchSummary(605, { state: 'human', assignee: ME, group: BOOKINGS }),
      agent: [IN_EN.handback],
      supervisor: [IN_EN.handback],
    },
  ]
}

test.describe('transferring and assigning', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  let answer: { now: Reply | Promise<Reply> }

  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', TEAM, () => teamOf())
    answer = answering(backend, team('online'))
  })

  // -- the buttons ----------------------------------------------------------------------

  test('Transfer for an agent’s own, Assign for a supervisor’s any, beside Hand back; none while not assigning', async ({
    page,
    backend,
  }) => {
    const cases = moveCases()
    for (const role of ['agent', 'supervisor'] as const) {
      backend.on('GET', SESSION, () => signedInAs(role))
      await shownWith(page, backend, cases.map((each) => each.summary))
      for (const each of cases) {
        await rowOf(page, each.summary.id).click()
        await expect(page.locator('.wb-chat-heads h1')).toHaveText(`+60100000${each.summary.id}`)
        if (each[role].length === 0) await expect(headButtons(page)).toHaveCount(0)
        else await expect(headButtons(page)).toHaveText(each[role])
        await expect(actsButton(page)).toHaveCount(0)
      }
    }
    expect(teamReads(backend)).toBe(0)
    expect(paths(backend).filter((each) => each.startsWith('POST'))).toEqual([])
  })

  // -- the list ---------------------------------------------------------------------------

  test('an agent’s list: online first, then the team’s order, without themselves; chats, groups, Acuven and presence, in either language', async ({
    page,
    backend,
  }) => {
    const { dialog } = await openMove(page, backend, mineDue(603))
    await expect(names(dialog)).toHaveText(AGENT_NAMES)
    await expect(dialog.locator('.wb-pick-about')).toHaveText([
      '1 chat · Bookings, Billing',
      'No chats · Bookings',
      'No chats · Billing',
      'No chats · Bookings',
      'No chats · Events',
      '2 chats',
    ])
    await expect(dialog.locator('.wb-pick-is')).toHaveText([AS_EN.online, AS_EN.online, ...Array(4).fill(AS_EN.away)])
    await expect(dialog.locator('.wb-staff')).toHaveCount(1)
    await expect(pickOf(dialog, 'acuven-jo').locator('.wb-staff')).toHaveText('Acuven')
    await expect(pickOf(dialog, 'alex').locator('.wb-presence-dot')).toHaveCSS('background-color', rgb(LIGHT['--wb-passed']))
    await expect(pickOf(dialog, 'farah').locator('.wb-presence-dot')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
    await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
    await expect(mainButton(dialog)).toHaveText(AS_EN.transfer)
    await expect(mainButton(dialog)).toBeDisabled()
    // On people, the first of the two tabs (CHAT-TASK-117).
    await expect(dialog.locator('.wb-tabs button')).toHaveText([AS_EN.people, AS_EN.groups])
    await expect(tabOf(dialog, AS_EN.people)).toHaveAttribute('aria-pressed', 'true')
    await expect(tabOf(dialog, AS_EN.groups)).toHaveAttribute('aria-pressed', 'false')

    await dialog.getByRole('button', { name: EN.cancel, exact: true }).click()
    await expect(dialog).toHaveCount(0)
    await page.getByRole('button', { name: '中文', exact: true }).click()
    await moveButton(page, false, true).click()
    const zh = moveDialog(page, false, true)
    await expect(names(zh)).toHaveText(AGENT_NAMES)
    await expect(zh.locator('.wb-pick-about')).toHaveText([
      '手上 1 段 · Bookings、Billing',
      '手上没有对话 · Bookings',
      '手上没有对话 · Billing',
      '手上没有对话 · Bookings',
      '手上没有对话 · Events',
      '手上 2 段',
    ])
    await expect(zh.locator('.wb-pick-is')).toHaveText([AS_ZH.online, AS_ZH.online, ...Array(4).fill(AS_ZH.away)])
    await expect(pickOf(zh, 'acuven-jo').locator('.wb-staff')).toHaveText('Acuven')
    await expect(mainButton(zh)).toHaveText(AS_ZH.transfer)
    await expect(zh.getByRole('button', { name: ZH.cancel, exact: true })).toBeVisible()
    // Read again on every opening.
    expect(teamReads(backend)).toBe(2)
  })

  test('a supervisor’s list has themselves, written as me, and not whoever has the chat now, in either language', async ({
    page,
    backend,
  }) => {
    backend.on('GET', SESSION, () => signedInAs('supervisor'))
    const alexHas = workbenchSummary(604, { state: 'human', assignee: ALEX, group: BOOKINGS, assigning: true })
    const { dialog } = await openMove(page, backend, alexHas, { supervisor: true })
    await expect(names(dialog)).toHaveText(['priya', `${USERNAME} (you)`, 'acuven-jo', 'farah', 'sam', 'nadia'])
    await expect(pickOf(dialog, USERNAME).locator('.wb-pick-about')).toHaveText('3 chats · Bookings')
    await expect(dialog.locator('.wb-sheet-title')).toHaveText(AS_EN.assign_h)
    await expect(mainButton(dialog)).toHaveText(AS_EN.assign)

    await dialog.getByRole('button', { name: EN.cancel, exact: true }).click()
    await page.getByRole('button', { name: '中文', exact: true }).click()
    await moveButton(page, true, true).click()
    const zh = moveDialog(page, true, true)
    await expect(names(zh)).toHaveText(['priya', AS_ZH.me.replace('{name}', USERNAME), 'acuven-jo', 'farah', 'sam', 'nadia'])
    await expect(pickOf(zh, USERNAME).locator('.wb-pick-about')).toHaveText('手上 3 段 · Bookings')
    await expect(mainButton(zh)).toHaveText(AS_ZH.assign)
  })

  test('the team being read is a skeleton; not read, team_bad with a retry; closed before it comes, its answer is dropped', async ({
    page,
    backend,
  }) => {
    const first = held()
    let reading: Reply | Promise<Reply> = first.reply
    backend.on('GET', TEAM, () => reading)
    const { dialog } = await openMove(page, backend, mineDue(603))
    await expect(dialog.locator('.wb-picks[aria-busy="true"] .wb-pick')).toHaveCount(3)
    await expect(mainButton(dialog)).toBeDisabled()

    first.release(UNREACHABLE)
    await expect(dialog.getByRole('heading', { name: AS_EN.team_bad, exact: true })).toBeVisible()
    await expect(dialog.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(mainButton(dialog)).toBeDisabled()
    reading = teamOf()
    await dialog.getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(names(dialog)).toHaveText(AGENT_NAMES)
    await dialog.getByRole('button', { name: EN.cancel, exact: true }).click()

    // Closed while the team is on its way: nothing of it shows later.
    const late = held()
    reading = late.reply
    await moveButton(page).click()
    await expect(dialog.locator('.wb-picks[aria-busy="true"]')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    late.release(teamOf())
    await settle()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(page.locator('.wb-pick')).toHaveCount(0)
    expect(teamReads(backend)).toBe(3)
  })

  test('no one else to pick: no_people and no_people_sub, and nothing to press; whoever has it, themselves included, is not listed', async ({
    page,
    backend,
  }) => {
    backend.on('GET', TEAM, () => teamOf([MEMBERS[0]]))
    const { dialog } = await openMove(page, backend, mineDue(603))
    await expect(dialog.getByRole('heading', { name: AS_EN.no_people, exact: true })).toBeVisible()
    await expect(dialog.getByText(AS_EN.no_people_sub, { exact: true })).toBeVisible()
    await expect(picks(dialog)).toHaveCount(0)
    await expect(mainButton(dialog)).toBeDisabled()
    await dialog.getByRole('button', { name: EN.cancel, exact: true }).click()

    // A supervisor, the chat theirs: themselves not listed either.
    backend.on('GET', SESSION, () => signedInAs('supervisor'))
    const second = await openMove(page, backend, mineDue(603), { supervisor: true })
    await expect(second.dialog.getByRole('heading', { name: AS_EN.no_people, exact: true })).toBeVisible()
    await expect(mainButton(second.dialog)).toBeDisabled()
  })

  // -- sending it -------------------------------------------------------------------------

  test('Transfer: account_id alone, as JSON with the token, sent once, the dialog held meanwhile; done, header, tag and box change, the words copyable', async ({
    page,
    backend,
  }) => {
    await recordClipboard(page)
    const summary = mineDue(603)
    const post = held()
    backend.on('POST', movePath(603, 'transfer'), () => post.reply)
    const { dialog } = await openMove(page, backend, summary, { words: HALF })

    // Away chosen: away_warn under the list, and it can go all the same.
    await pickOf(dialog, 'farah').click()
    const warn = dialog.getByRole('status')
    await expect(warn).toHaveText(AS_EN.away_warn.replace('{name}', 'farah'))
    await expect(warn).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
    const list = (await dialog.locator('fieldset.wb-picks').boundingBox())!
    expect((await warn.boundingBox())!.y).toBeGreaterThanOrEqual(list.y + list.height)
    await expect(mainButton(dialog)).toBeEnabled()
    await pickOf(dialog, 'alex').click()
    await expect(warn).toHaveCount(0)
    await expect(pickOf(dialog, 'alex').getByRole('radio')).toBeChecked()

    await mainButton(dialog).dblclick()
    await expect(mainButton(dialog)).toHaveText(AS_EN.moving)
    await expect(mainButton(dialog)).toBeDisabled()
    await mainButton(dialog).click({ force: true })
    await page.keyboard.press('Escape')
    await dialog.getByRole('button', { name: EN.cancel, exact: true }).click({ force: true })
    await dialog.locator('.wb-sheet-head').getByRole('button', { name: IN_EN.close, exact: true }).click({ force: true })
    await settle()
    await expect(dialog).toBeVisible()
    expect(moves(backend, 603, 'transfer')).toHaveLength(1)
    const [call] = moves(backend, 603, 'transfer')
    expect(call.body).toEqual({ account_id: 8 })
    expect(call.headers['content-type']).toBe('application/json')
    expect(call.headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(moves(backend, 603, 'assign')).toHaveLength(0)

    post.release(claimed(takenBy(summary, ALEX)))
    await expect(dialog).toHaveCount(0)
    await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
    await expect(rowOf(page, 603).locator('.wb-badge')).toHaveText(IN_EN.t_who.replace('{name}', 'alex'))
    const said = composer(page).getByRole('status')
    await expect(said).toHaveText(AS_EN.moved.replace('{name}', 'alex'))
    await expect(said).toHaveCSS('background-color', rgb(LIGHT['--wb-ok-bg']))
    await expect(alertOf(page)).toHaveCount(0)
    await expect(composer(page).getByText(AS_EN.moved_off.replace('{name}', 'alex'))).toHaveCount(0)
    await expect(replyBox(page)).toHaveValue(HALF)
    await expect(replyBox(page)).toHaveAttribute('readonly', '')
    await expect(sendButton(page)).toHaveCount(0)
    await expect(headButtons(page)).toHaveCount(0)
    await copyButton(page).click()
    await expect.poll(() => copied(page)).toEqual([HALF])
    await nothingKept(page)
  })

  test('a 200 with no summary is taken as the colleague chosen’s until the changes give it; nothing written, moved above others', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(603)
    backend.on('POST', movePath(603, 'transfer'), () => claimed(null))
    const { dialog } = await openMove(page, backend, summary)
    await pickOf(dialog, 'priya').click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'priya'))
    await expect(rowOf(page, 603).locator('.wb-badge')).toHaveText(IN_EN.t_who.replace('{name}', 'priya'))
    await expect(composer(page).getByRole('status')).toHaveText(AS_EN.moved.replace('{name}', 'priya'))
    await expect(notes(page)).toHaveText([IN_EN.others.replaceAll('{name}', 'priya')])
    await expect(replyBox(page)).toHaveCount(0)

    answer.now = giving(takenBy(summary, PRIYA))
    await nextAsk(page, backend)
    await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'priya'))
    await expect(composer(page).getByRole('status')).toHaveText(AS_EN.moved.replace('{name}', 'priya'))
  })

  test('Assign, a supervisor: to a colleague, then to themselves, who write on; Assigning meanwhile, and transfer never used', async ({
    page,
    backend,
  }) => {
    backend.on('GET', SESSION, () => signedInAs('supervisor'))
    const summary = queued(602, '14:16')
    const first = held()
    backend.on('POST', movePath(602, 'assign'), (request) => {
      const { account_id: to } = request.postDataJSON() as { account_id: number }
      if (to === ALEX.id) return first.reply
      return claimed({ ...takenBy(summary), updated_at: workbenchMoment('15:01') })
    })
    const { dialog } = await openMove(page, backend, summary, { supervisor: true, words: HALF })
    await pickOf(dialog, 'alex').click()
    await mainButton(dialog).click()
    await expect(mainButton(dialog)).toHaveText(AS_EN.assigning)
    await expect(mainButton(dialog)).toBeDisabled()
    first.release(claimed(takenBy(summary, ALEX)))
    await expect(dialog).toHaveCount(0)
    await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
    await expect(composer(page).getByRole('status')).toHaveText(AS_EN.moved.replace('{name}', 'alex'))
    await expect(replyBox(page)).toHaveValue(HALF)
    await expect(replyBox(page)).not.toHaveAttribute('readonly')
    await expect(sendButton(page)).toBeEnabled()

    // To themselves: nothing said, and the box theirs to write on.
    await moveButton(page, true).click()
    await expect(names(dialog)).toHaveText(['priya', `${USERNAME} (you)`, 'acuven-jo', 'farah', 'sam', 'nadia'])
    await pickOf(dialog, USERNAME).click()
    await expect(dialog.getByRole('status')).toHaveText(AS_EN.away_warn.replace('{name}', USERNAME))
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    await expect(header(page)).toHaveText('Reply by 3:10 pm to keep this chat')
    await expect(composer(page).getByRole('status')).toHaveCount(0)
    await expect(alertOf(page)).toHaveCount(0)
    await replyBox(page).press('End')
    await replyBox(page).pressSequentially(' and more')
    await expect(replyBox(page)).toHaveValue(`${HALF} and more`)
    await expect(sendButton(page)).toBeEnabled()
    expect(moves(backend, 602, 'assign').map((each) => each.body)).toEqual([{ account_id: 8 }, { account_id: 7 }])
    expect(moves(backend, 602, 'transfer')).toHaveLength(0)
  })

  test('409 target_is_assignee naming the one signed in is done, and nothing said', async ({ page, backend }) => {
    backend.on('GET', SESSION, () => signedInAs('supervisor'))
    const summary = queued(602, '14:16')
    backend.on('POST', movePath(602, 'assign'), () => refused(409, 'target_is_assignee', takenBy(summary)))
    const { dialog } = await openMove(page, backend, summary, { supervisor: true, words: HALF })
    await pickOf(dialog, USERNAME).click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    await expect(header(page)).toHaveText('Reply by 3:10 pm to keep this chat')
    await expect(composer(page).getByRole('status')).toHaveCount(0)
    await expect(alertOf(page)).toHaveCount(0)
    await expect(replyBox(page)).toHaveValue(HALF)
  })

  // -- refused, in the dialog ---------------------------------------------------------------

  for (const { name, reply } of [
    { name: '409 target_disabled', reply: refused(409, 'target_disabled', mineDue(603)) },
    { name: '409 target_expired', reply: refused(409, 'target_expired', mineDue(603)) },
    { name: '404 target_not_found', reply: refused(404, 'target_not_found', mineDue(603)) },
  ]) {
    test(`${name}: target_gone in red above the list, the team read again without them, the choice cleared`, async ({
      page,
      backend,
    }) => {
      backend.on('POST', movePath(603, 'transfer'), () => reply)
      const { dialog } = await openMove(page, backend, mineDue(603))
      await pickOf(dialog, 'alex').click()
      await mainButton(dialog).click()
      const alert = dialog.getByRole('alert')
      await expect(alert).toHaveText(AS_EN.target_gone.replace('{name}', 'alex'))
      await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
      await expect.poll(() => teamReads(backend)).toBe(2)
      // The team read again still gives them: not listed all the same.
      await expect(names(dialog)).toHaveText(AGENT_NAMES.filter((each) => each !== 'alex'))
      expect((await alert.boundingBox())!.y).toBeLessThan((await picks(dialog).first().boundingBox())!.y)
      await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
      await expect(mainButton(dialog)).toBeDisabled()
      await expect(mainButton(dialog)).toHaveText(AS_EN.transfer)
      await expect(header(page)).toHaveText('Reply by 2:58 pm to keep this chat')

      backend.on('POST', movePath(603, 'transfer'), () => claimed(takenBy(mineDue(603), PRIYA)))
      await pickOf(dialog, 'priya').click()
      await mainButton(dialog).click()
      await expect(dialog).toHaveCount(0)
      expect(moves(backend, 603, 'transfer').map((each) => each.body)).toEqual([{ account_id: 8 }, { account_id: 10 }])
    })
  }

  test('409 target_is_assignee naming someone else: move_lost says who, the team read again, the choice cleared', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(603)
    backend.on('POST', movePath(603, 'transfer'), () => refused(409, 'target_is_assignee', takenBy(summary, PRIYA)))
    const { dialog } = await openMove(page, backend, summary)
    await pickOf(dialog, 'alex').click()
    await mainButton(dialog).click()
    const alert = dialog.getByRole('alert')
    await expect(alert).toHaveText(AS_EN.move_lost.replace('{name}', 'priya'))
    await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
    await expect.poll(() => teamReads(backend)).toBe(2)
    await expect(names(dialog)).toHaveText(AGENT_NAMES.filter((each) => each !== 'priya'))
    await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
    await expect(mainButton(dialog)).toBeDisabled()
    // The dialog stays, who has the chat now said behind it.
    await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'priya'))
    await expect(rowOf(page, 603).locator('.wb-badge')).toHaveText(IN_EN.t_who.replace('{name}', 'priya'))
  })

  for (const { name, reply, role } of [
    { name: 'a 503', reply: UNREACHABLE, role: 'agent' },
    { name: 'no network', reply: OFFLINE, role: 'agent' },
    { name: '403 supervisor_only', reply: refused(403, 'supervisor_only'), role: 'supervisor' },
    { name: 'another 409', reply: refused(409, 'round_over', mineDue(603)), role: 'agent' },
    { name: 'a 200 that is not JSON', reply: { status: 200, text: '<!doctype html>' } as Reply, role: 'agent' },
    { name: 'a 200 with no summary field', reply: { status: 200, body: {} } as Reply, role: 'agent' },
    { name: 'no answer in 15 seconds', reply: null, role: 'agent' },
  ] as const) {
    test(`${name}: not_moved in red in the dialog, the chat read again, and the same choice sent again when pressed`, async ({
      page,
      backend,
    }) => {
      const supervisor = role === 'supervisor'
      const verb: Verb = supervisor ? 'assign' : 'transfer'
      backend.on('GET', SESSION, () => signedInAs(role))
      backend.on('POST', movePath(603, verb), () => reply ?? held().reply)
      const { dialog } = await openMove(page, backend, mineDue(603), { supervisor, words: HALF })
      await pickOf(dialog, 'alex').click()
      await mainButton(dialog).click()
      if (reply === null) {
        await page.clock.runFor(ANSWER_WAIT - 100)
        await settle()
        await expect(mainButton(dialog)).toBeDisabled()
        await expect(dialog.getByRole('alert')).toHaveCount(0)
        await page.clock.runFor(100)
      }
      const alert = dialog.getByRole('alert')
      await expect(alert).toHaveText(AS_EN.not_moved)
      await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
      await expect(pickOf(dialog, 'alex').getByRole('radio')).toBeChecked()
      await expect(mainButton(dialog)).toBeEnabled()
      await expect(mainButton(dialog)).toHaveText(supervisor ? AS_EN.assign : AS_EN.transfer)
      await expect.poll(() => chatReads(backend, 603).at(-1)).toEqual({ background: '1' })
      await expect(replyBox(page)).toHaveValue(HALF)

      const again = held()
      backend.on('POST', movePath(603, verb), () => again.reply)
      await mainButton(dialog).click()
      await expect(alert).toHaveCount(0)
      again.release(claimed(takenBy(mineDue(603), ALEX)))
      await expect(dialog).toHaveCount(0)
      expect(moves(backend, 603, verb).map((each) => each.body)).toEqual([{ account_id: 8 }, { account_id: 8 }])
    })
  }

  test('403 csrf_failed, the same person: not_moved, and pressed again it goes with the new token', async ({ page, backend }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => reading)
    backend.on('POST', movePath(603, 'transfer'), () => claimed(takenBy(mineDue(603), ALEX)))
    const { dialog } = await openMove(page, backend, mineDue(603))
    await pickOf(dialog, 'alex').click()

    reading = sessionWith({ csrf_token: NEW_TOKEN })
    backend.csrfToken = NEW_TOKEN
    await mainButton(dialog).click()
    await expect(dialog.getByRole('alert')).toHaveText(AS_EN.not_moved)
    await settle()
    expect(moves(backend, 603, 'transfer')).toHaveLength(1)

    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    expect(moves(backend, 603, 'transfer').map((call) => call.headers['x-csrf-token'])).toEqual([
      WORKBENCH_SESSION.csrf_token,
      NEW_TOKEN,
    ])
  })

  // -- no longer one's own ----------------------------------------------------------------------

  const LATE = workbenchEvent(41, { created_at: DUE_AT })
  const QUEUED_AGAIN: Partial<WorkbenchSummary> = {
    assignee: null,
    assigned_at: null,
    reply_due_at: null,
    queued_at: DUE_AT,
    updated_at: DUE_AT,
  }

  test('409 not_holder, someone else’s, words written: the dialog closes, moved_off, the box read-only with the words', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(603)
    const alexHas = { ...takenBy(summary, ALEX), updated_at: workbenchMoment('14:59') }
    backend.on('POST', movePath(603, 'transfer'), () => refused(409, 'not_holder', alexHas))
    const { dialog } = await openMove(page, backend, summary, { words: HALF })
    await pickOf(dialog, 'priya').click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    await expect(alertOf(page)).toHaveText(AS_EN.moved_off.replace('{name}', 'alex'))
    await expect(alertOf(page)).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
    await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
    await expect(rowOf(page, 603).locator('.wb-badge')).toHaveText(IN_EN.t_who.replace('{name}', 'alex'))
    await expect(replyBox(page)).toHaveValue(HALF)
    await expect(replyBox(page)).toHaveAttribute('readonly', '')
    await expect(copyButton(page)).toBeVisible()
  })

  test('409 not_holder, someone else’s, nothing written: the dialog closes, and others', async ({ page, backend }) => {
    const summary = mineDue(603)
    const alexHas = { ...takenBy(summary, ALEX), updated_at: workbenchMoment('14:59') }
    backend.on('POST', movePath(603, 'transfer'), () => refused(409, 'not_holder', alexHas))
    const { dialog } = await openMove(page, backend, summary)
    await pickOf(dialog, 'priya').click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    await expect(notes(page)).toHaveText([OTHERS])
    await expect(alertOf(page)).toHaveCount(0)
    await expect(replyBox(page)).toHaveCount(0)
  })

  test('409 not_holder, taken back to the queue for want of a reply, words written: the dialog closes, and timed_out', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(603)
    const now = { ...summary, ...QUEUED_AGAIN }
    backend.on('POST', movePath(603, 'transfer'), () => refused(409, 'not_holder', now))
    const { dialog, detail } = await openMove(page, backend, summary, { words: HALF })
    detail.now = detailOf(now, [LATE])
    await pickOf(dialog, 'alex').click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    await expect(alertOf(page)).toHaveText(AS_EN.timed_out)
    await expect(alertOf(page)).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
    expect(backgroundReads(backend, 603)).toBeGreaterThan(0)
    await expect(replyBox(page)).toHaveValue(HALF)
    await expect(replyBox(page)).toBeEnabled()
    await expect(takeButton(page)).toBeEnabled()
  })

  test('409 not_holder with no summary: the dialog closes, not_moved above the box, and the chat read again', async ({
    page,
    backend,
  }) => {
    backend.on('POST', movePath(603, 'transfer'), () => refused(409, 'not_holder'))
    const { dialog } = await openMove(page, backend, mineDue(603), { words: HALF })
    await pickOf(dialog, 'alex').click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    await expect(alertOf(page)).toHaveText(AS_EN.not_moved)
    await expect(alertOf(page)).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
    await expect.poll(() => chatReads(backend, 603).at(-1)).toEqual({ background: '1' })
    await expect(replyBox(page)).toHaveValue(HALF)
  })

  test('a 404: the dialog closes, the chat is no longer to be seen, and its row leaves the list', async ({ page, backend }) => {
    backend.on('POST', movePath(603, 'transfer'), () => ({ status: 404, body: { detail: 'not_found' } }))
    const { dialog } = await openMove(page, backend, mineDue(603))
    await pickOf(dialog, 'alex').click()
    await mainButton(dialog).click()
    await expect(page.getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    await expect(dialog).toHaveCount(0)
    await expect(rowOf(page, 603)).toHaveCount(0)
  })

  test('a 401 goes to the sign-in, told the session has ended', async ({ page, backend }) => {
    backend.on('POST', movePath(603, 'transfer'), () => SIGNED_OUT)
    const { dialog } = await openMove(page, backend, mineDue(603))
    await pickOf(dialog, 'alex').click()
    await mainButton(dialog).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(EN.expired)
  })

  // -- closing ------------------------------------------------------------------------------

  test('Esc, Cancel and the close button close it, the focus kept in it meanwhile and back on Transfer after', async ({
    page,
    backend,
  }) => {
    const { dialog } = await openMove(page, backend, mineDue(603))
    await expect(names(dialog)).toHaveText(AGENT_NAMES)
    expect(await dialog.evaluate((element) => element.matches(':modal'))).toBe(true)
    for (let press = 0; press < 3; press += 1) {
      await page.keyboard.press('Tab')
      expect(await page.evaluate(() => document.activeElement?.closest('dialog') !== null)).toBe(true)
    }
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(moveButton(page)).toBeFocused()

    await moveButton(page).click()
    await pickOf(dialog, 'alex').click()
    await dialog.getByRole('button', { name: EN.cancel, exact: true }).click()
    await expect(dialog).toHaveCount(0)
    await expect(moveButton(page)).toBeFocused()

    await moveButton(page).click()
    await dialog.locator('.wb-sheet-head').getByRole('button', { name: IN_EN.close, exact: true }).click()
    await expect(dialog).toHaveCount(0)
    await expect(moveButton(page)).toBeFocused()
    // Opened again, nothing chosen.
    await moveButton(page).click()
    await expect(names(dialog)).toHaveText(AGENT_NAMES)
    await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
    expect(teamReads(backend)).toBe(4)
    expect(paths(backend).filter((each) => each.startsWith('POST'))).toEqual([])
    await nothingKept(page)
  })

  test('who has it changing while the dialog is open leaves it open, the list without them, and the backend judging', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(603)
    const priyaHas = { ...takenBy(summary, PRIYA), updated_at: workbenchMoment('14:59') }
    backend.on('POST', movePath(603, 'transfer'), () => refused(409, 'not_holder', priyaHas))
    const { dialog, detail } = await openMove(page, backend, summary)
    detail.now = detailOf(priyaHas)
    answer.now = giving(priyaHas)
    await nextAsk(page, backend)
    answer.now = team('online')
    await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'priya'))
    await expect(dialog).toBeVisible()
    await expect(names(dialog)).toHaveText(AGENT_NAMES.filter((each) => each !== 'priya'))
    await pickOf(dialog, 'alex').click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    expect(moves(backend, 603, 'transfer')).toHaveLength(1)
    await expect(notes(page)).toHaveText([IN_EN.others.replaceAll('{name}', 'priya')])
  })

  // -- to a group (CHAT-TASK-117) ------------------------------------------------------------

  const FRONT_DESK = { id: 4, name: 'Front desk' }
  // A group with no name given is not listed: it could not be told from another.
  const QUEUES: WorkbenchNamed[] = [BOOKINGS, BILLING, EVENTS, FRONT_DESK, { id: 9, name: null }]
  const QUEUE_NAMES = ['Bookings', 'Billing', 'Events', 'Front desk']
  const IN_BILLING: Partial<WorkbenchSummary> = {
    assignee: null,
    assigned_at: null,
    reply_due_at: null,
    group: BILLING,
    queued_at: NOW,
    updated_at: NOW,
  }

  /** The list giving `groups` and `rows`, the first opened, words in its box when given, and the dialog opened on groups. */
  async function openQueues(
    page: Page,
    backend: FakeBackend,
    rows: WorkbenchSummary[],
    { supervisor = false, words = '', groups = QUEUES }: { supervisor?: boolean; words?: string; groups?: WorkbenchNamed[] } = {},
  ) {
    const [first] = rows
    backend.on('GET', CONVERSATIONS, () => list({ conversations: rows, groups }))
    for (const each of rows) backend.on('GET', chatPath(each.id), () => detailOf(each))
    await page.goto('/workbench')
    await rowOf(page, first.id).click()
    await expect(page.locator('.wb-chat-heads h1')).toHaveText(`+60100000${first.id}`)
    if (words !== '') await replyBox(page).fill(words)
    await moveButton(page, supervisor).click()
    const dialog = moveDialog(page, supervisor)
    await expect(dialog).toBeVisible()
    await expect(dialog.locator('[aria-busy="true"]')).toHaveCount(0)
    await tabOf(dialog, AS_EN.groups).click()
    return dialog
  }

  test('two tabs, people first each time; changing tab clears the choice and what was refused; tabs and choices by keyboard', async ({
    page,
    backend,
  }) => {
    backend.on('POST', movePath(603, 'transfer'), () => UNREACHABLE)
    const { dialog } = await openMove(page, backend, mineDue(603))
    const people = tabOf(dialog, AS_EN.people)
    const queues = tabOf(dialog, AS_EN.groups)
    await expect(people).toHaveAttribute('aria-pressed', 'true')
    await pickOf(dialog, 'alex').click()
    await mainButton(dialog).click()
    await expect(dialog.getByRole('alert')).toHaveText(AS_EN.not_moved)

    await queues.click()
    await expect(queues).toHaveAttribute('aria-pressed', 'true')
    await expect(people).toHaveAttribute('aria-pressed', 'false')
    await expect(dialog.getByRole('alert')).toHaveCount(0)
    await expect(names(dialog)).toHaveText(['Bookings', 'Billing'])
    await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
    await expect(dialog.getByRole('status')).toHaveCount(0)
    await expect(mainButton(dialog)).toBeDisabled()
    await pickOf(dialog, 'Billing').click()
    await expect(mainButton(dialog)).toBeEnabled()

    // Back by keyboard: nothing chosen there either.
    await people.focus()
    await page.keyboard.press('Enter')
    await expect(people).toHaveAttribute('aria-pressed', 'true')
    await expect(names(dialog)).toHaveText(AGENT_NAMES)
    await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
    await expect(mainButton(dialog)).toBeDisabled()
    await dialog.getByRole('radio').first().focus()
    await page.keyboard.press('Space')
    await expect(pickOf(dialog, 'alex').getByRole('radio')).toBeChecked()
    await queues.focus()
    await page.keyboard.press('Space')
    await expect(queues).toHaveAttribute('aria-pressed', 'true')
    await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
    await dialog.getByRole('radio').first().focus()
    await page.keyboard.press('Space')
    await expect(pickOf(dialog, 'Bookings').getByRole('radio')).toBeChecked()
    await page.keyboard.press('ArrowDown')
    await expect(pickOf(dialog, 'Billing').getByRole('radio')).toBeChecked()
    await expect(dialog.getByRole('status')).toHaveText(AS_EN.to_queue.replace('{group}', 'Billing'))
    await expect(mainButton(dialog)).toBeEnabled()

    // Closed and opened again: on people, nothing chosen.
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await moveButton(page).click()
    await expect(people).toHaveAttribute('aria-pressed', 'true')
    await expect(names(dialog)).toHaveText(AGENT_NAMES)
    await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
    expect(moves(backend, 603, 'transfer')).toHaveLength(1)
  })

  test('each group with how many of the whole team are online in it, the one signed in included; none online, and none in it, g_off; in either language', async ({
    page,
    backend,
  }) => {
    const dialog = await openQueues(page, backend, [mineDue(603)])
    await expect(names(dialog)).toHaveText(QUEUE_NAMES)
    await expect(dialog.locator('.wb-pick-is')).toHaveText([
      AS_EN.g_on.replace('{n}', '2'),
      AS_EN.g_on.replace('{n}', '1'),
      AS_EN.g_off,
      AS_EN.g_off,
    ])
    await expect(pickOf(dialog, 'Bookings').locator('.wb-presence-dot')).toHaveCSS('background-color', rgb(LIGHT['--wb-passed']))
    await expect(pickOf(dialog, 'Events').locator('.wb-presence-dot')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
    await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
    await expect(mainButton(dialog)).toBeDisabled()
    await expect(mainButton(dialog)).toHaveText(AS_EN.transfer)

    // Online themselves, in Bookings and Events: counted there, though not listed among people.
    const me = member(7, USERNAME, { in_hand: 3, groups: [BOOKINGS, EVENTS] })
    backend.on('GET', TEAM, () => teamOf([me, ...MEMBERS.slice(1)]))
    await dialog.getByRole('button', { name: EN.cancel, exact: true }).click()
    await page.getByRole('button', { name: '中文', exact: true }).click()
    await moveButton(page, false, true).click()
    const zh = moveDialog(page, false, true)
    await expect(zh.locator('.wb-tabs button')).toHaveText([AS_ZH.people, AS_ZH.groups])
    await expect(tabOf(zh, AS_ZH.people)).toHaveAttribute('aria-pressed', 'true')
    await expect(names(zh)).toHaveText(AGENT_NAMES)
    await tabOf(zh, AS_ZH.groups).click()
    await expect(names(zh)).toHaveText(QUEUE_NAMES)
    await expect(zh.locator('.wb-pick-is')).toHaveText([
      AS_ZH.g_on.replace('{n}', '3'),
      AS_ZH.g_on.replace('{n}', '1'),
      AS_ZH.g_on.replace('{n}', '1'),
      AS_ZH.g_off,
    ])
    await pickOf(zh, 'Front desk').click()
    await expect(zh.getByRole('status')).toHaveText(AS_ZH.to_queue.replace('{group}', 'Front desk'))
    await expect(mainButton(zh)).toHaveText(AS_ZH.transfer)
  })

  test('the chat’s own group is not listed while nobody has it, and is while someone does, to put it back in that queue', async ({
    page,
    backend,
  }) => {
    backend.on('GET', SESSION, () => signedInAs('supervisor'))
    const waiting = queued(602, '14:16')
    const alexHas = workbenchSummary(604, { state: 'human', assignee: ALEX, group: BOOKINGS, assigning: true })
    const dialog = await openQueues(page, backend, [waiting, alexHas], { supervisor: true })
    await expect(names(dialog)).toHaveText(QUEUE_NAMES.filter((each) => each !== 'Bookings'))
    await dialog.getByRole('button', { name: EN.cancel, exact: true }).click()
    await expect(dialog).toHaveCount(0)

    await rowOf(page, 604).click()
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000604')
    await moveButton(page, true).click()
    await tabOf(dialog, AS_EN.groups).click()
    await expect(names(dialog)).toHaveText(QUEUE_NAMES)
    await pickOf(dialog, 'Bookings').click()
    await expect(dialog.getByRole('status')).toHaveText(AS_EN.to_queue.replace('{group}', 'Bookings'))
    await expect(mainButton(dialog)).toBeEnabled()
  })

  test('a group chosen: to_queue under the list; to_queue_phone, yellow, once someone replied from the phone', async ({
    page,
    backend,
  }) => {
    const phoned = mineDue(606, { phone_touched: true, reply_due_at: null })
    const dialog = await openQueues(page, backend, [mineDue(603), phoned])
    await pickOf(dialog, 'Billing').click()
    const note = dialog.getByRole('status')
    await expect(note).toHaveText(AS_EN.to_queue.replace('{group}', 'Billing'))
    await expect(note).toHaveCSS('color', rgb(LIGHT['--wb-dim']))
    const list = (await dialog.locator('fieldset.wb-picks').boundingBox())!
    expect((await note.boundingBox())!.y).toBeGreaterThanOrEqual(list.y + list.height)
    await expect(mainButton(dialog)).toBeEnabled()
    await dialog.getByRole('button', { name: EN.cancel, exact: true }).click()
    await expect(dialog).toHaveCount(0)

    await rowOf(page, 606).click()
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000606')
    await moveButton(page).click()
    await tabOf(dialog, AS_EN.groups).click()
    await pickOf(dialog, 'Events').click()
    await expect(note).toHaveText(AS_EN.to_queue_phone.replace('{group}', 'Events'))
    await expect(note).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
    await expect(mainButton(dialog)).toBeEnabled()
    expect(paths(backend).filter((each) => each.startsWith('POST'))).toEqual([])
  })

  test('the team not read: both tabs say team_bad, with a retry; read, the groups are listed', async ({ page, backend }) => {
    let reading: Reply = UNREACHABLE
    backend.on('GET', TEAM, () => reading)
    const { dialog } = await openMove(page, backend, mineDue(603))
    const bad = dialog.getByRole('heading', { name: AS_EN.team_bad, exact: true })
    await expect(bad).toBeVisible()
    await tabOf(dialog, AS_EN.groups).click()
    await expect(bad).toBeVisible()
    await expect(dialog.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(picks(dialog)).toHaveCount(0)
    await expect(mainButton(dialog)).toBeDisabled()
    reading = teamOf()
    await dialog.getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(names(dialog)).toHaveText(['Bookings', 'Billing'])
    await expect(tabOf(dialog, AS_EN.groups)).toHaveAttribute('aria-pressed', 'true')
    await expect(bad).toHaveCount(0)
  })

  const OUTCOMES: {
    name: string
    supervisor: boolean
    summary: WorkbenchSummary
    after: WorkbenchSummary
    said: { text: string; tone: string } | null
    readOnly: boolean
    head: string
  }[] = [
    {
      name: 'into the queue: moved_q, green, and the words still the one signed in’s to send',
      supervisor: false,
      summary: mineDue(603),
      after: { ...mineDue(603), ...IN_BILLING },
      said: { text: AS_EN.moved_q.replace('{group}', 'Billing'), tone: '--wb-ok-bg' },
      readOnly: false,
      head: AS_EN.s_queue.replace('{group}', 'Billing').replace('{time}', '3:00 pm'),
    },
    {
      name: 'given there and then to someone free: moved, green, the words read-only',
      supervisor: false,
      summary: mineDue(603),
      after: { ...takenBy(mineDue(603), ALEX), group: BILLING },
      said: { text: AS_EN.moved.replace('{name}', 'alex'), tone: '--wb-ok-bg' },
      readOnly: true,
      head: IN_EN.s_who.replace('{name}', 'alex'),
    },
    {
      name: 'a supervisor’s, given there and then to themselves: nothing said, and they write on',
      supervisor: true,
      summary: queued(602, '14:16'),
      after: { ...takenBy(queued(602, '14:16')), group: BILLING },
      said: null,
      readOnly: false,
      head: 'Reply by 3:10 pm to keep this chat',
    },
    {
      name: 'replied to from the phone, so held there: to_queue_phone, yellow',
      supervisor: false,
      summary: mineDue(603, { phone_touched: true, reply_due_at: null }),
      after: { ...mineDue(603, { phone_touched: true }), ...IN_BILLING, queued_at: null },
      said: { text: AS_EN.to_queue_phone.replace('{group}', 'Billing'), tone: '--wb-warn-bg' },
      readOnly: false,
      head: IN_EN.s_wait.replaceAll('{time}', '2:16 pm'),
    },
  ]

  for (const each of OUTCOMES) {
    test(`to a group, group_id alone to transfer, sent once; ${each.name}`, async ({ page, backend }) => {
      backend.on('GET', SESSION, () => signedInAs(each.supervisor ? 'supervisor' : 'agent'))
      const { id } = each.summary
      const post = held()
      backend.on('POST', movePath(id, 'transfer'), () => post.reply)
      const dialog = await openQueues(page, backend, [each.summary], { supervisor: each.supervisor, words: HALF })
      await pickOf(dialog, 'Billing').click()
      await mainButton(dialog).dblclick()
      await expect(mainButton(dialog)).toHaveText(each.supervisor ? AS_EN.assigning : AS_EN.moving)
      await expect(mainButton(dialog)).toBeDisabled()
      await expect(tabOf(dialog, AS_EN.people)).toBeDisabled()
      await settle()
      await expect(dialog).toBeVisible()
      const calls = moves(backend, id, 'transfer')
      expect(calls).toHaveLength(1)
      expect(calls[0].body).toEqual({ group_id: BILLING.id })
      expect(calls[0].headers['content-type']).toBe('application/json')
      expect(calls[0].headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
      expect(moves(backend, id, 'assign')).toHaveLength(0)

      post.release(claimed(each.after))
      await expect(dialog).toHaveCount(0)
      await expect(header(page)).toHaveText(each.head)
      const notice = composer(page).locator('.wb-notice')
      if (each.said === null) {
        await expect(notice).toHaveCount(0)
      } else {
        await expect(notice).toHaveText(each.said.text)
        await expect(notice).toHaveCSS('background-color', rgb(LIGHT[each.said.tone]))
      }
      await expect(replyBox(page)).toHaveValue(HALF)
      if (each.readOnly) {
        await expect(replyBox(page)).toHaveAttribute('readonly', '')
        await expect(sendButton(page)).toHaveCount(0)
      } else {
        await expect(replyBox(page)).not.toHaveAttribute('readonly')
        await expect(sendButton(page)).toBeEnabled()
      }
    })
  }

  test('to a group, a 200 with no summary: moved_q, and taken as nobody’s in that queue until the changes give it', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(603)
    backend.on('POST', movePath(603, 'transfer'), () => claimed(null))
    const dialog = await openQueues(page, backend, [summary], { words: HALF })
    await pickOf(dialog, 'Billing').click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    const said = composer(page).getByRole('status')
    await expect(said).toHaveText(AS_EN.moved_q.replace('{group}', 'Billing'))
    await expect(header(page)).toHaveText(AS_EN.s_queue.replace('{group}', 'Billing').replace('{time}', '2:20 pm'))
    await expect(replyBox(page)).toHaveValue(HALF)
    await expect(sendButton(page)).toBeEnabled()

    answer.now = giving({ ...summary, ...IN_BILLING })
    await nextAsk(page, backend)
    await expect(header(page)).toHaveText(AS_EN.s_queue.replace('{group}', 'Billing').replace('{time}', '3:00 pm'))
    await expect(said).toHaveText(AS_EN.moved_q.replace('{group}', 'Billing'))
  })

  test('to a group, 404 group_not_found: not_moved in red, the group no longer listed and the choice cleared; another then goes', async ({
    page,
    backend,
  }) => {
    backend.on('POST', movePath(603, 'transfer'), (request) => {
      const { group_id: to } = request.postDataJSON() as { group_id: number }
      if (to === BILLING.id) return refused(404, 'group_not_found', mineDue(603))
      return claimed({ ...mineDue(603), ...IN_BILLING, group: EVENTS })
    })
    const dialog = await openQueues(page, backend, [mineDue(603)], { words: HALF })
    await pickOf(dialog, 'Billing').click()
    await mainButton(dialog).click()
    const alert = dialog.getByRole('alert')
    await expect(alert).toHaveText(AS_EN.not_moved)
    await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
    await expect(names(dialog)).toHaveText(['Bookings', 'Events', 'Front desk'])
    expect((await alert.boundingBox())!.y).toBeLessThan((await picks(dialog).first().boundingBox())!.y)
    await expect(dialog.getByRole('radio', { checked: true })).toHaveCount(0)
    await expect(dialog.getByRole('status')).toHaveCount(0)
    await expect(mainButton(dialog)).toBeDisabled()
    await expect(header(page)).toHaveText('Reply by 2:58 pm to keep this chat')
    await expect(replyBox(page)).toHaveValue(HALF)

    await pickOf(dialog, 'Events').click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    await expect(composer(page).getByRole('status')).toHaveText(AS_EN.moved_q.replace('{group}', 'Events'))
    expect(moves(backend, 603, 'transfer').map((call) => call.body)).toEqual([{ group_id: 2 }, { group_id: 3 }])
  })

  for (const { name, reply } of [
    { name: '409 already_in_group', reply: refused(409, 'already_in_group', mineDue(603)) },
    { name: 'a 503', reply: UNREACHABLE },
    { name: 'no network', reply: OFFLINE },
  ]) {
    test(`to a group, ${name}: not_moved in red in the dialog, the chat read again, and the same group sent again when pressed`, async ({
      page,
      backend,
    }) => {
      backend.on('POST', movePath(603, 'transfer'), () => reply)
      const dialog = await openQueues(page, backend, [mineDue(603)], { words: HALF })
      await pickOf(dialog, 'Billing').click()
      await mainButton(dialog).click()
      const alert = dialog.getByRole('alert')
      await expect(alert).toHaveText(AS_EN.not_moved)
      await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
      await expect(names(dialog)).toHaveText(QUEUE_NAMES)
      await expect(pickOf(dialog, 'Billing').getByRole('radio')).toBeChecked()
      await expect(mainButton(dialog)).toBeEnabled()
      await expect(mainButton(dialog)).toHaveText(AS_EN.transfer)
      await expect.poll(() => chatReads(backend, 603).at(-1)).toEqual({ background: '1' })
      await expect(replyBox(page)).toHaveValue(HALF)

      backend.on('POST', movePath(603, 'transfer'), () => claimed({ ...mineDue(603), ...IN_BILLING }))
      await mainButton(dialog).click()
      await expect(dialog).toHaveCount(0)
      await expect(composer(page).getByRole('status')).toHaveText(AS_EN.moved_q.replace('{group}', 'Billing'))
      expect(moves(backend, 603, 'transfer').map((call) => call.body)).toEqual([{ group_id: 2 }, { group_id: 2 }])
    })
  }

  test('to a group, 409 not_holder, someone else’s, words written: the dialog closes, moved_off, the words kept', async ({
    page,
    backend,
  }) => {
    const alexHas = { ...takenBy(mineDue(603), ALEX), updated_at: workbenchMoment('14:59') }
    backend.on('POST', movePath(603, 'transfer'), () => refused(409, 'not_holder', alexHas))
    const dialog = await openQueues(page, backend, [mineDue(603)], { words: HALF })
    await pickOf(dialog, 'Billing').click()
    await mainButton(dialog).click()
    await expect(dialog).toHaveCount(0)
    await expect(alertOf(page)).toHaveText(AS_EN.moved_off.replace('{name}', 'alex'))
    await expect(header(page)).toHaveText(IN_EN.s_who.replace('{name}', 'alex'))
    await expect(replyBox(page)).toHaveValue(HALF)
    await expect(replyBox(page)).toHaveAttribute('readonly', '')
  })

  // -- on a phone -----------------------------------------------------------------------------

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    const LONG_NAME = 'a-colleague-whose-username-goes-on-and-on-and-on-and-on'
    const LONG_GROUP = { id: 5, name: 'Corporate events and large group bookings' }

    function back(page: Page, zh = false) {
      return page.getByRole('button', { name: (zh ? IN_ZH : IN_EN).back, exact: true })
    }

    /** The words of each are on one line, and the box within the screen. */
    async function oneLine(buttons: Locator) {
      for (const each of await buttons.all()) {
        const rect = (await each.boundingBox())!
        expect(rect.x).toBeGreaterThanOrEqual(0)
        expect(rect.x + rect.width).toBeLessThanOrEqual(375)
        const single = await each.evaluate((element) => {
          const range = document.createRange()
          range.selectNodeContents(element)
          const tops = new Set([...range.getClientRects()].map((one) => Math.round(one.top)))
          return tops.size <= 1 && element.scrollWidth <= element.clientWidth
        })
        expect(single).toBe(true)
      }
    }

    /** Nothing in the dialog scrolls sideways, the page neither, and its buttons are each on one line. */
    async function fitsDialog(page: Page, dialog: Locator) {
      const over = await page.evaluate(() =>
        [document.documentElement, ...document.querySelectorAll('dialog, dialog .wb-sheet, .wb-picks, .wb-pick, .wb-ends')].map(
          (each) => each.scrollWidth - each.clientWidth,
        ),
      )
      expect(over.length).toBeGreaterThan(3)
      expect(over.every((each) => each <= 0)).toBe(true)
      await oneLine(dialog.getByRole('button'))
    }

    /** Against the bottom edge. */
    async function atBottom(sheet: Locator) {
      const box = (await sheet.locator('.wb-sheet').boundingBox())!
      expect(Math.abs(box.y + box.height - 812)).toBeLessThan(1.5)
    }

    test('with Transfer or Assign, it and Hand back are in More actions; without, Hand back is as it was', async ({
      page,
      backend,
    }) => {
      const cases = moveCases()
      for (const role of ['agent', 'supervisor'] as const) {
        backend.on('GET', SESSION, () => signedInAs(role))
        await shownWith(page, backend, cases.map((each) => each.summary))
        for (const each of cases) {
          await rowOf(page, each.summary.id).click()
          await expect(page.locator('.wb-chat-heads h1')).toHaveText(`+60100000${each.summary.id}`)
          const said = each[role]
          if (said.includes(AS_EN.transfer) || said.includes(AS_EN.assign)) {
            await expect(headButtons(page)).toHaveCount(0)
            await actsButton(page).click()
            const sheet = actsSheet(page)
            await expect(sheet.locator('.wb-sheet-title')).toHaveText(`+60100000${each.summary.id}`)
            await expect(sheet.locator('.wb-secondary')).toHaveText(said)
            await atBottom(sheet)
            await page.keyboard.press('Escape')
            await expect(sheet).toHaveCount(0)
            await expect(actsButton(page)).toBeFocused()
          } else {
            await expect(actsButton(page)).toHaveCount(0)
            if (said.length === 0) await expect(headButtons(page)).toHaveCount(0)
            else await expect(headButtons(page)).toHaveText(said)
          }
          await back(page).click()
        }
      }
      expect(teamReads(backend)).toBe(0)
      expect(paths(backend).filter((each) => each.startsWith('POST'))).toEqual([])
    })

    test('Hand back from More actions works as in the header: once, Handing back meanwhile, the focus back on the button', async ({
      page,
      backend,
    }) => {
      const summary = mineDue(603)
      const handed = held()
      backend.on('POST', `${chatPath(603)}/handback`, () => handed.reply)
      await openChat(page, backend, summary)
      await actsButton(page).click()
      await actsSheet(page).getByRole('button', { name: IN_EN.handback, exact: true }).click()
      await expect(actsSheet(page)).toHaveCount(0)
      await expect(actsButton(page)).toBeFocused()

      await actsButton(page).click()
      const handing = actsSheet(page).getByRole('button', { name: IN_EN.handing, exact: true })
      await expect(handing).toBeDisabled()
      await handing.click({ force: true })
      await expect(actsSheet(page)).toBeVisible()
      await actsSheet(page).getByRole('button', { name: IN_EN.close, exact: true }).click()
      await expect(actsButton(page)).toBeFocused()
      await settle()
      expect(paths(backend).filter((each) => each.startsWith('POST'))).toEqual([`POST ${chatPath(603)}/handback`])

      const withAi = { ...summary, state: 'ai', assignee: null, assigned_at: null, reply_due_at: null, updated_at: NOW }
      handed.release(claimed(withAi))
      await expect(header(page)).toHaveText(IN_EN.s_ai)
      await expect(alertOf(page)).toHaveText(IN_EN.given)
      await expect(actsButton(page)).toHaveCount(0)
      await expect(headButtons(page)).toHaveCount(0)
    })

    test('Transfer from More actions: the dialog against the bottom edge, fitting across in either language with long names, the focus back on More actions', async ({
      page,
      backend,
    }) => {
      const long = member(15, LONG_NAME, { presence: 'away', platform_staff: true, groups: [LONG_GROUP, BOOKINGS] })
      backend.on('GET', TEAM, () => teamOf([...MEMBERS, long]))
      await openChat(page, backend, mineDue(603))
      await actsButton(page).click()
      await actsSheet(page).getByRole('button', { name: AS_EN.transfer, exact: true }).click()
      const dialog = moveDialog(page)
      await expect(names(dialog)).toHaveText([...AGENT_NAMES, LONG_NAME])
      await expect(actsSheet(page)).toHaveCount(0)
      await atBottom(dialog)
      await fitsDialog(page, dialog)
      await pickOf(dialog, LONG_NAME).click()
      await expect(dialog.getByRole('status')).toHaveText(AS_EN.away_warn.replace('{name}', LONG_NAME))
      await fitsDialog(page, dialog)
      await dialog.getByRole('button', { name: EN.cancel, exact: true }).click()
      await expect(dialog).toHaveCount(0)
      await expect(actsButton(page)).toBeFocused()
      expect(await page.locator('.wb-chat-head').evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)

      // In Chinese.
      await back(page).click()
      await page.getByRole('button', { name: `${IN_EN.account}: ${USERNAME}`, exact: true }).click()
      await page.getByRole('dialog', { name: IN_EN.account }).getByRole('button', { name: '中文', exact: true }).click()
      await page.getByRole('dialog', { name: IN_ZH.account }).getByRole('button', { name: IN_ZH.close, exact: true }).click()
      await rowOf(page, 603).click()
      await actsButton(page, true).click()
      const sheet = actsSheet(page, true)
      await expect(sheet.locator('.wb-secondary')).toHaveText([AS_ZH.transfer, IN_ZH.handback])
      await oneLine(sheet.getByRole('button'))
      await sheet.getByRole('button', { name: AS_ZH.transfer, exact: true }).click()
      const zh = moveDialog(page, false, true)
      await expect(names(zh)).toHaveText([...AGENT_NAMES, LONG_NAME])
      await fitsDialog(page, zh)
      await pickOf(zh, LONG_NAME).click()
      await expect(zh.getByRole('status')).toHaveText(AS_ZH.away_warn.replace('{name}', LONG_NAME))
      await expect(mainButton(zh)).toHaveText(AS_ZH.transfer)
      await fitsDialog(page, zh)
      await page.keyboard.press('Escape')
      await expect(zh).toHaveCount(0)
      await expect(actsButton(page, true)).toBeFocused()
    })

    test('to a group from More actions: the tabs, and a long group’s name with what is said of it, fit across in either language', async ({
      page,
      backend,
    }) => {
      const long = member(15, LONG_NAME, { presence: 'away', groups: [LONG_GROUP] })
      backend.on('GET', TEAM, () => teamOf([...MEMBERS, long]))
      const summary = mineDue(603, { phone_touched: true, reply_due_at: null })
      backend.on('GET', CONVERSATIONS, () => list({ conversations: [summary], groups: [BILLING, LONG_GROUP] }))
      backend.on('GET', chatPath(603), () => detailOf(summary))
      await page.goto('/workbench')
      await rowOf(page, 603).click()
      await actsButton(page).click()
      await actsSheet(page).getByRole('button', { name: AS_EN.transfer, exact: true }).click()
      const dialog = moveDialog(page)
      await expect(names(dialog)).toHaveText([...AGENT_NAMES, LONG_NAME])
      await expect(tabOf(dialog, AS_EN.people)).toHaveAttribute('aria-pressed', 'true')
      await atBottom(dialog)
      await fitsDialog(page, dialog)
      await tabOf(dialog, AS_EN.groups).click()
      await expect(names(dialog)).toHaveText(['Billing', LONG_GROUP.name])
      await expect(pickOf(dialog, LONG_GROUP.name).locator('.wb-pick-is')).toHaveText(AS_EN.g_off)
      await fitsDialog(page, dialog)
      await pickOf(dialog, LONG_GROUP.name).click()
      await expect(dialog.getByRole('status')).toHaveText(AS_EN.to_queue_phone.replace('{group}', LONG_GROUP.name))
      await atBottom(dialog)
      await fitsDialog(page, dialog)
      await page.keyboard.press('Escape')
      await expect(dialog).toHaveCount(0)
      await expect(actsButton(page)).toBeFocused()

      // In Chinese.
      await back(page).click()
      await page.getByRole('button', { name: `${IN_EN.account}: ${USERNAME}`, exact: true }).click()
      await page.getByRole('dialog', { name: IN_EN.account }).getByRole('button', { name: '中文', exact: true }).click()
      await page.getByRole('dialog', { name: IN_ZH.account }).getByRole('button', { name: IN_ZH.close, exact: true }).click()
      await rowOf(page, 603).click()
      await actsButton(page, true).click()
      await actsSheet(page, true).getByRole('button', { name: AS_ZH.transfer, exact: true }).click()
      const zh = moveDialog(page, false, true)
      await expect(names(zh)).toHaveText([...AGENT_NAMES, LONG_NAME])
      await fitsDialog(page, zh)
      await tabOf(zh, AS_ZH.groups).click()
      await expect(names(zh)).toHaveText(['Billing', LONG_GROUP.name])
      await expect(pickOf(zh, 'Billing').locator('.wb-pick-is')).toHaveText(AS_ZH.g_on.replace('{n}', '1'))
      await fitsDialog(page, zh)
      await pickOf(zh, LONG_GROUP.name).click()
      await expect(zh.getByRole('status')).toHaveText(AS_ZH.to_queue_phone.replace('{group}', LONG_GROUP.name))
      await expect(mainButton(zh)).toHaveText(AS_ZH.transfer)
      await fitsDialog(page, zh)
      await page.keyboard.press('Escape')
      await expect(zh).toHaveCount(0)
      await expect(actsButton(page, true)).toBeFocused()
    })
  })
})

// -- the assignment records (CHAT-TASK-118) ----------------------------------------

const LEAD = { id: 9, name: 'boss' }
const NAMELESS = { id: 13, name: null }

/** A record of round 1, by the system with no reason unless said, at `at`. */
function rec(id: number, at: string, kind: string, fields: Partial<WorkbenchEventAnswer> = {}): WorkbenchEventAnswer {
  return workbenchEvent(id, {
    kind,
    from_account: null,
    actor_kind: 'system',
    reason: null,
    created_at: at,
    ...fields,
  })
}

/** `n` minutes past 2:30 pm today. */
function past(n: number): string {
  return workbenchMoment(`14:${30 + n}`)
}

/** A record's line at `n` minutes past 2:30 pm, in either language. */
function says(n: number, en: string, zh: string): { en: string; zh: string } {
  return { en: `${en} · 2:${30 + n} pm`, zh: `${zh} · 下午 2:${30 + n}` }
}

function records(page: Page) {
  return page.locator('.wb-conversation .wb-event')
}

function threadOf(page: Page) {
  return page.locator('.wb-conversation .wb-thread')
}

/** The thread as it reads, top to bottom: `# day`, `= record`, `! reply not sent`, else a message's words. */
function threadOrder(page: Page): Promise<string[]> {
  return threadOf(page).evaluate((element) =>
    [...element.querySelectorAll('.wb-day, .wb-msg, .wb-event')].map((child) => {
      if (child.classList.contains('wb-day')) return `# ${child.textContent}`
      if (child.classList.contains('wb-event')) return `= ${child.textContent}`
      const words = child.querySelector('.wb-bubble')?.textContent ?? ''
      return child.classList.contains('wb-unsent') ? `! ${words}` : words
    }),
  )
}

function atTheBottom(page: Page): Promise<boolean> {
  return threadOf(page).evaluate((element) => Math.abs(element.scrollHeight - element.clientHeight - element.scrollTop) <= 1)
}

/** A first page of `summary` with `messages` and `events`. */
function pageOf(
  summary: WorkbenchSummary,
  messages: ReturnType<typeof workbenchMessage>[],
  events: WorkbenchEventAnswer[],
  fields: Record<string, unknown> = {},
): Reply {
  return { status: 200, body: { ...workbenchDetail(summary, messages), events, ...fields } }
}

async function inChinese(page: Page) {
  await page.getByRole('button', { name: '中文', exact: true }).click()
  await expect(replyBox(page, true)).toBeVisible()
}

// Each row of the README's table, in its order, with the names it fills in.
const TABLE: { row: string; events: WorkbenchEventAnswer[]; said: { en: string; zh: string }[] }[] = [
  {
    row: 'round_started by the system: e_ask; by anyone else, nothing',
    events: [rec(1, past(1), 'round_started'), rec(2, past(2), 'round_started', { actor_kind: 'agent', actor_account: ALEX })],
    said: [says(1, 'Customer asked for a person', '顾客要找真人')],
  },
  {
    row: 'menu_sent: e_menu',
    events: [rec(1, past(1), 'menu_sent')],
    said: [says(1, 'AI asked what it’s about', 'AI 问了是哪一类问题')],
  },
  {
    row: 'group_set: e_group, the group to_group; with no group, or one with no name, nothing',
    events: [
      rec(1, past(1), 'group_set', { to_group: BOOKINGS, reason: 'menu_choice' }),
      rec(2, past(2), 'group_set'),
      rec(3, past(3), 'group_set', { to_group: { id: 4, name: null } }),
    ],
    said: [says(1, 'Sorted into Bookings', '归到「Bookings」')],
  },
  {
    row: 'queued: e_queue; right after e_move_q of the same round and moment, not again; with no group’s name, nothing',
    events: [
      rec(1, past(1), 'queued', { to_group: BOOKINGS }),
      rec(2, past(2), 'transferred', { actor_kind: 'agent', actor_account: ALEX, from_account: ALEX, to_group: BILLING }),
      rec(3, past(2), 'queued', { to_group: BILLING }),
      // Its move not written, for want of a name: written.
      rec(4, past(3), 'transferred', { actor_kind: 'agent', actor_account: NAMELESS, to_group: BILLING }),
      rec(5, past(3), 'queued', { to_group: BILLING }),
      // Another round: written.
      rec(6, past(4), 'transferred', { actor_kind: 'agent', actor_account: ALEX, to_group: BOOKINGS }),
      rec(7, past(4), 'queued', { round_no: 2, to_group: BOOKINGS }),
      rec(8, past(5), 'queued', { to_group: { id: 4, name: null } }),
    ],
    said: [
      says(1, 'No one was free, so it joined the Bookings queue', '没有同事有空，进入「Bookings」排队'),
      says(2, 'alex moved this to the Billing queue', 'alex 转到了「Billing」'),
      says(3, 'No one was free, so it joined the Billing queue', '没有同事有空，进入「Billing」排队'),
      says(4, 'alex moved this to the Bookings queue', 'alex 转到了「Bookings」'),
      says(4, 'No one was free, so it joined the Bookings queue', '没有同事有空，进入「Bookings」排队'),
    ],
  },
  {
    row: 'assigned by auto: e_auto, to someone or to the one signed in; to nobody named, nothing',
    events: [
      rec(1, past(1), 'assigned', { actor_kind: 'auto', to_account: ALEX, reason: 'round_robin' }),
      rec(2, past(2), 'assigned', { actor_kind: 'auto', to_account: ME, reason: 'least_busy' }),
      rec(3, past(3), 'assigned', { actor_kind: 'auto' }),
      rec(4, past(4), 'assigned', { actor_kind: 'auto', to_account: NAMELESS }),
    ],
    said: [says(1, 'Assigned to alex', '分给了 alex'), says(2, 'Assigned to you', '分给了你')],
  },
  {
    row: 'assigned as a claim or a takeover: e_take, the one signed in opening the sentence; by nobody named, nothing',
    events: [
      rec(1, past(1), 'assigned', { actor_kind: 'agent', actor_account: ALEX, to_account: ALEX, reason: 'claim' }),
      rec(2, past(2), 'assigned', { actor_kind: 'agent', actor_account: ME, to_account: ME, reason: 'takeover' }),
      rec(3, past(3), 'assigned', { actor_kind: 'agent', to_account: ALEX, reason: 'claim' }),
    ],
    said: [says(1, 'alex took this chat', 'alex 接手了'), says(2, 'You took this chat', '你接手了')],
  },
  {
    row: 'assigned or transferred by a supervisor to themselves: e_take',
    events: [
      rec(1, past(1), 'assigned', { actor_kind: 'supervisor', actor_account: LEAD, to_account: LEAD }),
      rec(2, past(2), 'transferred', { actor_kind: 'supervisor', actor_account: ME, from_account: ALEX, to_account: ME }),
    ],
    said: [says(1, 'boss took this chat', 'boss 接手了'), says(2, 'You took this chat', '你接手了')],
  },
  {
    row: 'assigned otherwise: e_assign, the one signed in either side, an admin number; a name missing, nothing',
    events: [
      rec(1, past(1), 'assigned', { actor_kind: 'supervisor', actor_account: LEAD, to_account: ALEX }),
      rec(2, past(2), 'assigned', { actor_kind: 'supervisor', actor_account: LEAD, to_account: ME }),
      rec(3, past(3), 'assigned', { actor_kind: 'supervisor', actor_account: ME, to_account: ALEX }),
      rec(4, past(4), 'assigned', { actor_kind: 'admin_number', to_account: ALEX }),
      rec(5, past(5), 'assigned', { actor_kind: 'supervisor', actor_account: LEAD }),
      rec(6, past(6), 'assigned', { actor_kind: 'supervisor', to_account: ALEX, reason: 'not_known_yet' }),
    ],
    said: [
      says(1, 'boss assigned this to alex', 'boss 指定给 alex'),
      says(2, 'boss assigned this to you', 'boss 指定给你'),
      says(3, 'You assigned this to alex', '你指定给 alex'),
      says(4, 'An admin number assigned this to alex', '管理号码 指定给 alex'),
    ],
  },
  {
    row: 'transferred to a colleague: e_move, the one signed in either side; by nobody named, nothing',
    events: [
      rec(1, past(1), 'transferred', { actor_kind: 'agent', actor_account: ME, from_account: ME, to_account: ALEX }),
      rec(2, past(2), 'transferred', { actor_kind: 'agent', actor_account: ALEX, from_account: ALEX, to_account: ME }),
      rec(3, past(3), 'transferred', { actor_kind: 'agent', actor_account: NAMELESS, to_account: ALEX }),
    ],
    said: [says(1, 'You transferred this to alex', '你转给了 alex'), says(2, 'alex transferred this to you', 'alex 转给了你')],
  },
  {
    row: 'transferred to a group: e_move_q; a group with no name, nothing',
    events: [
      rec(1, past(1), 'transferred', { actor_kind: 'agent', actor_account: ALEX, to_group: BOOKINGS }),
      rec(2, past(2), 'transferred', { actor_kind: 'agent', actor_account: ME, to_group: BILLING }),
      rec(3, past(3), 'transferred', { actor_kind: 'agent', actor_account: ME, to_group: { id: 4, name: null } }),
    ],
    said: [
      says(1, 'alex moved this to the Bookings queue', 'alex 转到了「Bookings」'),
      says(2, 'You moved this to the Billing queue', '你转到了「Billing」'),
    ],
  },
  {
    row: 'reclaimed for want of a reply: e_late, whoever it was taken from; from nobody named, nothing',
    events: [
      rec(1, past(1), 'reclaimed', { actor_kind: 'timeout', from_account: ME, reason: 'reply_timeout' }),
      rec(2, past(2), 'reclaimed', { actor_kind: 'timeout', from_account: ALEX, reason: 'reply_timeout' }),
      rec(3, past(3), 'reclaimed', { actor_kind: 'timeout', reason: 'reply_timeout' }),
    ],
    said: [says(1, 'You didn’t reply in time', '你没有及时回复'), says(2, 'alex didn’t reply in time', 'alex 没有及时回复')],
  },
  {
    row: 'reclaimed otherwise, and unassigned: e_off; from nobody named, nothing',
    events: [
      rec(1, past(1), 'reclaimed', { actor_kind: 'timeout', from_account: ALEX, reason: 'idle_expired' }),
      rec(2, past(2), 'unassigned', { from_account: ME, reason: 'account_disabled' }),
      rec(3, past(3), 'unassigned', { reason: 'switch_off' }),
    ],
    said: [says(1, 'No longer assigned to alex', '不再归 alex'), says(2, 'No longer assigned to you', '不再归你')],
  },
  {
    row: 'round_ended, handed back, or by an admin number’s command: e_back; by nobody named, nothing',
    events: [
      rec(1, past(1), 'round_ended', { actor_kind: 'agent', actor_account: ME, reason: 'handback' }),
      rec(2, past(2), 'round_ended', { actor_kind: 'admin_number', reason: 'bot_command' }),
      rec(3, past(3), 'round_ended', { actor_kind: 'supervisor', actor_account: LEAD, reason: 'handback' }),
      rec(4, past(4), 'round_ended', { actor_kind: 'agent', reason: 'handback' }),
    ],
    said: [
      says(1, 'You handed this back to AI', '你交还给了 AI'),
      says(2, 'An admin number handed this back to AI', '管理号码 交还给了 AI'),
      says(3, 'boss handed this back to AI', 'boss 交还给了 AI'),
    ],
  },
  {
    row: 'round_ended otherwise, #bot from the phone included: e_end',
    events: [
      rec(1, past(1), 'round_ended', { reason: 'bot_command' }),
      rec(2, past(2), 'round_ended', { actor_kind: 'timeout', reason: 'idle_expired' }),
      rec(3, past(3), 'round_ended', { reason: 'a_reason_not_known_yet' }),
    ],
    said: [says(1, 'Back with AI', '回到 AI'), says(2, 'Back with AI', '回到 AI'), says(3, 'Back with AI', '回到 AI')],
  },
]

test.describe('the assignment records', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  let answer: { now: Reply | Promise<Reply> }

  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    answer = answering(backend, team('online'))
  })

  /** The summary kept changed at `at`, the chat read again with `detail.now`. */
  async function readAgain(page: Page, backend: FakeBackend, summary: WorkbenchSummary, at: string) {
    const reads = backgroundReads(backend, summary.id)
    answer.now = giving({ ...summary, updated_at: at })
    await nextAsk(page, backend)
    answer.now = team('online')
    await expect.poll(() => backgroundReads(backend, summary.id)).toBeGreaterThan(reads)
    await settle()
  }

  // -- what each says -----------------------------------------------------------------

  for (const { row, events, said } of TABLE) {
    test(`${row}, in either language`, async ({ page, backend }) => {
      const summary = mineDue(431)
      await openChat(page, backend, summary, { now: detailOf(summary, events) })
      await expect(records(page)).toHaveText(said.map((each) => each.en))
      await inChinese(page)
      await expect(records(page)).toHaveText(said.map((each) => each.zh))
    })
  }

  test('a round the phone began does not say the customer asked, one they asked for does; kinds not known are not shown, nor fail', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(432)
    const events = [
      rec(1, past(1), 'round_started'),
      rec(2, past(1), 'phone_reply'),
      rec(3, past(3), 'round_started', { round_no: 2 }),
      rec(4, past(4), 'phone_reply', { round_no: 2 }),
      rec(5, past(5), 'origin_changed', { round_no: 2 }),
      rec(6, past(6), 'a_kind_not_known_yet', { round_no: 2, actor_kind: 'an_actor_not_known', reason: 'nor_this' }),
      // The same moment, another round's reply from the phone.
      rec(7, past(7), 'round_started', { round_no: 3 }),
      rec(8, past(7), 'phone_reply', { round_no: 4 }),
    ]
    await openChat(page, backend, summary, { now: detailOf(summary, events) })
    await expect(records(page)).toHaveText([
      says(3, 'Customer asked for a person', '').en,
      says(7, 'Customer asked for a person', '').en,
    ])
    await expect(page.locator('.wb-conversation .wb-bubble')).toHaveCount(WORKBENCH_MESSAGES.length)
    await expect(page.locator('.wb-conversation .wb-blank')).toHaveCount(0)
    await inChinese(page)
    await expect(records(page)).toHaveText([says(3, '', '顾客要找真人').zh, says(7, '', '顾客要找真人').zh])
  })

  // -- where they go ------------------------------------------------------------------

  test('by moment among the messages: at the same moment the messages, then the records by id, then the replies not sent', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(441)
    const at = (time: string) => workbenchMoment(time)
    const events = [
      rec(72, at('14:14'), 'group_set', { to_group: BOOKINGS }),
      rec(71, at('14:14'), 'menu_sent'),
      rec(73, at('14:20'), 'queued', { to_group: BOOKINGS }),
    ]
    const unsent = [workbenchUnsent(1, { created_at: at('14:14') })]
    await openChat(page, backend, summary, { now: pageOf(summary, WORKBENCH_MESSAGES, events, { unsent }) })
    const [first, second, third, fourth, fifth] = WORKBENCH_MESSAGES.map((message) => message.body)
    await expect.poll(() => threadOrder(page)).toEqual([
      `# ${IN_EN.today}`,
      first,
      second,
      third,
      '= AI asked what it’s about · 2:14 pm',
      '= Sorted into Bookings · 2:14 pm',
      '! Reply number 1',
      fourth,
      '= No one was free, so it joined the Bookings queue · 2:20 pm',
      fifth,
    ])
  })

  test('the days are headed with the records counted, one earlier than every message included when there are none earlier', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(442)
    const messages = [
      workbenchMessage(1, { created_at: workbenchMoment('10:00', '2026-12-19') }),
      workbenchMessage(2, { created_at: workbenchMoment('09:00') }),
    ]
    const events = [
      rec(81, workbenchMoment('16:00', '2026-12-18'), 'menu_sent'),
      rec(82, workbenchMoment('23:50', '2026-12-19'), 'group_set', { to_group: BOOKINGS }),
      rec(83, workbenchMoment('08:00'), 'queued', { to_group: BOOKINGS }),
    ]
    await openChat(page, backend, summary, { now: pageOf(summary, messages, events) })
    await expect.poll(() => threadOrder(page)).toEqual([
      '# Friday, Dec 18',
      '= AI asked what it’s about · 4:00 pm',
      '# Saturday, Dec 19',
      'Message number 1',
      '= Sorted into Bookings · 11:50 pm',
      `# ${IN_EN.today}`,
      '= No one was free, so it joined the Bookings queue · 8:00 am',
      'Message number 2',
    ])
    await inChinese(page)
    await expect.poll(() => threadOrder(page)).toEqual([
      '# 12月18日 星期五',
      '= AI 问了是哪一类问题 · 下午 4:00',
      '# 12月19日 星期六',
      'Message number 1',
      '= 归到「Bookings」 · 下午 11:50',
      `# ${IN_ZH.today}`,
      '= 没有同事有空，进入「Bookings」排队 · 上午 8:00',
      'Message number 2',
    ])
  })

  test('with earlier messages not shown, a record earlier than the first shown waits for them; paging back leaves the records as they are', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(443)
    const latest = [11, 12, 13].map((id) => workbenchMessage(id, { created_at: workbenchMoment(`14:1${id - 10}`) }))
    const earlier = [workbenchMessage(1, { created_at: workbenchMoment('12:00') })]
    const events = [rec(91, workbenchMoment('13:00'), 'menu_sent'), rec(92, past(1), 'group_set', { to_group: BOOKINGS })]
    backend.on('GET', CONVERSATIONS, () => list({ conversations: [summary] }))
    backend.on('GET', chatPath(443), (request) =>
      new URL(request.url()).searchParams.has('before')
        ? { status: 200, body: workbenchDetail(summary, earlier, false, true) }
        : pageOf(summary, latest, events, { has_older: true }),
    )
    await page.goto('/workbench')
    await rowOf(page, 443).click()
    await expect(page.locator('.wb-conversation .wb-bubble')).toHaveCount(3)
    await expect(records(page)).toHaveText(['Sorted into Bookings · 2:31 pm'])

    await page.getByRole('button', { name: IN_EN.older, exact: true }).click()
    await expect(page.locator('.wb-conversation .wb-bubble')).toHaveCount(4)
    await expect.poll(() => threadOrder(page)).toEqual([
      `# ${IN_EN.today}`,
      'Message number 1',
      '= AI asked what it’s about · 1:00 pm',
      'Message number 11',
      'Message number 12',
      'Message number 13',
      '= Sorted into Bookings · 2:31 pm',
    ])
    expect(chatReads(backend, 443).filter((query) => 'before' in query)).toEqual([{ before: '11' }])
  })

  // -- read again -------------------------------------------------------------------------

  test('read again: merged by id, the later of one id kept, none twice; one no longer given stays until the chat is opened again', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(451)
    const other = mineDue(453)
    const detail = { now: detailOf(summary, [rec(91, past(1), 'menu_sent')]) }
    backend.on('GET', CONVERSATIONS, () => list({ conversations: [summary, other] }))
    backend.on('GET', chatPath(451), () => detail.now)
    backend.on('GET', chatPath(453), () => detailOf(other))
    await page.goto('/workbench')
    await rowOf(page, 451).click()
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000451')
    await expect(records(page)).toHaveText(['AI asked what it’s about · 2:31 pm'])

    detail.now = detailOf(summary, [
      rec(91, past(1), 'group_set', { to_group: BOOKINGS }),
      rec(92, past(2), 'queued', { to_group: BOOKINGS }),
    ])
    await readAgain(page, backend, summary, past(3))
    await expect(records(page)).toHaveText([
      'Sorted into Bookings · 2:31 pm',
      'No one was free, so it joined the Bookings queue · 2:32 pm',
    ])

    // The first two no longer given, past the 100 or deleted: they stay.
    detail.now = detailOf(summary, [rec(93, past(4), 'round_ended', { reason: 'idle_expired' })])
    await readAgain(page, backend, summary, past(4))
    await expect(records(page)).toHaveText([
      'Sorted into Bookings · 2:31 pm',
      'No one was free, so it joined the Bookings queue · 2:32 pm',
      'Back with AI · 2:34 pm',
    ])

    // Another opened, then this one again: only what the backend gives now.
    await rowOf(page, 453).click()
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000453')
    await expect(records(page)).toHaveCount(0)
    await rowOf(page, 451).click()
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000451')
    await expect(records(page)).toHaveText(['Back with AI · 2:34 pm'])
  })

  test('a record that comes follows the bottom one who was there, leaves one reading further up, and is not said nor counted as a message', async ({
    page,
    backend,
  }) => {
    const summary = mineDue(452)
    const messages = Array.from({ length: 30 }, (_, index) => workbenchMessage(index + 1))
    const detail = await openChat(page, backend, summary, { now: pageOf(summary, messages, []) })
    await expect(page.locator('.wb-conversation .wb-bubble')).toHaveCount(30)
    await expect.poll(() => atTheBottom(page)).toBe(true)
    const said = page.locator('.wb-conversation [aria-live="polite"]')
    await expect(said).toHaveCount(1)

    // At the bottom: taken to it.
    detail.now = pageOf(summary, messages, [rec(101, past(1), 'menu_sent')])
    await readAgain(page, backend, summary, past(1))
    await expect(records(page)).toHaveText(['AI asked what it’s about · 2:31 pm'])
    await expect.poll(() => atTheBottom(page)).toBe(true)

    // Reading further up: the place stays.
    await threadOf(page).evaluate((element) => {
      element.scrollTop = 0
    })
    detail.now = pageOf(summary, messages, [rec(101, past(1), 'menu_sent'), rec(102, past(2), 'group_set', { to_group: BOOKINGS })])
    await readAgain(page, backend, summary, past(2))
    await expect(records(page)).toHaveCount(2)
    expect(await threadOf(page).evaluate((element) => element.scrollTop)).toBe(0)

    // Neither said nor counted.
    await expect(said.locator('p')).toHaveCount(0)
    await expect(page.locator('.wb-conversation .wb-msg')).toHaveCount(30)
    for (const each of await records(page).all()) await expect(each).toHaveAttribute('aria-live', 'off')
  })

  // -- on a phone -------------------------------------------------------------------------

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    const LONG = { id: 20, name: `colleague-${'n'.repeat(54)}` }
    const LONG_QUEUE = { id: 21, name: `Reservations${' and more'.repeat(6)}` }

    /** Nothing scrolls sideways, each record within the screen and its time on one line. */
    async function fits(page: Page) {
      const over = await page.evaluate(() =>
        [document.documentElement, document.querySelector('.wb-page'), document.querySelector('.wb-conversation .wb-thread')].map(
          (each) => (each ? each.scrollWidth - each.clientWidth : null),
        ),
      )
      expect(over).toEqual([0, 0, 0])
      for (const each of await records(page).all()) {
        const rect = (await each.boundingBox())!
        expect(rect.x).toBeGreaterThanOrEqual(0)
        expect(rect.x + rect.width).toBeLessThanOrEqual(375)
      }
      const times = await records(page)
        .locator('time')
        .evaluateAll((all) =>
          all.map((element) => {
            const range = document.createRange()
            range.selectNodeContents(element)
            return new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size
          }),
        )
      expect(times.length).toBeGreaterThan(0)
      expect(times.every((count) => count === 1)).toBe(true)
    }

    test('long names and every sentence fit across, the times unbroken, in either language', async ({ page, backend }) => {
      const summary = mineDue(461)
      const events = [
        rec(1, past(1), 'round_started'),
        rec(2, past(2), 'group_set', { to_group: LONG_QUEUE }),
        rec(3, past(3), 'queued', { to_group: LONG_QUEUE }),
        rec(4, past(4), 'assigned', { actor_kind: 'supervisor', actor_account: LONG, to_account: ME }),
        rec(5, past(5), 'transferred', { actor_kind: 'agent', actor_account: ME, to_account: LONG }),
        rec(6, past(6), 'transferred', { actor_kind: 'agent', actor_account: LONG, to_group: LONG_QUEUE }),
        rec(7, past(7), 'reclaimed', { actor_kind: 'timeout', from_account: LONG, reason: 'reply_timeout' }),
        rec(8, past(8), 'round_ended', { actor_kind: 'admin_number', reason: 'bot_command' }),
      ]
      await openChat(page, backend, summary, { now: detailOf(summary, events) })
      await expect(records(page)).toHaveCount(8)
      await fits(page)

      await page.getByRole('button', { name: IN_EN.back, exact: true }).click()
      await page.getByRole('button', { name: `${IN_EN.account}: ${USERNAME}`, exact: true }).click()
      await page.getByRole('dialog', { name: IN_EN.account }).getByRole('button', { name: '中文', exact: true }).click()
      await page.getByRole('dialog', { name: IN_ZH.account }).getByRole('button', { name: IN_ZH.close, exact: true }).click()
      await rowOf(page, 461).click()
      await expect(records(page)).toHaveCount(8)
      await expect(records(page).nth(3)).toHaveText(`${LONG.name} 指定给你 · 下午 2:34`)
      await fits(page)
    })
  })
})

// -- the alerts (CHAT-TASK-119) ------------------------------------------------------

const NOTICES = '/api/workbench/notices'
const SAM = { id: 11, name: 'sam' }
const MARKED: Reply = { status: 204, empty: true }

function readPath(id: number): string {
  return `${NOTICES}/${id}/read`
}

/** The notices marked read, by id, in the order sent. */
function marks(backend: FakeBackend): number[] {
  return backend.calls
    .filter((call) => call.method === 'POST' && call.path.startsWith(`${NOTICES}/`))
    .map((call) => Number(call.path.split('/')[4]))
}

/** The queries of the reads of the notices, oldest first. */
function noticeReads(backend: FakeBackend): Record<string, string>[] {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === NOTICES).map((call) => call.query)
}

function noticesOf(notices: WorkbenchNotice[], next: number | null = null): Reply {
  return { status: 200, body: { notices, next_before: next } }
}

/** The changes, nothing changed, `n` notices unread. */
function unread(n: number): Reply {
  return { status: 200, body: workbenchChanges({ unread_notices: n }) }
}

/** The one signed in's own: taken back for want of a reply, unread unless said. */
function yours(id: number, fields: Partial<WorkbenchNotice> = {}): WorkbenchNotice {
  return workbenchNotice(id, 'reclaimed_from_you', fields)
}

function bellOf(page: Page) {
  return page.locator('header .wb-bell')
}

function popupOf(page: Page, zh = false) {
  return page.getByRole('dialog', { name: (zh ? AS_ZH : AS_EN).alerts, exact: true })
}

function noticeRows(page: Page) {
  return page.locator('.wb-alerts .wb-alert-list button.wb-alert')
}

function noticeOf(page: Page, id: number) {
  return page.locator(`.wb-alerts [data-notice="${id}"]`)
}

function noticeIds(page: Page): Promise<number[]> {
  return noticeRows(page).evaluateAll((rows) => rows.map((each) => Number(each.getAttribute('data-notice'))))
}

/** Each alert shown, top to bottom: its sentence and its time. */
function noticeLines(page: Page): Promise<string[][]> {
  return noticeRows(page).evaluateAll((rows) =>
    rows.map((each) => [
      each.querySelector('.wb-alert-said')?.textContent ?? '',
      each.querySelector('time')?.textContent ?? '',
    ]),
  )
}

function markAll(page: Page, zh = false) {
  return popupOf(page, zh).getByRole('button', { name: (zh ? AS_ZH : AS_EN).read_all, exact: true })
}

/** The bell's number, none at 0 and 99+ past 99, and what a screen reader hears. */
async function bellSays(page: Page, n: number, zh = false) {
  const words = zh ? AS_ZH : AS_EN
  await expect(bellOf(page)).toHaveAttribute('aria-label', n > 0 ? words.alerts_n.replaceAll('{n}', String(n)) : words.alerts)
  if (n > 0) await expect(bellOf(page).locator('.wb-count')).toHaveText(n > 99 ? '99+' : String(n))
  else await expect(bellOf(page).locator('.wb-count')).toHaveCount(0)
}

async function openAlerts(page: Page, zh = false) {
  await bellOf(page).click()
  const popup = popupOf(page, zh)
  await expect(popup).toBeVisible()
  return popup
}

test.describe('the alerts', () => {
  test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

  let answer: { now: Reply | Promise<Reply> }
  // The pages of the notices, by the `before` asked; '' for the first.
  let pages: Record<string, Reply | Promise<Reply>>

  // The clock stands at 3 pm; no number assigns chats, and nothing is unread.
  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', CONVERSATIONS, () => ({ status: 200, body: WORKBENCH_LIST }))
    for (const each of WORKBENCH_ROWS) {
      backend.on('GET', chatPath(each.id), () => ({ status: 200, body: workbenchDetail(each, WORKBENCH_MESSAGES) }))
    }
    answer = answering(backend, unread(0))
    pages = { '': noticesOf([]) }
    backend.on('GET', NOTICES, (request) => pages[new URL(request.url()).searchParams.get('before') ?? ''])
  })

  // -- the bell -----------------------------------------------------------------------

  test('the bell: no number with none unread, the count, 99+ past 99, and its name, following the changes; with no number assigning or one', async ({
    page,
    backend,
  }) => {
    await opened(page, backend)
    await expect(bellOf(page)).toHaveCount(1)
    await expect(bellOf(page)).toHaveAccessibleName(AS_EN.alerts)
    await bellSays(page, 0)
    await expect(bellOf(page)).toHaveAttribute('aria-haspopup', 'dialog')
    await expect(bellOf(page)).toHaveAttribute('aria-expanded', 'false')
    await expect(bellOf(page)).toHaveAttribute('title', AS_EN.alerts)
    await expect(row(page)).toHaveCount(0)

    answer.now = unread(2)
    await nextAsk(page, backend)
    await bellSays(page, 2)
    await expect(bellOf(page)).toHaveAccessibleName('Alerts, 2 unread')
    await expect(bellOf(page).locator('.wb-count')).toHaveCSS('background-color', rgb(LIGHT['--wb-reply']))
    answer.now = unread(99)
    await nextAsk(page, backend)
    await bellSays(page, 99)
    answer.now = unread(100)
    await nextAsk(page, backend)
    await bellSays(page, 100)
    await expect(bellOf(page).locator('.wb-count')).toHaveText('99+')

    await page.getByRole('button', { name: '中文', exact: true }).click()
    await bellSays(page, 100, true)
    await expect(bellOf(page)).toHaveAccessibleName('提醒，100 条未读')
    answer.now = unread(0)
    await nextAsk(page, backend)
    await bellSays(page, 0, true)

    // A number that assigns chats changes nothing of it.
    backend.on('GET', CONVERSATIONS, () => list())
    answer.now = unread(3)
    await page.reload()
    await listed(page, true)
    await nextAsk(page, backend)
    await bellSays(page, 3, true)
    // Only looked at: nothing read.
    expect(noticeReads(backend)).toEqual([])
    expect(marks(backend)).toEqual([])
  })

  // -- what they say ----------------------------------------------------------------

  test('each kind its sentence and time, today the time alone and earlier with its day; unread unlike read; kinds not known and names not given not shown; in either language', async ({
    page,
    backend,
  }) => {
    answer.now = unread(6)
    pages[''] = noticesOf([
      workbenchNotice(9, 'queue_waiting', { group: EVENTS, conversation_id: 102 }),
      workbenchNotice(8, 'reply_timeout', { subject: SAM, conversation_id: 103, created_at: workbenchMoment('14:11') }),
      workbenchNotice(7, 'a_kind_not_known_yet', { subject: SAM, group: EVENTS }),
      workbenchNotice(6, 'queue_waiting', { group: { id: 4, name: null } }),
      workbenchNotice(5, 'reply_timeout'),
      yours(4, { conversation_id: 104, created_at: workbenchMoment('11:02'), read_at: workbenchMoment('11:30') }),
      workbenchNotice(3, 'account_changed', {
        subject: PRIYA,
        created_at: workbenchMoment('17:40', '2026-12-19'),
        read_at: workbenchMoment('18:00', '2026-12-19'),
      }),
      workbenchNotice(2, 'account_changed', { subject: { id: 12, name: '' } }),
    ])
    await opened(page, backend)
    const popup = await openAlerts(page)
    await expect(popup.getByRole('heading', { name: AS_EN.alerts, exact: true })).toBeVisible()
    await expect(bellOf(page)).toHaveAttribute('aria-expanded', 'true')
    await expect(markAll(page)).toBeVisible()
    await expect(popup.getByRole('button', { name: IN_EN.close, exact: true })).toBeVisible()
    await expect.poll(() => noticeLines(page)).toEqual([
      ['A chat is waiting in the Events queue', '2:16 pm'],
      ['sam didn’t reply in time, so the chat was taken back', '2:11 pm'],
      ['You didn’t reply in time, so the chat was taken back and you were set to away', '11:02 am'],
      ['priya’s account was updated', 'Dec 19, 5:40 pm'],
    ])
    expect(await noticeIds(page)).toEqual([9, 8, 4, 3])

    // Unread: a dot a screen reader hears, a deeper ground, heavier words; read, none of it.
    await expect(popup.locator(`i[role="img"][aria-label="${AS_EN.unread}"]`)).toHaveCount(2)
    await expect(popup.locator('.wb-alert-new > i[role="img"]')).toHaveCount(2)
    await expect(popup.locator('.wb-alert:not(.wb-alert-new) > i[aria-hidden="true"]')).toHaveCount(2)
    for (const id of [9, 8]) {
      await expect(noticeOf(page, id)).toHaveClass('wb-alert wb-alert-new')
      await expect(noticeOf(page, id)).toHaveCSS('background-color', rgb(LIGHT['--wb-control-on']))
      await expect(noticeOf(page, id)).toHaveCSS('font-weight', '600')
    }
    for (const id of [4, 3]) {
      await expect(noticeOf(page, id)).toHaveClass('wb-alert')
      await expect(noticeOf(page, id)).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
      await expect(noticeOf(page, id)).toHaveCSS('font-weight', '400')
    }

    // From the top right, as alerts-desktop.
    const box = (await popup.boundingBox())!
    const width = page.viewportSize()!.width
    expect(Math.abs(box.x + box.width - (width - 20))).toBeLessThan(1)
    expect(box.width).toBeLessThanOrEqual(400)

    await popup.getByRole('button', { name: IN_EN.close, exact: true }).click()
    await page.getByRole('button', { name: '中文', exact: true }).click()
    const zh = await openAlerts(page, true)
    await expect(zh.getByRole('heading', { name: AS_ZH.alerts, exact: true })).toBeVisible()
    await expect(markAll(page, true)).toBeVisible()
    await expect(zh.getByRole('button', { name: IN_ZH.close, exact: true })).toBeVisible()
    await expect.poll(() => noticeLines(page)).toEqual([
      ['「Events」有对话在排队', '下午 2:16'],
      ['sam 没有及时回复，对话已收回', '下午 2:11'],
      ['你没有及时回复，对话已收回，你的状态改成了离开', '上午 11:02'],
      ['priya 的账号有改动', '12月19日 下午 5:40'],
    ])
    await expect(zh.locator(`i[role="img"][aria-label="${AS_ZH.unread}"]`)).toHaveCount(2)
    // Opening is not reading.
    expect(marks(backend)).toEqual([])
    await bellSays(page, 6, true)
  })

  test('being read, a skeleton; not read, alerts_bad with a retry; nothing, no_alerts; each opening reads the first page again', async ({
    page,
    backend,
  }) => {
    answer.now = unread(1)
    await opened(page, backend)
    await bellSays(page, 1)

    const first = held()
    pages[''] = first.reply
    const popup = await openAlerts(page)
    await expect(popup.locator('[aria-busy="true"] .wb-bone').first()).toBeVisible()
    await expect(markAll(page)).toHaveCount(0)
    first.release(UNREACHABLE)
    await expect(popup.getByRole('heading', { name: AS_EN.alerts_bad, exact: true })).toBeVisible()
    await expect(popup.getByText(IN_EN.bad_sub, { exact: true })).toBeVisible()
    await expect(popup.locator('[aria-busy="true"]')).toHaveCount(0)
    // As alerts-failed: no Mark all as read, though one is unread.
    await expect(markAll(page)).toHaveCount(0)

    const again = held()
    pages[''] = again.reply
    await popup.getByRole('button', { name: EN.retry, exact: true }).click()
    await expect(popup.locator('[aria-busy="true"] .wb-bone').first()).toBeVisible()
    await expect(popup.getByText(AS_EN.alerts_bad, { exact: true })).toHaveCount(0)
    again.release(noticesOf([]))
    await expect(popup.getByRole('heading', { name: AS_EN.no_alerts, exact: true })).toBeVisible()
    await expect(popup.getByText(AS_EN.no_alerts_sub, { exact: true })).toBeVisible()
    await expect(noticeRows(page)).toHaveCount(0)
    // One unread, though none is listed: Mark all as read is there.
    await expect(markAll(page)).toBeVisible()

    await popup.getByRole('button', { name: IN_EN.close, exact: true }).click()
    await expect(popup).toHaveCount(0)
    pages[''] = noticesOf([yours(9)])
    await openAlerts(page)
    await expect(noticeRows(page)).toHaveCount(1)
    expect(noticeReads(backend)).toEqual([{}, {}, {}])
    expect(marks(backend)).toEqual([])
    await bellSays(page, 1)
  })

  test('Show more reads before next_before and adds after; one not read leaves the button, bad_sub beside it, and pressed again goes on', async ({
    page,
    backend,
  }) => {
    pages[''] = noticesOf([yours(12), yours(11, { read_at: workbenchMoment('14:20') })], 11)
    pages['11'] = UNREACHABLE
    await opened(page, backend)
    const popup = await openAlerts(page)
    await expect(noticeRows(page)).toHaveCount(2)
    const more = popup.getByRole('button', { name: IN_EN.more, exact: true })
    await more.click()
    await expect(popup.locator('.wb-more p')).toHaveText(IN_EN.bad_sub)
    await expect(more).toBeVisible()
    expect(await noticeIds(page)).toEqual([12, 11])

    const next = held()
    pages['11'] = next.reply
    await more.click()
    await expect(more).toHaveAttribute('aria-disabled', 'true')
    await more.click({ force: true })
    next.release(noticesOf([yours(10), workbenchNotice(9, 'account_changed', { subject: PRIYA })]))
    await expect.poll(() => noticeIds(page)).toEqual([12, 11, 10, 9])
    await expect(more).toHaveCount(0)
    await expect(popup.getByText(IN_EN.bad_sub, { exact: true })).toHaveCount(0)
    expect(noticeReads(backend)).toEqual([{}, { before: '11' }, { before: '11' }])
  })

  // -- one pressed --------------------------------------------------------------------

  test('pressed: read at once and marked once, with the token and no body; one with a chat closes and opens it, not waiting; one read sends nothing', async ({
    page,
    backend,
  }) => {
    answer.now = unread(2)
    pages[''] = noticesOf([
      workbenchNotice(9, 'queue_waiting', { group: EVENTS, conversation_id: 103 }),
      workbenchNotice(8, 'account_changed', { subject: PRIYA }),
      workbenchNotice(7, 'reply_timeout', { subject: SAM, conversation_id: 104, read_at: workbenchMoment('14:30') }),
    ])
    const eight = held()
    const nine = held()
    backend.on('POST', readPath(8), () => eight.reply)
    backend.on('POST', readPath(9), () => nine.reply)
    await opened(page, backend)
    await bellSays(page, 2)
    const popup = await openAlerts(page)

    // No chat: marked where it is, the alerts still open.
    await noticeOf(page, 8).click()
    await expect(noticeOf(page, 8)).toHaveClass('wb-alert')
    await bellSays(page, 1)
    await noticeOf(page, 8).click()
    await expect(popup).toBeVisible()
    await settle()
    expect(marks(backend)).toEqual([8])
    const sent = backend.calls.find((call) => call.method === 'POST' && call.path === readPath(8))!
    expect(sent.headers['x-csrf-token']).toBe(WORKBENCH_SESSION.csrf_token)
    expect(sent.body).toBeNull()
    eight.release(MARKED)

    // A chat: closed, and the chat opened before the answer comes.
    await noticeOf(page, 9).click()
    await expect(popup).toHaveCount(0)
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000103')
    await expect(rowOf(page, 103)).toHaveAttribute('aria-current', 'true')
    await expect(bellOf(page)).toBeFocused()
    await bellSays(page, 0)
    await expect.poll(() => marks(backend)).toEqual([8, 9])
    nine.release(MARKED)

    // Read already, here or by the backend: nothing sent, the chat opened.
    await openAlerts(page)
    await expect(noticeOf(page, 9)).toHaveClass('wb-alert')
    await expect(noticeOf(page, 8)).toHaveClass('wb-alert')
    await noticeOf(page, 7).click()
    await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000104')
    await settle()
    expect(marks(backend)).toEqual([8, 9])
  })

  test('a chat no longer to be seen, opened from an alert, says so and leaves the list, as a row’s does', async ({ page, backend }) => {
    pages[''] = noticesOf([workbenchNotice(9, 'queue_waiting', { group: EVENTS, conversation_id: 104 })])
    backend.on('POST', readPath(9), () => MARKED)
    backend.on('GET', chatPath(104), () => ({ status: 404, body: { detail: 'not_found' } }))
    await opened(page, backend)
    await openAlerts(page)
    await noticeOf(page, 9).click()
    await expect(page.locator('.wb-conversation').getByRole('heading', { name: IN_EN.gone_h, exact: true })).toBeVisible()
    await expect(rowOf(page, 104)).toHaveCount(0)
    await expect.poll(() => marks(backend)).toEqual([9])
  })

  test('a mark that fails is unread again and counted again, nothing said, and may be pressed again; a 404 is read', async ({
    page,
    backend,
  }) => {
    answer.now = unread(3)
    pages[''] = noticesOf([yours(9), yours(8), yours(7)])
    let nine: Reply = UNREACHABLE
    backend.on('POST', readPath(9), () => nine)
    backend.on('POST', readPath(8), () => ({ status: 404, body: { detail: 'not_found' } }))
    backend.on('POST', readPath(7), () => OFFLINE)
    await opened(page, backend)
    const popup = await openAlerts(page)

    await noticeOf(page, 9).click()
    await expect.poll(() => marks(backend)).toEqual([9])
    await settle()
    await expect(noticeOf(page, 9)).toHaveClass('wb-alert wb-alert-new')
    await bellSays(page, 3)

    await noticeOf(page, 8).click()
    await expect.poll(() => marks(backend)).toEqual([9, 8])
    await settle()
    await expect(noticeOf(page, 8)).toHaveClass('wb-alert')
    await bellSays(page, 2)

    await noticeOf(page, 7).click()
    await expect.poll(() => marks(backend)).toEqual([9, 8, 7])
    await settle()
    await expect(noticeOf(page, 7)).toHaveClass('wb-alert wb-alert-new')
    await bellSays(page, 2)
    // Nothing said.
    await expect(popup.getByRole('alert')).toHaveCount(0)
    await expect(popup.locator('.wb-blank, .wb-more, p')).toHaveCount(0)

    nine = MARKED
    await noticeOf(page, 9).click()
    await expect(noticeOf(page, 9)).toHaveClass('wb-alert')
    await bellSays(page, 1)
    await settle()
    expect(marks(backend)).toEqual([9, 8, 7, 9])
  })

  test('403 csrf_failed, the same person: unread again, the new token taken, and pressed again it goes with it', async ({
    page,
    backend,
  }) => {
    let reading: Reply = SIGNED_IN
    backend.on('GET', SESSION, () => reading)
    answer.now = unread(1)
    pages[''] = noticesOf([yours(9)])
    backend.on('POST', readPath(9), () => MARKED)
    await opened(page, backend)
    await openAlerts(page)

    reading = sessionWith({ csrf_token: NEW_TOKEN })
    backend.csrfToken = NEW_TOKEN
    await noticeOf(page, 9).click()
    await expect
      .poll(() => paths(backend))
      .toEqual([`GET ${SESSION}`, `GET ${NOTICES}`, `POST ${readPath(9)}`, `GET ${SESSION}`, `GET ${chatPath(101)}`])
    expect(chatReads(backend, 101).at(-1)).toEqual({ background: '1' })
    await settle()
    await expect(noticeOf(page, 9)).toHaveClass('wb-alert wb-alert-new')
    await bellSays(page, 1)

    await noticeOf(page, 9).click()
    await expect(noticeOf(page, 9)).toHaveClass('wb-alert')
    await bellSays(page, 0)
    await settle()
    expect(
      backend.calls.filter((call) => call.path === readPath(9)).map((call) => call.headers['x-csrf-token']),
    ).toEqual([WORKBENCH_SESSION.csrf_token, NEW_TOKEN])
  })

  test('a 401 goes to the sign-in, told the session has ended', async ({ page, backend }) => {
    answer.now = unread(1)
    pages[''] = noticesOf([yours(9)])
    backend.on('POST', readPath(9), () => SIGNED_OUT)
    await opened(page, backend)
    await openAlerts(page)
    await noticeOf(page, 9).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(EN.expired)
    await expect(page.locator('dialog')).toHaveCount(0)
  })

  test('the count goes down at once; the rounds asked before the answer do not put it back, those after do', async ({
    page,
    backend,
  }) => {
    answer.now = unread(3)
    pages[''] = noticesOf([yours(9), yours(8), yours(7)])
    const nine = held()
    backend.on('POST', readPath(9), () => nine.reply)
    await opened(page, backend)
    await bellSays(page, 3)
    await openAlerts(page)
    await noticeOf(page, 9).click()
    await bellSays(page, 2)

    // Asked while it is on its way.
    await nextAsk(page, backend)
    await bellSays(page, 2)
    // Asked before the answer, answered after it.
    const late = held()
    answer.now = late.reply
    await nextAsk(page, backend)
    nine.release(MARKED)
    await expect.poll(() => marks(backend)).toEqual([9])
    await settle()
    late.release(unread(3))
    await settle()
    await bellSays(page, 2)

    // Asked after: the backend's.
    answer.now = unread(2)
    await nextAsk(page, backend)
    await bellSays(page, 2)
    answer.now = unread(4)
    await nextAsk(page, backend)
    await bellSays(page, 4)
  })

  // -- Mark all as read -----------------------------------------------------------------

  test('Mark all as read: newest first, one at a time, those not shown and the older pages too; off meanwhile, each alert still pressable, none twice', async ({
    page,
    backend,
  }) => {
    answer.now = unread(5)
    pages[''] = noticesOf(
      [
        workbenchNotice(10, 'queue_waiting', { group: EVENTS }),
        workbenchNotice(9, 'a_kind_not_known_yet'),
        workbenchNotice(8, 'account_changed', { subject: PRIYA }),
        yours(7, { read_at: workbenchMoment('14:20') }),
      ],
      7,
    )
    pages['7'] = noticesOf([workbenchNotice(6, 'reply_timeout', { subject: SAM }), workbenchNotice(5, 'reply_timeout')])
    const holds = new Map<number, ReturnType<typeof held>>()
    for (const id of [10, 9, 8, 6, 5]) {
      const each = held()
      holds.set(id, each)
      backend.on('POST', readPath(id), () => each.reply)
    }
    await opened(page, backend)
    await bellSays(page, 5)
    const popup = await openAlerts(page)
    await expect(noticeRows(page)).toHaveCount(3)

    await markAll(page).click()
    await expect.poll(() => marks(backend)).toEqual([10])
    await expect(markAll(page)).toHaveAttribute('aria-disabled', 'true')
    await bellSays(page, 4)
    // Pressed again meanwhile: nothing more.
    await markAll(page).click({ force: true })
    // One pressed by itself still goes.
    await noticeOf(page, 8).click()
    await expect.poll(() => marks(backend)).toEqual([10, 8])
    await bellSays(page, 3)

    holds.get(10)!.release(MARKED)
    // The one not shown, then, 8 on its way already, the older page.
    await expect.poll(() => marks(backend)).toEqual([10, 8, 9])
    await bellSays(page, 2)
    holds.get(9)!.release(MARKED)
    await expect.poll(() => marks(backend)).toEqual([10, 8, 9, 6])
    expect(noticeReads(backend)).toEqual([{}, { before: '7' }])
    expect(await noticeIds(page)).toEqual([10, 8, 7, 6])
    await expect(markAll(page)).toHaveAttribute('aria-disabled', 'true')
    holds.get(6)!.release(MARKED)
    await expect.poll(() => marks(backend)).toEqual([10, 8, 9, 6, 5])
    holds.get(8)!.release(MARKED)
    holds.get(5)!.release(MARKED)

    await bellSays(page, 0)
    await expect(markAll(page)).toHaveCount(0)
    await expect(popup.locator('.wb-alert-new')).toHaveCount(0)
    await expect(popup.getByRole('button', { name: IN_EN.more, exact: true })).toHaveCount(0)
    await settle()
    expect(marks(backend)).toEqual([10, 8, 9, 6, 5])

    // The rounds asked after: the backend's.
    answer.now = unread(0)
    await nextAsk(page, backend)
    await bellSays(page, 0)
  })

  test('Mark all as read stops at one that fails, the rest unread, and may be pressed again; an older page not read stops it too', async ({
    page,
    backend,
  }) => {
    answer.now = unread(4)
    pages[''] = noticesOf([yours(9), yours(8), yours(7)], 7)
    pages['7'] = UNREACHABLE
    let eight: Reply = UNREACHABLE
    backend.on('POST', readPath(9), () => MARKED)
    backend.on('POST', readPath(8), () => eight)
    backend.on('POST', readPath(7), () => MARKED)
    backend.on('POST', readPath(6), () => MARKED)
    await opened(page, backend)
    const popup = await openAlerts(page)

    await markAll(page).click()
    await expect.poll(() => marks(backend)).toEqual([9, 8])
    await expect(markAll(page)).toHaveAttribute('aria-disabled', 'false')
    await expect(noticeOf(page, 9)).toHaveClass('wb-alert')
    await expect(noticeOf(page, 8)).toHaveClass('wb-alert wb-alert-new')
    await expect(noticeOf(page, 7)).toHaveClass('wb-alert wb-alert-new')
    await bellSays(page, 3)
    await settle()
    expect(marks(backend)).toEqual([9, 8])
    expect(noticeReads(backend)).toEqual([{}])
    await expect(popup.getByRole('alert')).toHaveCount(0)

    eight = MARKED
    await markAll(page).click()
    await expect.poll(() => noticeReads(backend)).toEqual([{}, { before: '7' }])
    await expect(popup.locator('.wb-more p')).toHaveText(IN_EN.bad_sub)
    await expect(markAll(page)).toHaveAttribute('aria-disabled', 'false')
    expect(marks(backend)).toEqual([9, 8, 8, 7])
    await bellSays(page, 1)

    pages['7'] = noticesOf([yours(6)])
    await markAll(page).click()
    await expect.poll(() => marks(backend)).toEqual([9, 8, 8, 7, 6])
    await bellSays(page, 0)
    await expect(markAll(page)).toHaveCount(0)
    expect(noticeReads(backend)).toEqual([{}, { before: '7' }, { before: '7' }])
  })

  // -- opening and closing ----------------------------------------------------------------

  for (const { how, close } of [
    {
      how: 'the close button',
      close: (page: Page) => popupOf(page).getByRole('button', { name: IN_EN.close, exact: true }).click(),
    },
    { how: 'Esc', close: (page: Page) => page.keyboard.press('Escape') },
    { how: 'a click outside', close: (page: Page) => page.mouse.click(300, 400) },
  ]) {
    test(`${how} closes the alerts, and the focus goes back to the bell`, async ({ page, backend }) => {
      await opened(page, backend)
      for (let round = 0; round < 2; round += 1) {
        const popup = await openAlerts(page)
        await expect(popup.getByRole('heading', { name: AS_EN.no_alerts, exact: true })).toBeVisible()
        expect(await popup.evaluate((element) => element.contains(document.activeElement))).toBe(true)
        // A click inside leaves it open.
        await popup.getByText(AS_EN.no_alerts_sub, { exact: true }).click()
        await expect(popup).toBeVisible()
        await close(page)
        await expect(page.locator('dialog')).toHaveCount(0)
        await expect(bellOf(page)).toBeFocused()
        await expect(bellOf(page)).toHaveAttribute('aria-expanded', 'false')
      }
      expect(noticeReads(backend)).toEqual([{}, {}])
    })
  }

  test('open while the count changes: the first page read again and merged by id, the older kept, one marked here still read; one not read changes nothing', async ({
    page,
    backend,
  }) => {
    answer.now = unread(2)
    pages[''] = noticesOf([yours(9), yours(8)], 8)
    pages['8'] = noticesOf([yours(7, { read_at: workbenchMoment('14:20') }), yours(6, { read_at: workbenchMoment('14:20') })])
    const nine = held()
    backend.on('POST', readPath(9), () => nine.reply)
    await opened(page, backend)
    const popup = await openAlerts(page)
    await popup.getByRole('button', { name: IN_EN.more, exact: true }).click()
    await expect.poll(() => noticeIds(page)).toEqual([9, 8, 7, 6])
    await noticeOf(page, 9).click()
    await expect.poll(() => marks(backend)).toEqual([9])

    // The backend does not have the mark yet.
    pages[''] = noticesOf([workbenchNotice(11, 'queue_waiting', { group: EVENTS }), yours(10), yours(9), yours(8)], 8)
    answer.now = unread(4)
    await nextAsk(page, backend)
    await expect.poll(() => noticeReads(backend)).toEqual([{}, { before: '8' }, {}])
    await expect.poll(() => noticeIds(page)).toEqual([11, 10, 9, 8, 7, 6])
    await expect(noticeOf(page, 9)).toHaveClass('wb-alert')
    await expect(noticeOf(page, 11)).toHaveClass('wb-alert wb-alert-new')
    await expect(popup.getByRole('button', { name: IN_EN.more, exact: true })).toHaveCount(0)
    nine.release(MARKED)

    // The same count again: nothing read.
    await nextAsk(page, backend)
    expect(noticeReads(backend)).toHaveLength(3)

    // Read again and not read: what is shown stays, nothing said.
    pages[''] = UNREACHABLE
    answer.now = unread(5)
    await nextAsk(page, backend)
    await expect.poll(() => noticeReads(backend)).toHaveLength(4)
    await settle()
    expect(await noticeIds(page)).toEqual([11, 10, 9, 8, 7, 6])
    await expect(popup.getByText(AS_EN.alerts_bad, { exact: true })).toHaveCount(0)
    await expect(popup.getByText(IN_EN.bad_sub, { exact: true })).toHaveCount(0)

    // Closed, a change reads nothing.
    await popup.getByRole('button', { name: IN_EN.close, exact: true }).click()
    answer.now = unread(1)
    await nextAsk(page, backend)
    expect(noticeReads(backend)).toHaveLength(4)
    await bellSays(page, 1)
  })

  // -- on a phone ---------------------------------------------------------------------------

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    const LONG_USER = 'w'.repeat(32)
    const LONG_NAME = { id: 20, name: `colleague-${'n'.repeat(54)}` }
    const LONG_GROUP = { id: 21, name: `Reservations${' and more'.repeat(6)}` }

    /** Each alert within the screen, across. */
    async function rowsFit(page: Page) {
      for (const each of await noticeRows(page).all()) {
        const rect = (await each.boundingBox())!
        expect(rect.x).toBeGreaterThanOrEqual(0)
        expect(rect.x + rect.width).toBeLessThanOrEqual(375)
      }
    }

    test('the bell beside the account button, the alerts against the bottom edge; nothing scrolls sideways, in either language', async ({
      page,
      backend,
    }) => {
      backend.on('GET', SESSION, () => sessionWith({ username: LONG_USER }))
      answer.now = unread(120)
      pages[''] = noticesOf(
        [
          workbenchNotice(9, 'queue_waiting', { group: LONG_GROUP }),
          workbenchNotice(8, 'reply_timeout', { subject: LONG_NAME }),
          yours(7, { created_at: workbenchMoment('10:05', '2026-12-18') }),
          workbenchNotice(6, 'account_changed', { subject: LONG_NAME, read_at: workbenchMoment('14:20') }),
        ],
        6,
      )
      await opened(page, backend)
      const account = page.getByRole('button', { name: `${IN_EN.account}: ${LONG_USER}`, exact: true })
      await bellSays(page, 120)
      const bell = (await bellOf(page).boundingBox())!
      const button = (await account.boundingBox())!
      expect(bell.x + bell.width).toBeLessThanOrEqual(button.x)
      expect(button.x + button.width).toBeLessThanOrEqual(375)
      await fitsAcross(page)

      const popup = await openAlerts(page)
      await expect(noticeRows(page)).toHaveCount(4)
      const box = (await popup.boundingBox())!
      expect(Math.abs(box.y + box.height - 812)).toBeLessThan(1)
      expect(box.x).toBe(0)
      expect(box.width).toBe(375)
      await expect(markAll(page)).toBeVisible()
      await expect(popup.getByRole('button', { name: IN_EN.more, exact: true })).toBeVisible()
      await rowsFit(page)
      await fitsAcross(page)
      await popup.getByRole('button', { name: IN_EN.close, exact: true }).click()
      await expect(bellOf(page)).toBeFocused()

      await account.click()
      await page.getByRole('dialog', { name: IN_EN.account }).getByRole('button', { name: '中文', exact: true }).click()
      await page.getByRole('dialog', { name: IN_ZH.account }).getByRole('button', { name: IN_ZH.close, exact: true }).click()
      await bellSays(page, 120, true)
      await fitsAcross(page)
      const zh = await openAlerts(page, true)
      await expect(markAll(page, true)).toBeVisible()
      await expect.poll(() => noticeLines(page)).toEqual([
        [`「${LONG_GROUP.name}」有对话在排队`, '下午 2:16'],
        [`${LONG_NAME.name} 没有及时回复，对话已收回`, '下午 2:16'],
        ['你没有及时回复，对话已收回，你的状态改成了离开', '12月18日 上午 10:05'],
        [`${LONG_NAME.name} 的账号有改动`, '下午 2:16'],
      ])
      const sheet = (await zh.boundingBox())!
      expect(Math.abs(sheet.y + sheet.height - 812)).toBeLessThan(1)
      await rowsFit(page)
      await fitsAcross(page)
    })

    test('an alert opens its chat over the list, header and bell and all; back, the focus is on its row', async ({ page, backend }) => {
      answer.now = unread(1)
      pages[''] = noticesOf([workbenchNotice(9, 'queue_waiting', { group: EVENTS, conversation_id: 103 })])
      backend.on('POST', readPath(9), () => MARKED)
      await opened(page, backend)
      await openAlerts(page)
      await noticeOf(page, 9).click()
      await expect(page.locator('.wb-chat-heads h1')).toHaveText('+60100000103')
      await expect(page.locator('dialog')).toHaveCount(0)
      await expect(bellOf(page)).toBeHidden()
      await expect(page.getByRole('button', { name: IN_EN.back, exact: true })).toBeFocused()

      await page.getByRole('button', { name: IN_EN.back, exact: true }).click()
      await expect(rowOf(page, 103)).toBeFocused()
      await bellSays(page, 0)
      await expect.poll(() => marks(backend)).toEqual([9])
    })
  })
})
