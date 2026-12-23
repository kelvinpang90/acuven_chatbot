import { readFileSync } from 'node:fs'
import type { Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../src/i18n/workbenchAssign'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import type { WorkbenchConversations } from '../src/workbenchApi'
import {
  WORKBENCH_CHANNELS,
  WORKBENCH_LIST,
  WORKBENCH_MESSAGES,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  workbenchChanges,
  workbenchDetail,
  workbenchMoment,
} from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// Online or away at the top of the list (CHAT-TASK-113), held to the boards
// assign-desktop, assign-desktop-zh, assign-phone, assign-phone-zh,
// assign-auto-away-phone and assign-status-failed-phone, to the README's
// rules for the assignment, and the words to COPY-ASSIGN.md. The page's clock
// moves only when a test moves it, by Playwright's clock.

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
