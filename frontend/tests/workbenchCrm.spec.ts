import { readFileSync } from 'node:fs'
import type { Locator, Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_CRM_TEXT } from '../src/i18n/workbenchCrm'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import type { WorkbenchSummary } from '../src/workbenchApi'
import {
  WORKBENCH_LIST,
  WORKBENCH_MESSAGES,
  WORKBENCH_ROWS,
  WORKBENCH_SESSION,
  workbenchChanges,
  workbenchDetail,
  workbenchMoment,
  workbenchSummary,
} from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// Coming into the workbench from the CRM (CHAT-TASK-127): the words, held to
// COPY-CRM.md; the token taken out of the address before anything is asked and
// sent once, as it is; asking whether to switch accounts; the conversation it
// came for opened, or `not_opened`; the cards when it is refused, and what a
// lost answer leaves; a token pasted while the page is open; an account bound
// to a CRM user without a password to change, told `crm_out` when signed out,
// and, narrow, who is signed in on a chat's header; and a request refused for
// its anti-forgery token by the same CRM user. The tokens are made up here,
// with no real signature: the page never checks one.

const SESSION = '/api/workbench/session'
const CRM_LOGIN = '/api/workbench/session/crm'
const CONVERSATIONS = '/api/workbench/conversations'
const CHANGES = '/api/workbench/changes'
const EN = WORKBENCH_TEXT.en
const ZH = WORKBENCH_TEXT.zh
const IN_EN = WORKBENCH_INBOX_TEXT.en
const CRM_EN = WORKBENCH_CRM_TEXT.en
const CRM_ZH = WORKBENCH_CRM_TEXT.zh
const NOW = workbenchMoment('15:00')

const USERNAME = WORKBENCH_SESSION.username
const CRM_USER = 'crm-user-0042'
const CRM_CSRF = 'made-up-crm-csrf-token'
const NEW_CSRF = 'made-up-csrf-token-again'
const CRM_SESSION = { ...WORKBENCH_SESSION, crm_user_ref: CRM_USER, csrf_token: CRM_CSRF }
const LONG = 'n'.repeat(64)

const SIGNED_IN: Reply = { status: 200, body: WORKBENCH_SESSION }
const AS_CRM: Reply = { status: 200, body: CRM_SESSION }
const FARAH: Reply = { status: 200, body: { ...WORKBENCH_SESSION, username: 'farah' } }
const SIGNED_OUT: Reply = { status: 401, body: { detail: 'not_authenticated' } }
const UNREACHABLE: Reply = { status: 503, body: { detail: 'database_unreachable' } }
const NOT_FOUND: Reply = { status: 404, body: { detail: 'not_found' } }
const DONE: Reply = { status: 204, empty: true }

/** A file in the repository, by its path from the root. */
function repo(path: string): string {
  return readFileSync(new URL(`../../${path}`, import.meta.url), 'utf8')
}

/** The table in COPY-CRM.md, by language. */
function copyTable(): { en: Record<string, string>; zh: Record<string, string> } {
  const en: Record<string, string> = {}
  const zh: Record<string, string> = {}
  for (const line of repo('docs/design/workbench/COPY-CRM.md').split(/\r?\n/)) {
    const key = /^\|\s*`(\w+)`\s*\|/.exec(line)?.[1]
    if (key === undefined) continue
    const cells = line.split('|').map((cell) => cell.trim())
    en[key] = cells[3]
    zh[key] = cells[4]
  }
  return { en, zh }
}

// -- tokens, made up ------------------------------------------------------------

function base64url(text: string): string {
  return Buffer.from(text, 'utf8').toString('base64url')
}

/** The claims a CRM token carries: for CRM_USER and conversation 999 unless said. */
function claimsFor(fields: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    iss: 'crm',
    aud: 'acuven-workbench',
    sub: CRM_USER,
    ten: 'demo-shop',
    conv: '999',
    iat: 1_766_214_000,
    exp: 1_766_214_060,
    jti: 'made-up-token-one',
    ...fields,
  }
}

/** A token as the CRM signs one, its signature only text. */
function tokenWith(claims: Record<string, unknown> = claimsFor()): string {
  return `${base64url(JSON.stringify({ alg: 'HS256', typ: 'JWT', kid: 'current' }))}.${base64url(JSON.stringify(claims))}.made-up-signature`
}

const TOKEN = tokenWith()

// -- the backend ------------------------------------------------------------------

/** The chat the token came for: not in the list, the one signed in's. */
function cameFor(username = USERNAME, id = 999): WorkbenchSummary {
  return workbenchSummary(id, { state: 'human', assignee: { id: 7, name: username }, last_message_at: workbenchMoment('14:21') })
}

function chatPath(id: number): string {
  return `${CONVERSATIONS}/${id}`
}

function opened(summary: WorkbenchSummary): Reply {
  return { status: 200, body: workbenchDetail(summary, WORKBENCH_MESSAGES) }
}

/** The login from the CRM done: the session, and the conversation to open. */
function crmIn(open: number | null, session: object = CRM_SESSION): Reply {
  return { status: 200, body: { ...session, open_conversation: open } }
}

/**
 * The session read as `reading` says, and the token answered with `answer`;
 * a 200 to it makes the session the CRM user's from then on, as the server does.
 */
function arriving(
  backend: FakeBackend,
  { reading = SIGNED_OUT, answer = crmIn(999) }: { reading?: Reply; answer?: Reply | Promise<Reply> } = {},
) {
  const state = { reading, answer }
  backend.on('GET', SESSION, () => state.reading)
  backend.on('POST', CRM_LOGIN, async () => {
    const reply = await state.answer
    if ('status' in reply && reply.status === 200) state.reading = AS_CRM
    return reply
  })
  backend.on('GET', chatPath(999), () => opened(cameFor()))
  return state
}

interface Held {
  reply: Promise<Reply>
  release: (reply: Reply) => void
}

function held(): Held {
  let release: (reply: Reply) => void = () => {}
  const reply = new Promise<Reply>((resolve) => {
    release = resolve
  })
  return { reply, release }
}

/** Real time enough for a request the page might have made to reach the test. */
function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 300))
}

function crmCalls(backend: FakeBackend) {
  return backend.calls.filter((call) => call.method === 'POST' && call.path === CRM_LOGIN)
}

/** The requests made, in order, the list's reads and the changes not counted. */
function paths(backend: FakeBackend): string[] {
  return backend.calls
    .filter((call) => !(call.method === 'GET' && [CONVERSATIONS, CHANGES].includes(call.path)))
    .map((call) => `${call.method} ${call.path}`)
}

function chatReads(backend: FakeBackend, id: number): Record<string, string>[] {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === chatPath(id)).map((call) => call.query)
}

// -- the page -----------------------------------------------------------------------

function chat(page: Page) {
  return page.locator('.wb-conversation')
}

function heading(page: Page) {
  return chat(page).locator('.wb-chat-heads h1')
}

function asMe(page: Page) {
  return chat(page).locator('.wb-as-me')
}

function card(page: Page) {
  return page.locator('main.wb-card')
}

function title(page: Page, text: string) {
  return page.getByRole('heading', { name: text, exact: true })
}

function button(page: Page, name: string) {
  return page.getByRole('button', { name, exact: true })
}

function rowOf(page: Page, number: string) {
  return page
    .locator('.wb-list li')
    .filter({ has: page.getByText(number, { exact: true }) })
    .getByRole('button')
}

function replyBox(page: Page) {
  return chat(page).getByRole('textbox', { name: IN_EN.write, exact: true })
}

/** The list is up. */
async function listed(page: Page) {
  await expect(page.getByText('+60100000103', { exact: true })).toBeVisible()
}

/** Neither the document nor the page's own box scrolls sideways. */
async function fitsAcross(page: Page) {
  const widths = await page.evaluate(() => {
    const root = document.querySelector('.wb-page')
    const doc = document.documentElement
    return { doc: [doc.scrollWidth, doc.clientWidth], root: root ? [root.scrollWidth, root.clientWidth] : null }
  })
  expect(widths.root).not.toBeNull()
  expect(widths.doc[0]).toBeLessThanOrEqual(widths.doc[1])
  expect(widths.root![0]).toBeLessThanOrEqual(widths.root![1])
}

/** The button's words on one line, none of them cut. */
async function oneLine(target: Locator) {
  const { wrap, scroll, client } = await target.evaluate((element) => ({
    wrap: getComputedStyle(element).whiteSpace,
    scroll: element.scrollWidth,
    client: element.clientWidth,
  }))
  expect(wrap).toBe('nowrap')
  expect(scroll).toBeLessThanOrEqual(client)
}

/** Each address the page was at when it asked for something, kept by the page itself as `window.fetchedFrom`. */
async function recordFetches(page: Page) {
  await page.addInitScript(() => {
    const seen: string[] = []
    Object.defineProperty(window, 'fetchedFrom', { value: seen })
    const original = window.fetch.bind(window)
    window.fetch = (input, init) => {
      seen.push(window.location.href)
      return original(input, init)
    }
  })
}

function fetchedFrom(page: Page): Promise<string[]> {
  return page.evaluate(() => (window as unknown as { fetchedFrom: string[] }).fetchedFrom)
}

async function inChinese(page: Page) {
  await page.addInitScript(() => window.localStorage.setItem('workbench_lang', 'zh'))
}

test.use({ timezoneId: 'Asia/Kuala_Lumpur' })

test.beforeEach(({ backend }) => {
  backend.on('GET', CONVERSATIONS, WORKBENCH_LIST)
  backend.on('GET', CHANGES, workbenchChanges())
})

// -- the words ----------------------------------------------------------------

test('the CRM words are COPY-CRM.md, key for key and letter for letter', () => {
  const table = copyTable()
  expect(Object.keys(table.en).length).toBe(18)
  expect(WORKBENCH_CRM_TEXT.en).toEqual(table.en)
  expect(WORKBENCH_CRM_TEXT.zh).toEqual(table.zh)
})

// -- the token ------------------------------------------------------------------

test('signed out: the token leaves the address before anything is asked, is sent once as it is, and its chat opens', async ({
  page,
  backend,
}) => {
  await recordFetches(page)
  const logged: string[] = []
  page.on('console', (message) => logged.push(message.text()))
  arriving(backend)
  await page.goto(`/workbench#crm=${TOKEN}`)

  // Opened at once, without background, though it is not in the list.
  await expect(heading(page)).toHaveText('+60100000999')
  await listed(page)
  expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${CRM_LOGIN}`, `GET ${chatPath(999)}`])
  expect(chatReads(backend, 999)).toEqual([{}])
  await expect(page.getByRole('alert')).toHaveCount(0)

  // Exactly the token, as JSON, with no anti-forgery header.
  const sent = crmCalls(backend)
  expect(sent).toHaveLength(1)
  expect(sent[0].body).toEqual({ token: TOKEN })
  expect(sent[0].headers['content-type']).toBe('application/json')
  expect(sent[0].headers['x-csrf-token']).toBeUndefined()

  // Nowhere else: not the other requests, the address at any of them, the storage or the console.
  const claims = TOKEN.split('.')[1]
  for (const call of backend.calls.filter((each) => each !== sent[0])) {
    expect(JSON.stringify(call)).not.toContain(claims)
  }
  const seen = await fetchedFrom(page)
  expect(seen.length).toBeGreaterThan(2)
  for (const href of seen) expect(href).not.toContain('crm=')
  const kept = await page.evaluate(() =>
    JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage), window.location.href]),
  )
  expect(kept).not.toContain(claims)
  await expect(page).toHaveURL(/\/workbench$/)
  for (const line of logged) expect(line).not.toContain(claims)

  // No entry of the history has it.
  await page.goBack()
  expect(page.url()).not.toContain('crm=')
})

test('another fragment is left as it is, and the page opens as it always did', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  await page.goto('/workbench#somewhere')
  await listed(page)
  expect(page.url()).toMatch(/\/workbench#somewhere$/)
  expect(crmCalls(backend)).toEqual([])
})

test('signed in as the same CRM user: not asked, sent, and its chat opens', async ({ page, backend }) => {
  arriving(backend, { reading: AS_CRM })
  backend.csrfToken = CRM_CSRF
  await page.goto(`/workbench#crm=${TOKEN}`)
  await expect(heading(page)).toHaveText('+60100000999')
  await expect(title(page, CRM_EN.sw_h)).toHaveCount(0)
  expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${CRM_LOGIN}`, `GET ${chatPath(999)}`])
})

const ASKED: { name: string; reading: Reply; token: string; who: string }[] = [
  { name: 'another account, bound to no CRM user', reading: FARAH, token: TOKEN, who: 'farah' },
  {
    name: 'another CRM user',
    reading: { status: 200, body: { ...CRM_SESSION, username: 'farah', crm_user_ref: 'crm-user-0099' } },
    token: TOKEN,
    who: 'farah',
  },
  { name: 'a token whose claims cannot be read', reading: AS_CRM, token: 'not-a-token-at-all', who: USERNAME },
  { name: 'a token naming no one', reading: AS_CRM, token: tokenWith(claimsFor({ sub: '' })), who: USERNAME },
]

for (const { name, reading, token, who } of ASKED) {
  test(`${name}: asked first; switching sends it once, however often pressed`, async ({ page, backend }) => {
    const login = held()
    arriving(backend, { reading, answer: login.reply })
    await page.goto(`/workbench#crm=${token}`)

    await expect(title(page, CRM_EN.sw_h)).toBeVisible()
    await expect(card(page).getByText(CRM_EN.sw_sub.replace('{name}', who), { exact: true })).toBeVisible()
    await expect(card(page).getByText(CRM_EN.sw_care, { exact: true })).toBeVisible()
    await expect(button(page, CRM_EN.sw_stay.replace('{name}', who))).toBeVisible()
    expect(crmCalls(backend)).toEqual([])

    await button(page, CRM_EN.sw_go).dblclick()
    await expect(button(page, CRM_EN.sw_going)).toBeDisabled()
    await expect(button(page, CRM_EN.sw_stay.replace('{name}', who))).toBeDisabled()
    await settle()
    expect(crmCalls(backend)).toHaveLength(1)
    expect(crmCalls(backend)[0].body).toEqual({ token })

    login.release(crmIn(999))
    await expect(heading(page)).toHaveText('+60100000999')
    expect(crmCalls(backend)).toHaveLength(1)
  })

  test(`${name}: staying drops it, and the page opens as it always did`, async ({ page, backend }) => {
    arriving(backend, { reading })
    await page.goto(`/workbench#crm=${token}`)
    await button(page, CRM_EN.sw_stay.replace('{name}', who)).click()
    await listed(page)
    await expect(page.locator('.wb-home-bar .wb-user')).toHaveText(who)
    await expect(chat(page)).toHaveCount(0)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `GET ${SESSION}`])
  })
}

for (const [name, token] of [
  ['empty', ''],
  ['longer than 4096 characters', 'x'.repeat(4097)],
]) {
  test(`a token ${name}, signed out: never sent, the link refused, and Sign in with a password goes to the sign-in`, async ({
    page,
    backend,
  }) => {
    arriving(backend)
    await page.goto(`/workbench#crm=${token}`)
    await expect(title(page, CRM_EN.link_h)).toBeVisible()
    await expect(card(page).getByRole('button')).toHaveCount(1)
    await button(page, CRM_EN.link_in).click()
    await expect(title(page, EN.in_h)).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
    expect(paths(backend)).toEqual([`GET ${SESSION}`])
    await expect(page).toHaveURL(/\/workbench$/)
  })

  test(`a token ${name}, signed in: not asked, never sent, and Go to your inbox opens the inbox`, async ({ page, backend }) => {
    arriving(backend, { reading: FARAH })
    await page.goto(`/workbench#crm=${token}`)
    await expect(title(page, CRM_EN.link_h)).toBeVisible()
    await expect(title(page, CRM_EN.sw_h)).toHaveCount(0)
    await button(page, CRM_EN.link_inbox).click()
    await listed(page)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `GET ${SESSION}`])
  })
}

test('a token of 4096 characters is sent', async ({ page, backend }) => {
  const token = 'x'.repeat(4096)
  arriving(backend, { answer: { status: 401, body: { detail: 'invalid_credentials' } } })
  await page.goto(`/workbench#crm=${token}`)
  await expect(title(page, CRM_EN.link_h)).toBeVisible()
  expect(crmCalls(backend).map((call) => call.body)).toEqual([{ token }])
})

// -- refused --------------------------------------------------------------------------

const REFUSALS: { status: number; detail: string; h: string; sub: string[] }[] = [
  { status: 401, detail: 'invalid_credentials', h: CRM_EN.link_h, sub: [CRM_EN.link_sub, CRM_EN.link_help] },
  { status: 422, detail: 'invalid_request', h: CRM_EN.link_h, sub: [CRM_EN.link_sub, CRM_EN.link_help] },
  { status: 429, detail: 'login_locked', h: CRM_EN.pause_h, sub: [CRM_EN.pause_sub] },
]

for (const { status, detail, h, sub } of REFUSALS) {
  test(`${status} signed out: its card, and the one button goes to the sign-in`, async ({ page, backend }) => {
    arriving(backend, { answer: { status, body: { detail } } })
    await page.goto(`/workbench#crm=${TOKEN}`)
    await expect(title(page, h)).toBeVisible()
    for (const text of sub) await expect(card(page).getByText(text, { exact: true })).toBeVisible()
    await expect(card(page).getByRole('button')).toHaveCount(1)
    await button(page, CRM_EN.link_in).click()
    await expect(title(page, EN.in_h)).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${CRM_LOGIN}`])
  })

  test(`${status} signed in before: its card, and the one button goes back to the inbox`, async ({ page, backend }) => {
    arriving(backend, { reading: FARAH, answer: { status, body: { detail } } })
    await page.goto(`/workbench#crm=${TOKEN}`)
    await button(page, CRM_EN.sw_go).click()
    await expect(title(page, h)).toBeVisible()
    await expect(card(page).getByRole('button')).toHaveCount(1)
    await button(page, CRM_EN.link_inbox).click()
    await listed(page)
    await expect(page.locator('.wb-home-bar .wb-user')).toHaveText('farah')
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${CRM_LOGIN}`, `GET ${SESSION}`])
  })
}

test('the workbench off: on reading the session, nothing sent; on sending it, switched off', async ({ page, backend }) => {
  const state = arriving(backend, { reading: { status: 404, body: { detail: 'Not Found' } } })
  await page.goto(`/workbench#crm=${TOKEN}`)
  await expect(title(page, EN.off_h)).toBeVisible()
  expect(crmCalls(backend)).toEqual([])

  state.reading = SIGNED_OUT
  state.answer = { status: 404, body: { detail: 'Not Found' } }
  await page.goto(`/workbench#crm=${TOKEN}`)
  await expect(title(page, EN.off_h)).toBeVisible()
  expect(crmCalls(backend)).toHaveLength(1)
})

// -- no answer ---------------------------------------------------------------------------

const WITHOUT_REF = Object.fromEntries(Object.entries(CRM_SESSION).filter(([key]) => key !== 'crm_user_ref'))

const LOST: { name: string; answer: Reply }[] = [
  { name: '503', answer: UNREACHABLE },
  { name: 'no network', answer: { offline: true } },
  { name: 'an answer not JSON', answer: { status: 200, text: '<html></html>' } },
  { name: 'an answer without open_conversation', answer: { status: 200, body: CRM_SESSION } },
  { name: 'open_conversation as text', answer: { status: 200, body: { ...CRM_SESSION, open_conversation: '999' } } },
  { name: 'an answer without crm_user_ref', answer: { status: 200, body: { ...WITHOUT_REF, open_conversation: 999 } } },
]

for (const { name, answer } of LOST) {
  test(`${name}, the server having switched: can’t connect, and the retry opens the token’s chat without sending it again`, async ({
    page,
    backend,
  }) => {
    const state = arriving(backend)
    backend.on('POST', CRM_LOGIN, () => {
      state.reading = AS_CRM
      return answer
    })
    await page.goto(`/workbench#crm=${TOKEN}`)
    await expect(title(page, EN.down_h)).toBeVisible()
    await button(page, EN.retry).click()
    await expect(heading(page)).toHaveText('+60100000999')
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${CRM_LOGIN}`, `GET ${SESSION}`, `GET ${chatPath(999)}`])
    expect(chatReads(backend, 999)).toEqual([{}])
  })
}

test('a lost answer, the token naming no chat: the retry stays on the list and says nothing', async ({ page, backend }) => {
  const state = arriving(backend)
  backend.on('POST', CRM_LOGIN, () => {
    state.reading = AS_CRM
    return UNREACHABLE
  })
  await page.goto(`/workbench#crm=${tokenWith(claimsFor({ conv: undefined }))}`)
  await button(page, EN.retry).click()
  await listed(page)
  await expect(chat(page)).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveCount(0)
  expect(crmCalls(backend)).toHaveLength(1)
})

test('a lost answer, someone else still signed in: asked again, though switching was said before', async ({ page, backend }) => {
  arriving(backend, { reading: FARAH, answer: UNREACHABLE })
  await page.goto(`/workbench#crm=${TOKEN}`)
  await button(page, CRM_EN.sw_go).click()
  await expect(title(page, EN.down_h)).toBeVisible()
  await button(page, EN.retry).click()
  await expect(title(page, CRM_EN.sw_h)).toBeVisible()
  expect(crmCalls(backend)).toHaveLength(1)
})

test('no answer within 15 seconds: can’t connect, and the retry sends nothing again', async ({ page, backend }) => {
  await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
  await page.clock.pauseAt(new Date(NOW))
  const state = arriving(backend)
  backend.on('POST', CRM_LOGIN, () => {
    state.reading = AS_CRM
    return new Promise<Reply>(() => {})
  })
  await page.goto(`/workbench#crm=${TOKEN}`)
  await expect.poll(() => crmCalls(backend).length).toBe(1)
  await page.clock.runFor(14_999)
  await settle()
  await expect(title(page, CRM_EN.crm_open)).toBeVisible()
  await page.clock.runFor(1)
  await expect(title(page, EN.down_h)).toBeVisible()
  await button(page, EN.retry).click()
  await expect(heading(page)).toHaveText('+60100000999')
  expect(crmCalls(backend)).toHaveLength(1)
})

// -- in, without the chat ---------------------------------------------------------------

const NOT_OPENED: { name: string; conv: unknown; said: boolean }[] = [
  { name: 'named as text', conv: '999', said: true },
  { name: 'named as a number', conv: 999, said: true },
  { name: 'named with 16 digits', conv: '1000000000000000', said: true },
  { name: 'named as the most the browser holds exactly', conv: '9007199254740991', said: true },
  { name: 'none named', conv: undefined, said: false },
  { name: 'starting with 0', conv: '0999', said: false },
  { name: 'zero', conv: 0, said: false },
  { name: 'not whole', conv: 9.5, said: false },
  { name: 'more than the browser holds exactly', conv: '9007199254740993', said: false },
  { name: 'of 20 digits', conv: '12345678901234567890', said: false },
  { name: 'not a number', conv: 'abc', said: false },
]

for (const { name, conv, said } of NOT_OPENED) {
  test(`no chat given, the token’s ${name}: on the list, ${said ? 'not_opened until a chat is opened' : 'nothing said'}`, async ({
    page,
    backend,
  }) => {
    arriving(backend, { answer: crmIn(null) })
    backend.on('GET', chatPath(103), () => opened(WORKBENCH_ROWS[2]))
    await page.goto(`/workbench#crm=${tokenWith(claimsFor({ conv }))}`)
    await listed(page)
    await expect(chat(page)).toHaveCount(0)
    if (!said) {
      await expect(page.getByRole('alert')).toHaveCount(0)
      return
    }
    const band = page.getByRole('alert')
    await expect(band).toHaveText(CRM_EN.not_opened)
    await expect(band).toHaveClass(/wb-notice-warn/)
    await expect(band).toHaveClass(/wb-notice-strip/)
    await rowOf(page, '+60100000103').click()
    await expect(heading(page)).toHaveText('+60100000103')
    await expect(page.getByRole('alert')).toHaveCount(0)
  })
}

// -- the address changing while open ---------------------------------------------------------

test.describe('a token pasted while the page is open', () => {
  test.beforeEach(async ({ page }) => {
    await page.clock.setFixedTime(new Date(NOW))
  })

  test('starts over as on opening, the words half written not kept, and no way back to it', async ({ page, backend }) => {
    arriving(backend, { reading: AS_CRM })
    backend.csrfToken = CRM_CSRF
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0]))
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await replyBox(page).fill('Half a thought')

    await page.evaluate((token) => {
      window.location.hash = `crm=${token}`
    }, TOKEN)
    await expect(heading(page)).toHaveText('+60100000999')
    await expect(page).toHaveURL(/\/workbench$/)
    expect(crmCalls(backend).map((call) => call.body)).toEqual([{ token: TOKEN }])

    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect(replyBox(page)).toHaveValue('')

    await page.evaluate(() => window.history.back())
    await settle()
    expect(page.url()).not.toContain('crm=')
  })

  test('one come while another is on its way waits for its answer, and then the last one starts over', async ({
    page,
    backend,
  }) => {
    const first = held()
    const state = arriving(backend)
    let count = 0
    backend.on('POST', CRM_LOGIN, async () => {
      count += 1
      const reply = count === 1 ? await first.reply : crmIn(888)
      state.reading = AS_CRM
      return reply
    })
    backend.on('GET', chatPath(888), () => opened(cameFor(USERNAME, 888)))
    const second = tokenWith(claimsFor({ conv: '888', jti: 'made-up-token-two' }))
    await page.goto(`/workbench#crm=${TOKEN}`)
    await expect.poll(() => crmCalls(backend).length).toBe(1)

    await page.evaluate((token) => {
      window.location.hash = `crm=${token}`
    }, second)
    await settle()
    expect(crmCalls(backend)).toHaveLength(1)
    await expect(title(page, CRM_EN.crm_open)).toBeVisible()
    await expect(page).toHaveURL(/\/workbench$/)

    first.release(crmIn(999))
    await expect(heading(page)).toHaveText('+60100000888')
    expect(crmCalls(backend).map((call) => call.body)).toEqual([{ token: TOKEN }, { token: second }])
    expect(chatReads(backend, 999)).toEqual([])
  })
})

// -- an account come from the CRM ---------------------------------------------------------------

test('from 1000 pixels: no Change password for an account from the CRM, nor who is signed in on the chat', async ({
  page,
  backend,
}) => {
  backend.on('GET', SESSION, () => AS_CRM)
  backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0]))
  await page.goto('/workbench')
  await listed(page)
  await expect(button(page, EN.out)).toBeVisible()
  await expect(button(page, EN.ch_h)).toHaveCount(0)
  await rowOf(page, '+60100000101').click()
  await expect(heading(page)).toHaveText('+60100000101')
  await expect(asMe(page)).toHaveCount(0)
})

test('from 1000 pixels: a password account keeps Change password', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  await page.goto('/workbench')
  await listed(page)
  await expect(button(page, EN.ch_h)).toBeVisible()
})

const SIGNED_OUT_BY_SERVER: { name: string; reading: Reply; zh: boolean; said: string }[] = [
  { name: 'an account from the CRM', reading: AS_CRM, zh: false, said: CRM_EN.crm_out },
  { name: 'an account from the CRM, in Chinese', reading: AS_CRM, zh: true, said: CRM_ZH.crm_out },
  { name: 'a password account', reading: SIGNED_IN, zh: false, said: EN.expired },
  { name: 'a password account, in Chinese', reading: SIGNED_IN, zh: true, said: ZH.expired },
]

for (const { name, reading, zh, said } of SIGNED_OUT_BY_SERVER) {
  test(`the session ended, ${name}: the sign-in says so, yellow, where expired is`, async ({ page, backend }) => {
    if (zh) await inChinese(page)
    backend.on('GET', SESSION, () => reading)
    backend.on('GET', CONVERSATIONS, () => ({ status: 401, body: { detail: 'not_authenticated' } }))
    await page.goto('/workbench')
    await expect(title(page, (zh ? ZH : EN).in_h)).toBeVisible()
    const notice = page.getByRole('alert')
    await expect(notice).toHaveText(said)
    await expect(notice).toHaveClass(/wb-notice-warn/)
  })
}

test('an account from the CRM signing out itself: the sign-in says nothing', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => AS_CRM)
  backend.on('DELETE', SESSION, () => DONE)
  backend.csrfToken = CRM_CSRF
  await page.goto('/workbench')
  await listed(page)
  await button(page, EN.out).click()
  await expect(title(page, EN.in_h)).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test.describe('on a 375-pixel phone', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  function accountButton(page: Page, username: string = USERNAME) {
    return page.getByRole('button', { name: `${IN_EN.account}: ${username}`, exact: true })
  }

  test('from the CRM: Opening your chat until it opens over the list, and Back goes to the list', async ({ page, backend }) => {
    const reading = held()
    const login = held()
    arriving(backend, { answer: login.reply })
    backend.on('GET', SESSION, () => reading.reply)
    await page.goto(`/workbench#crm=${TOKEN}`)
    await expect(title(page, CRM_EN.crm_open)).toBeVisible()
    await fitsAcross(page)

    reading.release(SIGNED_OUT)
    await expect.poll(() => crmCalls(backend).length).toBe(1)
    await expect(title(page, CRM_EN.crm_open)).toBeVisible()

    login.release(crmIn(999))
    await expect(heading(page)).toHaveText('+60100000999')
    await expect(asMe(page)).toHaveText(CRM_EN.as_me.replace('{name}', USERNAME))
    await chat(page).getByRole('button', { name: IN_EN.back, exact: true }).click()
    await listed(page)
    await expect(chat(page)).toHaveCount(0)
    // Its row is not in the list: the focus on the filter picked.
    await expect(page.locator('.wb-tabs [aria-pressed="true"]')).toBeFocused()
  })

  test('an account from the CRM: the account menu has no Change password; a password account’s has', async ({
    page,
    backend,
  }) => {
    let reading: Reply = AS_CRM
    backend.on('GET', SESSION, () => reading)
    await page.goto('/workbench')
    await accountButton(page).click()
    const menu = page.getByRole('dialog', { name: IN_EN.account })
    await expect(menu.getByRole('button', { name: EN.out, exact: true })).toBeVisible()
    await expect(menu.getByRole('button', { name: EN.ch_h, exact: true })).toHaveCount(0)
    await fitsAcross(page)

    reading = SIGNED_IN
    await page.goto('/workbench')
    await accountButton(page).click()
    await expect(page.getByRole('dialog', { name: IN_EN.account }).getByRole('button', { name: EN.ch_h, exact: true })).toBeVisible()
  })

  for (const zh of [false, true]) {
    test(`an account from the CRM${zh ? ', in Chinese' : ''}: the chat's header says who is signed in, reading, failed and gone too, cut short`, async ({
      page,
      backend,
    }) => {
      if (zh) await inChinese(page)
      const words = zh ? CRM_ZH : CRM_EN
      const t = zh ? ZH : EN
      const said = words.as_me.replace('{name}', LONG)
      const reading = held()
      let answer: Reply | Promise<Reply> = reading.reply
      backend.on('GET', SESSION, () => ({ status: 200, body: { ...CRM_SESSION, username: LONG } }))
      backend.on('GET', chatPath(103), () => answer)
      backend.on('GET', chatPath(999), () => opened(cameFor(LONG)))
      backend.on('POST', CRM_LOGIN, () => crmIn(999, { ...CRM_SESSION, username: LONG }))
      await page.goto('/workbench')
      await listed(page)

      // Reading: the title is the inbox's, and who is signed in under it.
      await rowOf(page, '+60100000103').click()
      await expect(heading(page)).toHaveText(t.inbox)
      await expect(asMe(page)).toHaveText(said)
      await expect(asMe(page)).toHaveAttribute('title', LONG)
      await expect(asMe(page)).toHaveCSS('text-overflow', 'ellipsis')
      expect(await asMe(page).evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true)
      await fitsAcross(page)

      // Failed, then gone.
      answer = UNREACHABLE
      reading.release(UNREACHABLE)
      await expect(chat(page).getByText(WORKBENCH_INBOX_TEXT[zh ? 'zh' : 'en'].chat_bad, { exact: true })).toBeVisible()
      await expect(heading(page)).toHaveText(t.inbox)
      await expect(asMe(page)).toHaveText(said)
      answer = NOT_FOUND
      await chat(page).getByRole('button', { name: t.retry, exact: true }).click()
      await expect(chat(page).getByText(WORKBENCH_INBOX_TEXT[zh ? 'zh' : 'en'].gone_h, { exact: true })).toBeVisible()
      await expect(heading(page)).toHaveText(t.inbox)
      await expect(asMe(page)).toHaveText(said)
      await fitsAcross(page)

      // Come from the CRM to a chat of theirs: the number, who has it, then who is signed in, last; Hand back fits.
      await page.goto(`/workbench#crm=${TOKEN}`)
      await expect(heading(page)).toHaveText('+60100000999')
      await expect(chat(page).locator('.wb-chat-heads p').last()).toHaveText(said)
      await expect(chat(page).locator('.wb-chat-heads p')).toHaveCount(2)
      const handBack = chat(page).getByRole('button', { name: WORKBENCH_INBOX_TEXT[zh ? 'zh' : 'en'].handback, exact: true })
      await expect(handBack).toBeVisible()
      await oneLine(handBack)
      const box = (await handBack.boundingBox())!
      expect(box.x + box.width).toBeLessThanOrEqual(375)
      await fitsAcross(page)
    })
  }

  test('a password account: no one said on the chat’s header', async ({ page, backend }) => {
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0]))
    await page.goto('/workbench')
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect(asMe(page)).toHaveCount(0)
  })

  // Each card, with a username of 64 characters, in either language.
  const CARDS: { name: string; reading: Reply; answer: Reply | null; buttons: string[] }[] = [
    { name: 'opening', reading: SIGNED_OUT, answer: null, buttons: [] },
    {
      name: 'asked to switch',
      reading: { status: 200, body: { ...WORKBENCH_SESSION, username: LONG } },
      answer: crmIn(999),
      buttons: ['sw_go'],
    },
    {
      name: 'the link refused, signed in',
      reading: { status: 200, body: { ...CRM_SESSION, username: LONG } },
      answer: { status: 401, body: { detail: 'invalid_credentials' } },
      buttons: ['link_inbox'],
    },
    { name: 'the link refused', reading: SIGNED_OUT, answer: { status: 422, body: { detail: 'invalid_request' } }, buttons: ['link_in'] },
    { name: 'paused', reading: SIGNED_OUT, answer: { status: 429, body: { detail: 'login_locked' } }, buttons: ['link_in'] },
  ]

  for (const zh of [false, true]) {
    for (const { name, reading, answer, buttons } of CARDS) {
      test(`${name}${zh ? ', in Chinese' : ''}: nothing scrolls sideways, and the buttons' words stay on one line`, async ({
        page,
        backend,
      }) => {
        if (zh) await inChinese(page)
        const words = zh ? CRM_ZH : CRM_EN
        arriving(backend, { reading, answer: answer ?? new Promise<Reply>(() => {}) })
        await page.goto(`/workbench#crm=${TOKEN}`)
        if (answer === null) {
          await expect.poll(() => crmCalls(backend).length).toBe(1)
          await expect(title(page, words.crm_open)).toBeVisible()
        } else {
          await expect(card(page).getByRole('button').first()).toBeVisible()
        }
        for (const key of buttons) await oneLine(button(page, words[key as keyof typeof words]))
        if (name === 'asked to switch') {
          await expect(button(page, words.sw_stay.replace('{name}', LONG))).toBeVisible()
          await expect(card(page).getByText(words.sw_sub.replace('{name}', LONG), { exact: true })).toBeVisible()
        }
        await fitsAcross(page)
      })
    }
  }
})

// -- the session changed in another tab ---------------------------------------------------------

test.describe('a request refused for its anti-forgery token', () => {
  test.beforeEach(async ({ page }) => {
    await page.clock.setFixedTime(new Date(NOW))
  })

  function replying(backend: FakeBackend) {
    backend.on('POST', `${chatPath(101)}/reply`, () => ({
      status: 200,
      body: { status: 'sent', reply_id: 900, claimed: false, summary: null },
    }))
  }

  function replyCalls(backend: FakeBackend) {
    return backend.calls.filter((call) => call.method === 'POST' && call.path === `${chatPath(101)}/reply`)
  }

  test('the same CRM user: no chat read to check, the words stay, and Send again goes with the new token', async ({
    page,
    backend,
  }) => {
    let reading: Reply = AS_CRM
    backend.on('GET', SESSION, () => reading)
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0]))
    backend.csrfToken = CRM_CSRF
    replying(backend)
    await page.goto('/workbench')
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')

    // Came in again from the CRM in another tab.
    reading = { status: 200, body: { ...CRM_SESSION, csrf_token: NEW_CSRF } }
    backend.csrfToken = NEW_CSRF
    await replyBox(page).fill('Check-in starts at 3 pm.')
    await chat(page).getByRole('button', { name: IN_EN.send, exact: true }).click()
    await replyBox(page).fill('Still writing')
    const resend = chat(page).getByRole('button', { name: IN_EN.resend, exact: true })
    await expect(resend).toBeEnabled()
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `GET ${chatPath(101)}`, `POST ${chatPath(101)}/reply`, `GET ${SESSION}`])
    expect(chatReads(backend, 101)).toEqual([{}])
    await expect(replyBox(page)).toHaveValue('Still writing')

    await resend.click()
    await expect.poll(() => replyCalls(backend).length).toBe(2)
    expect(replyCalls(backend).map((call) => call.headers['x-csrf-token'])).toEqual([CRM_CSRF, NEW_CSRF])
    await expect(replyBox(page)).toHaveValue('Still writing')
  })

  const SOMEONE_ELSE: { name: string; before: Reply; after: object }[] = [
    { name: 'another CRM user', before: AS_CRM, after: { ...CRM_SESSION, crm_user_ref: 'crm-user-0099', csrf_token: NEW_CSRF } },
    { name: 'bound to no CRM user now', before: AS_CRM, after: { ...WORKBENCH_SESSION, csrf_token: NEW_CSRF } },
    { name: 'bound to a CRM user now', before: SIGNED_IN, after: { ...CRM_SESSION, csrf_token: NEW_CSRF } },
  ]

  for (const { name, before, after } of SOMEONE_ELSE) {
    test(`${name}, the same username: the page starts over, the words gone, no chat read to check`, async ({ page, backend }) => {
      let reading: Reply = before
      backend.on('GET', SESSION, () => reading)
      backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0]))
      backend.csrfToken = 'body' in before ? (before.body as { csrf_token: string }).csrf_token : ''
      replying(backend)
      await page.goto('/workbench')
      await rowOf(page, '+60100000101').click()
      await expect(heading(page)).toHaveText('+60100000101')

      reading = { status: 200, body: after }
      backend.csrfToken = NEW_CSRF
      await replyBox(page).fill('Words for the customer')
      await chat(page).getByRole('button', { name: IN_EN.send, exact: true }).click()
      await expect
        .poll(() => paths(backend))
        .toEqual([`GET ${SESSION}`, `GET ${chatPath(101)}`, `POST ${chatPath(101)}/reply`, `GET ${SESSION}`, `GET ${SESSION}`])
      await listed(page)
      await expect(chat(page)).toHaveCount(0)
      await rowOf(page, '+60100000101').click()
      await expect(heading(page)).toHaveText('+60100000101')
      await expect(replyBox(page)).toHaveValue('')
      await expect(page.getByText('Words for the customer')).toHaveCount(0)
      expect(replyCalls(backend)).toHaveLength(1)
    })
  }
})
