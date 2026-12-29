import { readFileSync } from 'node:fs'
import type { Locator, Page } from '@playwright/test'
import { WORKBENCH_TEXT } from '../src/i18n/workbench'
import { WORKBENCH_ASSIGN_TEXT } from '../src/i18n/workbenchAssign'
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
  workbenchUnsent,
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
//
// Since CHAT-TASK-128 the chat open found no longer to be seen (crm-taken,
// crm-taken-phone-zh, chat-gone): alike whichever read or action got the 404
// not_found; the words in the box kept read-only, to be copied, until another
// chat or the list; not read again, nor opened again by itself; a reply on its
// way, the dialogs and the answers that come late.
//
// Since CHAT-TASK-129 the changes asked with `held`, past 200 in turns, and
// their `gone`: the rows taken out, and the chat open among them shown gone.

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

/** Whether the browser is on the entry of the history the page adds while something covers the list (CHAT-TASK-174). */
function onOwnEntry(page: Page): Promise<boolean | 'moving'> {
  return page
    .evaluate(() => JSON.stringify(window.history.state ?? null).includes('workbenchCovered'))
    .catch(() => 'moving' as const)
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

// Since CHAT-TASK-138 a 401 to the changes while the sign-out has no answer, the clock moved by the test.
function changesAsked(backend: FakeBackend): number {
  return backend.calls.filter((call) => call.method === 'GET' && call.path === CHANGES).length
}

/** The page's clock moved on half a second at a time until the changes have been asked once more. */
async function nextRound(page: Page, backend: FakeBackend) {
  const count = changesAsked(backend) + 1
  await expect
    .poll(
      async () => {
        if (changesAsked(backend) < count) await page.clock.runFor(500)
        return changesAsked(backend)
      },
      { timeout: 20_000, intervals: [50] },
    )
    .toBe(count)
}

test.describe('an account from the CRM signing out, the changes answered 401', () => {
  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => AS_CRM)
    backend.csrfToken = CRM_CSRF
  })

  test('while the sign-out has no answer: the sign-in says nothing, nor once it is answered', async ({ page, backend }) => {
    const out = held()
    backend.on('DELETE', SESSION, () => out.reply)
    let changes: Reply = { status: 200, body: workbenchChanges() }
    backend.on('GET', CHANGES, () => changes)
    await page.goto('/workbench')
    await listed(page)

    changes = SIGNED_OUT
    await button(page, EN.out).click()
    await expect.poll(() => backend.calls.some((call) => call.method === 'DELETE')).toBe(true)
    await nextRound(page, backend)
    await expect(title(page, EN.in_h)).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
    const done = page.waitForResponse((each) => each.request().method() === 'DELETE')
    out.release(DONE)
    await done
    await settle()
    await expect(title(page, EN.in_h)).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
  })

  test('after a sign-out not confirmed: the sign-in says crm_out', async ({ page, backend }) => {
    backend.on('DELETE', SESSION, () => UNREACHABLE)
    let changes: Reply = { status: 200, body: workbenchChanges() }
    backend.on('GET', CHANGES, () => changes)
    await page.goto('/workbench')
    await listed(page)

    await button(page, EN.out).click()
    await expect(page.getByRole('alert')).toHaveText(EN.not_out)
    changes = SIGNED_OUT
    await nextRound(page, backend)
    await expect(title(page, EN.in_h)).toBeVisible()
    const notice = page.getByRole('alert')
    await expect(notice).toHaveText(CRM_EN.crm_out)
    await expect(notice).toHaveClass(/wb-notice-warn/)
  })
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

  // -- the browser's back (CHAT-TASK-174) ------------------------------------------

  test('the chat the CRM opened adds no entry to the history: the browser’s back goes where the person came from', async ({
    page,
    backend,
  }) => {
    arriving(backend)
    await page.goto(`/workbench#crm=${TOKEN}`)
    await expect(heading(page)).toHaveText('+60100000999')
    await settle()
    expect(await onOwnEntry(page)).toBe(false)
    await page.goBack()
    await expect(page).toHaveURL('about:blank')
  })

  test('a token pasted with a chat open is taken as before, and no entry of the history keeps it', async ({
    page,
    backend,
  }) => {
    await page.clock.setFixedTime(new Date(NOW))
    arriving(backend, { reading: AS_CRM })
    backend.csrfToken = CRM_CSRF
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0]))
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect.poll(() => onOwnEntry(page)).toBe(true)

    await page.evaluate((token) => {
      window.location.hash = `crm=${token}`
    }, TOKEN)
    await expect(heading(page)).toHaveText('+60100000999')
    await expect(page).toHaveURL(/\/workbench$/)
    expect(crmCalls(backend).map((call) => call.body)).toEqual([{ token: TOKEN }])

    // Back to the list, then out; the token nowhere on the way.
    await page.goBack()
    await expect(chat(page)).toHaveCount(0)
    expect(page.url()).not.toContain('crm=')
    await expect.poll(() => onOwnEntry(page)).toBe(false)
    await listed(page)
    expect(page.url()).not.toContain('crm=')
    await page.goBack()
    await expect(page).toHaveURL('about:blank')
  })

  test('another fragment navigated to with a chat open is not back: the chat stays open', async ({ page, backend }) => {
    await page.clock.setFixedTime(new Date(NOW))
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('GET', chatPath(101), () => opened(WORKBENCH_ROWS[0]))
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect.poll(() => onOwnEntry(page)).toBe(true)

    await page.evaluate(() => {
      window.location.hash = 'somewhere'
    })
    await expect(page).toHaveURL(/\/workbench#somewhere$/)
    await settle()
    await expect(heading(page)).toHaveText('+60100000101')
    expect(crmCalls(backend)).toEqual([])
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

// -- the chat open no longer to be seen (CHAT-TASK-128) ----------------------------------------

test.describe('the chat open no longer to be seen', () => {
  const IN_ZH = WORKBENCH_INBOX_TEXT.zh
  const AS_EN = WORKBENCH_ASSIGN_TEXT.en
  const MINE = WORKBENCH_ROWS[0]
  const MINE_ASSIGNING = { ...MINE, assigning: true }
  const QUEUED = workbenchSummary(101, {
    state: 'requested',
    since: workbenchMoment('14:16'),
    group: { id: 1, name: 'Bookings' },
    queued_at: workbenchMoment('14:16'),
    updated_at: workbenchMoment('14:16'),
    assigning: true,
  })
  const ALEX = { id: 8, username: 'alex', role: 'agent', platform_staff: false, presence: 'online', in_hand: 0, groups: [] }
  const SEE_YOU = { id: 33, name: 'see_you', language: 'ms', body: 'See you soon!', slot_count: 0 }
  const CSRF_REFUSED: Reply = { status: 403, body: { detail: 'csrf_failed' } }
  const KEPT = 'Half a thought'
  const FIRST = 'First words'
  const MEANWHILE = 'Written meanwhile'
  const BOTH = `${FIRST}\n${MEANWHILE}`

  type ChatState = { open: Reply | Promise<Reply>; again: Reply | Promise<Reply> }
  type Changes = { now: object }

  test.beforeEach(async ({ page, backend }) => {
    await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
    await page.clock.pauseAt(new Date(NOW))
    backend.on('GET', SESSION, () => AS_CRM)
    backend.csrfToken = CRM_CSRF
    backend.on('GET', chatPath(103), () => opened(WORKBENCH_ROWS[2]))
  })

  function path(what: string): string {
    return `${chatPath(101)}/${what}`
  }

  function calls(backend: FakeBackend, method: string, what: string) {
    return backend.calls.filter((call) => call.method === method && call.path === path(what))
  }

  function replied(status: 'sent' | 'failed' | 'unknown'): Reply {
    return { status: 200, body: { status, reply_id: 900, claimed: false, summary: null } }
  }

  function refusal(status: number, detail: string): Reply {
    return { status, body: { detail, summary: null } }
  }

  /** The chat 101 read as `open` says, and with background as `again` says, each as it is when asked. */
  function chatOf(backend: FakeBackend, summary: WorkbenchSummary = MINE): ChatState {
    const state: ChatState = { open: opened(summary), again: opened(summary) }
    backend.on('GET', chatPath(101), (request) =>
      new URL(request.url()).searchParams.get('background') === '1' ? state.again : state.open,
    )
    return state
  }

  function changing(backend: FakeBackend): Changes {
    const answer: Changes = { now: workbenchChanges() }
    backend.on('GET', CHANGES, () => ({ status: 200, body: answer.now }))
    return answer
  }

  function asks(backend: FakeBackend): number {
    return backend.calls.filter((call) => call.method === 'GET' && call.path === CHANGES).length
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
  }

  /** Found gone by the read the changes lead to, once they give it changed. */
  async function goneByChanges(page: Page, backend: FakeBackend, changes: Changes, state: ChatState, summary = MINE) {
    state.again = NOT_FOUND
    changes.now = workbenchChanges({ conversations: [{ ...summary, updated_at: workbenchMoment('14:50') }] })
    await nextAsk(page, backend)
    changes.now = workbenchChanges()
  }

  /** The changes give it again, later: its row back in the list. */
  async function backAgain(page: Page, backend: FakeBackend, changes: Changes) {
    changes.now = workbenchChanges({ conversations: [{ ...MINE, updated_at: workbenchMoment('14:55') }] })
    await nextAsk(page, backend)
    changes.now = workbenchChanges()
    await expect(rowOf(page, '+60100000101')).toBeVisible()
  }

  async function openMine(page: Page) {
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
  }

  function boxOf(page: Page, zh = false) {
    return chat(page).getByRole('textbox', { name: (zh ? IN_ZH : IN_EN).write, exact: true })
  }

  function goneTitle(page: Page, zh = false) {
    return chat(page).getByRole('heading', { name: (zh ? IN_ZH : IN_EN).gone_h, exact: true })
  }

  /** crm-taken: gone_h and gone_sub, and under them the words, read-only, `kept_text` above and Copy text alone below. */
  async function kept(page: Page, text: string, zh = false) {
    const words = zh ? IN_ZH : IN_EN
    await expect(goneTitle(page, zh)).toBeVisible()
    await expect(chat(page).getByText(words.gone_sub, { exact: true })).toBeVisible()
    await expect(chat(page).locator('.wb-composer .wb-compose-note')).toHaveText((zh ? CRM_ZH : CRM_EN).kept_text)
    await expect(boxOf(page, zh)).toHaveValue(text)
    await expect(boxOf(page, zh)).toHaveAttribute('readonly', '')
    await expect(chat(page).locator('.wb-composer').getByRole('button')).toHaveText([words.copy])
    await expect(chat(page).locator('.wb-thread')).toHaveCount(0)
    await expect(page.getByRole('dialog')).toHaveCount(0)
  }

  /** Sent and held back until released, the first reply. */
  async function sendHeld(page: Page, backend: FakeBackend): Promise<Held> {
    const slow = held()
    backend.on('POST', path('reply'), () => slow.reply)
    await boxOf(page).fill(FIRST)
    await button(page, IN_EN.send).click()
    await expect.poll(() => calls(backend, 'POST', 'reply').length).toBe(1)
    return slow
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

  interface Ctx {
    page: Page
    backend: FakeBackend
    state: ChatState
    changes: Changes
  }

  async function moving(page: Page, verb: 'transfer' | 'assign') {
    await button(page, verb === 'assign' ? AS_EN.assign : AS_EN.transfer).click()
    const dialog = page.getByRole('dialog', { name: verb === 'assign' ? AS_EN.assign_h : AS_EN.transfer_h, exact: true })
    await dialog.locator('.wb-pick').filter({ hasText: 'alex' }).click()
    await dialog.locator('.wb-ends .wb-send').click()
  }

  const ACTIONS: { name: string; summary?: WorkbenchSummary; supervisor?: boolean; act: (ctx: Ctx) => Promise<void> }[] = [
    {
      name: 'reading it',
      act: async ({ page, state }) => {
        await rowOf(page, '+60100000103').click()
        await expect(heading(page)).toHaveText('+60100000103')
        state.open = NOT_FOUND
        await rowOf(page, '+60100000101').click()
      },
    },
    { name: 'reading it again', act: ({ page, backend, changes, state }) => goneByChanges(page, backend, changes, state) },
    {
      name: 'reading its templates',
      act: async ({ page, backend }) => {
        backend.on('GET', path('templates'), () => NOT_FOUND)
        await button(page, IN_EN.use_tpl).click()
      },
    },
    {
      name: 'sending a reply',
      act: async ({ page, backend }) => {
        backend.on('POST', path('reply'), () => NOT_FOUND)
        await button(page, IN_EN.send).click()
      },
    },
    {
      name: 'sending a template',
      act: async ({ page, backend }) => {
        backend.on('GET', path('templates'), () => ({ status: 200, body: { templates: [SEE_YOU] } }))
        backend.on('POST', path('template'), () => NOT_FOUND)
        await button(page, IN_EN.use_tpl).click()
        await page.getByRole('dialog', { name: IN_EN.tpl_h, exact: true }).getByRole('button', { name: IN_EN.tpl_send }).click()
      },
    },
    {
      name: 'handing back',
      act: async ({ page, backend }) => {
        backend.on('POST', path('handback'), () => NOT_FOUND)
        await button(page, IN_EN.handback).click()
      },
    },
    {
      name: 'taking it',
      summary: QUEUED,
      act: async ({ page, backend }) => {
        backend.on('POST', path('claim'), () => NOT_FOUND)
        await button(page, AS_EN.take).click()
      },
    },
    {
      name: 'transferring it',
      summary: MINE_ASSIGNING,
      act: async ({ page, backend }) => {
        backend.on('POST', path('transfer'), () => NOT_FOUND)
        await moving(page, 'transfer')
      },
    },
    {
      name: 'assigning it',
      summary: MINE_ASSIGNING,
      supervisor: true,
      act: async ({ page, backend }) => {
        backend.on('POST', path('assign'), () => NOT_FOUND)
        await moving(page, 'assign')
      },
    },
  ]

  for (const { name, summary, supervisor, act } of ACTIONS) {
    test(`${name} answered 404 not_found: crm-taken as for any other, and its row leaves the list`, async ({ page, backend }) => {
      if (supervisor) backend.on('GET', SESSION, () => ({ status: 200, body: { ...CRM_SESSION, role: 'supervisor' } }))
      backend.on('GET', '/api/workbench/team', { members: [ALEX] })
      const state = chatOf(backend, summary)
      const changes = changing(backend)
      await openMine(page)
      await boxOf(page).fill(KEPT)
      await act({ page, backend, state, changes })
      await kept(page, KEPT)
      await expect(rowOf(page, '+60100000101')).toHaveCount(0)
    })
  }

  test('a 404 of another kind is not "no longer to be seen": the chat could not be opened', async ({ page, backend }) => {
    const state = chatOf(backend)
    state.open = { status: 404, body: { detail: 'Not Found' } }
    await page.goto('/workbench')
    await listed(page)
    await rowOf(page, '+60100000101').click()
    await expect(chat(page).getByText(IN_EN.chat_bad, { exact: true })).toBeVisible()
    await expect(goneTitle(page)).toHaveCount(0)
    await expect(rowOf(page, '+60100000101')).toBeVisible()
  })

  test('crm-taken copies the words whole; another chat is as always, chat-gone with the box empty, and the words gone with the chat left', async ({
    page,
    backend,
  }) => {
    await recordClipboard(page)
    chatOf(backend)
    const changes = changing(backend)
    backend.on('POST', path('handback'), () => NOT_FOUND)
    backend.on('GET', chatPath(104), () => NOT_FOUND)
    await openMine(page)
    const words = 'Check-in is from 3 pm.\nI’ll let the front desk know.'
    await boxOf(page).fill(words)
    await button(page, IN_EN.handback).click()
    await kept(page, words)
    await button(page, IN_EN.copy).click()
    await expect.poll(() => page.evaluate(() => (window as unknown as { copied: string[] }).copied)).toEqual([words])

    await rowOf(page, '+60100000103').click()
    await expect(heading(page)).toHaveText('+60100000103')
    await expect(boxOf(page)).toHaveValue('')
    await expect(boxOf(page)).toBeEditable()
    await expect(goneTitle(page)).toHaveCount(0)

    // Nothing in the box: chat-gone, no box and no button.
    await rowOf(page, '+60100000104').click()
    await expect(goneTitle(page)).toBeVisible()
    await expect(chat(page).locator('textarea')).toHaveCount(0)
    await expect(chat(page).getByRole('button')).toHaveCount(0)

    await backAgain(page, backend, changes)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect(boxOf(page)).toHaveValue('')
    await expect(boxOf(page)).toBeEditable()
  })

  test('gone, it is read no more; given again, its row is back but it opens only when clicked, the words there to send', async ({
    page,
    backend,
  }) => {
    const state = chatOf(backend)
    const changes = changing(backend)
    backend.on('POST', path('reply'), () => replied('sent'))
    await openMine(page)
    await boxOf(page).fill(KEPT)
    await goneByChanges(page, backend, changes, state)
    await kept(page, KEPT)
    await expect(rowOf(page, '+60100000101')).toHaveCount(0)
    for (let round = 0; round < 3; round += 1) await nextAsk(page, backend)
    await page.clock.runFor(20_000)
    await settle()
    expect(chatReads(backend, 101)).toEqual([{}, { background: '1' }])

    await backAgain(page, backend, changes)
    await settle()
    await kept(page, KEPT)
    expect(chatReads(backend, 101)).toEqual([{}, { background: '1' }])

    state.open = opened(MINE)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    expect(chatReads(backend, 101)).toEqual([{}, { background: '1' }, {}])
    await expect(boxOf(page)).toHaveValue(KEPT)
    await expect(boxOf(page)).toBeEditable()
    await boxOf(page).press('End')
    await boxOf(page).pressSequentially('.')
    await button(page, IN_EN.send).click()
    await expect.poll(() => calls(backend, 'POST', 'reply').map((call) => (call.body as { text: string }).text)).toEqual([`${KEPT}.`])
  })

  test('the focus in the box stays in it, read-only', async ({ page, backend }) => {
    chatOf(backend)
    backend.on('POST', path('reply'), () => NOT_FOUND)
    await openMine(page)
    await boxOf(page).fill(KEPT)
    await boxOf(page).press('Control+Enter')
    await kept(page, KEPT)
    await expect(boxOf(page)).toBeFocused()
  })

  test('a box come once the chat was shown gone does not take the focus', async ({ page, backend }) => {
    chatOf(backend)
    backend.on('POST', path('handback'), () => NOT_FOUND)
    await openMine(page)
    const slow = await sendHeld(page, backend)
    await button(page, IN_EN.handback).click()
    await expect(goneTitle(page)).toBeVisible()
    await expect(chat(page).locator('textarea')).toHaveCount(0)
    const filter = page.locator('.wb-tabs [aria-pressed="true"]')
    await filter.focus()
    slow.release(replied('failed'))
    await kept(page, FIRST)
    await expect(filter).toBeFocused()
  })

  // A reply on its way when the chat is found gone (by handing back, answered 404):
  // `back`, its words back in the box; `never`, never taken, so still there once opened again.
  const ON_ITS_WAY: { name: string; answer: Reply; back: boolean; never: boolean }[] = [
    { name: '200 sent', answer: replied('sent'), back: false, never: false },
    { name: '200 failed', answer: replied('failed'), back: true, never: false },
    { name: '200 unknown', answer: replied('unknown'), back: true, never: false },
    { name: '409 reply_pending', answer: refusal(409, 'reply_pending'), back: true, never: false },
    { name: '409 reply_unknown', answer: refusal(409, 'reply_unknown'), back: true, never: false },
    { name: '404 not_found, the key sent the first time', answer: NOT_FOUND, back: true, never: true },
    { name: 'no answer', answer: { offline: true }, back: true, never: false },
  ]

  for (const { name, answer, back, never } of ON_ITS_WAY) {
    test(`a reply on its way, answered ${name} once the chat was found gone: the box as it should be, and opened again`, async ({
      page,
      backend,
    }) => {
      const state = chatOf(backend)
      const changes = changing(backend)
      backend.on('POST', path('handback'), () => NOT_FOUND)
      await openMine(page)
      const slow = await sendHeld(page, backend)
      await boxOf(page).fill(MEANWHILE)
      await button(page, IN_EN.handback).click()
      await kept(page, MEANWHILE)

      slow.release(answer)
      await kept(page, back ? BOTH : MEANWHILE)
      await settle()
      await kept(page, back ? BOTH : MEANWHILE)

      // Opened again: words that may have gone leave the box, the chat's word for them shown instead.
      const { key } = calls(backend, 'POST', 'reply')[0].body as { key: string }
      const given = back && !never ? [workbenchUnsent(1, { idempotency_key: key, body: FIRST, created_at: NOW })] : []
      state.open = { status: 200, body: { ...workbenchDetail(MINE, WORKBENCH_MESSAGES), unsent: given } }
      await backAgain(page, backend, changes)
      await rowOf(page, '+60100000101').click()
      await expect(heading(page)).toHaveText('+60100000101')
      await expect(boxOf(page)).toBeEditable()
      await expect(boxOf(page)).toHaveValue(never ? BOTH : MEANWHILE)
      await expect(chat(page).locator('.wb-unsent .wb-bubble')).toHaveText(given.map(() => FIRST))
      expect(calls(backend, 'POST', 'reply')).toHaveLength(1)
    })
  }

  test('a reply on its way answered 403 csrf_failed: the same CRM user, the words back, still there opened again, and sent', async ({
    page,
    backend,
  }) => {
    const state = chatOf(backend)
    const changes = changing(backend)
    backend.on('POST', path('handback'), () => NOT_FOUND)
    await openMine(page)
    const slow = await sendHeld(page, backend)
    await boxOf(page).fill(MEANWHILE)
    await button(page, IN_EN.handback).click()
    await kept(page, MEANWHILE)
    slow.release(CSRF_REFUSED)
    await kept(page, BOTH)
    // Checked by the CRM user, no chat read for it.
    expect(backend.calls.filter((call) => call.method === 'GET' && call.path === SESSION)).toHaveLength(2)
    expect(chatReads(backend, 101)).toEqual([{}])

    state.open = opened(MINE)
    await backAgain(page, backend, changes)
    await rowOf(page, '+60100000101').click()
    await expect(boxOf(page)).toHaveValue(BOTH)
    backend.on('POST', path('reply'), () => replied('sent'))
    await button(page, IN_EN.send).click()
    await expect.poll(() => calls(backend, 'POST', 'reply').length).toBe(2)
    expect((calls(backend, 'POST', 'reply')[1].body as { text: string }).text).toBe(BOTH)
  })

  test('a reply sent before under its key, then answered 404: in the box while shown gone, not once opened again', async ({
    page,
    backend,
  }) => {
    const state = chatOf(backend)
    const changes = changing(backend)
    backend.on('POST', path('handback'), () => NOT_FOUND)
    const answer: { now: Reply | Promise<Reply> } = { now: { offline: true } }
    backend.on('POST', path('reply'), () => answer.now)
    await openMine(page)
    await boxOf(page).fill(FIRST)
    await button(page, IN_EN.send).click()
    const resend = button(page, IN_EN.resend)
    await expect(resend).toBeVisible()
    const slow = held()
    answer.now = slow.reply
    await resend.click()
    await expect.poll(() => calls(backend, 'POST', 'reply').length).toBe(2)
    await button(page, IN_EN.handback).click()
    await expect(goneTitle(page)).toBeVisible()
    slow.release(NOT_FOUND)
    await kept(page, FIRST)

    const { key } = calls(backend, 'POST', 'reply')[0].body as { key: string }
    const given = [workbenchUnsent(1, { idempotency_key: key, body: FIRST, created_at: NOW })]
    state.open = { status: 200, body: { ...workbenchDetail(MINE, WORKBENCH_MESSAGES), unsent: given } }
    await backAgain(page, backend, changes)
    await rowOf(page, '+60100000101').click()
    await expect(heading(page)).toHaveText('+60100000101')
    await expect(boxOf(page)).toHaveValue('')
    await expect(chat(page).locator('.wb-unsent .wb-bubble')).toHaveText([FIRST])
  })

  // The answer to a reply on its way coming once another chat was opened, or this one opened again.
  const LATE: { name: string; reopen: boolean; answer: Reply; box: string }[] = [
    { name: 'another chat opened, then answered failed', reopen: false, answer: replied('failed'), box: '' },
    { name: 'another chat opened, then answered 404', reopen: false, answer: NOT_FOUND, box: '' },
    { name: 'opened again, then answered failed', reopen: true, answer: replied('failed'), box: '' },
    { name: 'opened again, then answered no answer', reopen: true, answer: { offline: true }, box: '' },
    { name: 'opened again, then answered 404, the key sent the first time', reopen: true, answer: NOT_FOUND, box: FIRST },
    { name: 'opened again, then answered csrf_failed, the key sent the first time', reopen: true, answer: CSRF_REFUSED, box: FIRST },
  ]

  for (const { name, reopen, answer, box } of LATE) {
    test(`a reply on its way, ${name}: ${box ? 'its words in the box' : 'nothing put in the box'}`, async ({ page, backend }) => {
      const state = chatOf(backend)
      const changes = changing(backend)
      backend.on('POST', path('handback'), () => NOT_FOUND)
      await openMine(page)
      const slow = await sendHeld(page, backend)
      await button(page, IN_EN.handback).click()
      await expect(goneTitle(page)).toBeVisible()
      state.open = opened(MINE)
      if (reopen) {
        await backAgain(page, backend, changes)
        await rowOf(page, '+60100000101').click()
        await expect(heading(page)).toHaveText('+60100000101')
      } else {
        await rowOf(page, '+60100000103').click()
        await expect(heading(page)).toHaveText('+60100000103')
      }
      slow.release(answer)
      await settle()
      if (!reopen) {
        await expect(boxOf(page)).toHaveValue('')
        await backAgain(page, backend, changes)
        await rowOf(page, '+60100000101').click()
        await expect(heading(page)).toHaveText('+60100000101')
      }
      await expect(boxOf(page)).toBeEditable()
      await expect(boxOf(page)).toHaveValue(box)
      await expect(goneTitle(page)).toHaveCount(0)
      await expect(chat(page).locator('.wb-unsent')).toHaveCount(0)
      await expect(rowOf(page, '+60100000101')).toBeVisible()
    })
  }

  // The dialogs open on the chat when it is found gone.
  const DIALOGS: { name: string; open: (page: Page, backend: FakeBackend) => Promise<Held | null> }[] = [
    {
      name: 'choosing a template',
      open: async (page) => {
        await button(page, IN_EN.use_tpl).click()
        await expect(page.getByRole('dialog', { name: IN_EN.tpl_h, exact: true })).toBeVisible()
        return null
      },
    },
    {
      name: 'choosing a colleague',
      open: async (page) => {
        await button(page, AS_EN.transfer).click()
        await expect(page.getByRole('dialog', { name: AS_EN.transfer_h, exact: true })).toBeVisible()
        return null
      },
    },
    {
      name: 'transferring, the answer to come',
      open: async (page, backend) => {
        const slow = held()
        backend.on('POST', path('transfer'), () => slow.reply)
        await moving(page, 'transfer')
        await expect.poll(() => calls(backend, 'POST', 'transfer').length).toBe(1)
        return slow
      },
    },
  ]

  for (const { name, open } of DIALOGS) {
    test(`${name}: the dialog closes, and an answer come later changes nothing`, async ({ page, backend }) => {
      backend.on('GET', path('templates'), () => ({ status: 200, body: { templates: [SEE_YOU] } }))
      backend.on('GET', '/api/workbench/team', { members: [ALEX] })
      const state = chatOf(backend, MINE_ASSIGNING)
      const changes = changing(backend)
      await openMine(page)
      const slow = await open(page, backend)
      await goneByChanges(page, backend, changes, state, MINE_ASSIGNING)
      await expect(goneTitle(page)).toBeVisible()
      await expect(page.getByRole('dialog')).toHaveCount(0)
      if (slow === null) return
      const alexHas = { ...MINE_ASSIGNING, assignee: { id: 8, name: 'alex' }, updated_at: workbenchMoment('15:00') }
      slow.release({ status: 200, body: { summary: alexHas } })
      await settle()
      await expect(goneTitle(page)).toBeVisible()
      await expect(rowOf(page, '+60100000101')).toHaveCount(0)
      await expect(page.locator('.wb-notice')).toHaveCount(0)
    })
  }

  test('transferring, answered 401 once the chat was found gone: the sign-in, as ever', async ({ page, backend }) => {
    backend.on('GET', '/api/workbench/team', { members: [ALEX] })
    const state = chatOf(backend, MINE_ASSIGNING)
    const changes = changing(backend)
    const slow = held()
    backend.on('POST', path('transfer'), () => slow.reply)
    await openMine(page)
    await moving(page, 'transfer')
    await expect.poll(() => calls(backend, 'POST', 'transfer').length).toBe(1)
    await goneByChanges(page, backend, changes, state, MINE_ASSIGNING)
    await expect(goneTitle(page)).toBeVisible()
    slow.release(SIGNED_OUT)
    await expect(title(page, EN.in_h)).toBeVisible()
    await expect(page.getByRole('alert')).toHaveText(CRM_EN.crm_out)
  })

  test('words read-only because someone else got there first stay, as crm-taken', async ({ page, backend }) => {
    const alexHas = { ...MINE_ASSIGNING, assignee: { id: 8, name: 'alex' }, updated_at: workbenchMoment('14:30') }
    const state = chatOf(backend, MINE_ASSIGNING)
    const changes = changing(backend)
    backend.on('POST', path('reply'), () => ({ status: 409, body: { detail: 'not_holder', summary: alexHas } }))
    await openMine(page)
    const words = 'Words for the customer'
    await boxOf(page).fill(words)
    await button(page, IN_EN.send).click()
    await expect(chat(page).getByText(IN_EN.taken.replace('{name}', 'alex'), { exact: true })).toBeVisible()
    await expect(boxOf(page)).toHaveAttribute('readonly', '')
    await goneByChanges(page, backend, changes, state, alexHas)
    await kept(page, words)
    await expect(chat(page).getByText(IN_EN.taken.replace('{name}', 'alex'), { exact: true })).toHaveCount(0)
  })

  // -- told by the changes (CHAT-TASK-129) -------------------------------------------------------

  test.describe('told by the changes', () => {
    // Number 1 does not assign chats, number 2 does.
    const ONE_ASSIGNING = [
      { id: 1, display_number: '60100000001', assignment_enabled: false },
      { id: 2, display_number: '60100000002', assignment_enabled: true },
    ]
    const ON_ONE = '101,102,103,106,107,105'

    function changesAsked(backend: FakeBackend): Record<string, string>[] {
      return backend.calls.filter((call) => call.method === 'GET' && call.path === CHANGES).map((call) => call.query)
    }

    /** The `held` of each round asked, null where none was given. */
    function heldOf(backend: FakeBackend): (string | null)[] {
      return changesAsked(backend).map((query) => query.held ?? null)
    }

    /** `from` down to `to`, both included. */
    function down(from: number, to: number): number[] {
      return Array.from({ length: from - to + 1 }, (_, index) => from - index)
    }

    function listRows(page: Page) {
      return page.locator('.wb-rows li')
    }

    test('held: the chat open first, though not in the list, and the rows on a number that does not assign, each once; not one shown gone', async ({
      page,
      backend,
    }) => {
      backend.on('GET', CONVERSATIONS, { ...WORKBENCH_LIST, channels: ONE_ASSIGNING })
      arriving(backend)
      backend.on('GET', chatPath(104), () => opened(WORKBENCH_ROWS[3]))
      const changes = changing(backend)
      await page.goto(`/workbench#crm=${TOKEN}`)
      await expect(heading(page)).toHaveText('+60100000999')
      await listed(page)

      // 999 said gone: shown gone, and held no more.
      changes.now = workbenchChanges({ gone: [999] })
      await nextAsk(page, backend)
      await expect(goneTitle(page)).toBeVisible()
      changes.now = workbenchChanges()
      await nextAsk(page, backend)

      // 104 is on the number that assigns: not held, open or not.
      await rowOf(page, '+60100000104').click()
      await expect(heading(page)).toHaveText('+60100000104')
      await nextAsk(page, backend)
      // 103 open: first, and once.
      await rowOf(page, '+60100000103').click()
      await expect(heading(page)).toHaveText('+60100000103')
      await nextAsk(page, backend)
      expect(heldOf(backend)).toEqual([`999,${ON_ONE}`, ON_ONE, ON_ONE, '103,101,102,106,107,105'])
    })

    for (const [channel, given] of [
      [2, false],
      [3, true],
    ] as const) {
      test(`the chat open, not in the list, on ${given ? 'a number the list does not name: held' : 'a number that assigns: not held'}`, async ({
        page,
        backend,
      }) => {
        backend.on('GET', CONVERSATIONS, { ...WORKBENCH_LIST, channels: ONE_ASSIGNING })
        arriving(backend)
        backend.on('GET', chatPath(999), () => opened({ ...cameFor(), channel_id: channel }))
        changing(backend)
        await page.goto(`/workbench#crm=${TOKEN}`)
        await expect(heading(page)).toHaveText('+60100000999')
        await listed(page)
        await nextAsk(page, backend)
        expect(heldOf(backend)).toEqual([given ? `999,${ON_ONE}` : ON_ONE])
      })
    }

    test('none to hold, every number assigning chats: held not given, the chat open or not', async ({ page, backend }) => {
      const channels = WORKBENCH_LIST.channels.map((each) => ({ ...each, assignment_enabled: true }))
      backend.on('GET', CONVERSATIONS, { ...WORKBENCH_LIST, channels })
      backend.on('GET', chatPath(104), () => opened(WORKBENCH_ROWS[3]))
      changing(backend)
      await page.goto('/workbench')
      await listed(page)
      await nextAsk(page, backend)
      await rowOf(page, '+60100000104').click()
      await expect(heading(page)).toHaveText('+60100000104')
      await nextAsk(page, backend)
      expect(changesAsked(backend).map((query) => Object.keys(query))).toEqual([['since'], ['since']])
    })

    test('more than 200: the chat open every time, the rest in turns, through a reordering, rows taken out and a round failed', async ({
      page,
      backend,
    }) => {
      const many = down(1250, 1001).map((id) => workbenchSummary(id))
      backend.on('GET', CONVERSATIONS, { ...WORKBENCH_LIST, conversations: many })
      backend.on('GET', chatPath(1100), () => opened(workbenchSummary(1100)))
      const answers: Reply[] = [
        {
          status: 200,
          body: workbenchChanges({
            conversations: [workbenchSummary(1010, { last_message_at: workbenchMoment('14:30'), updated_at: workbenchMoment('14:30') })],
            gone: [1200, 1060],
          }),
        },
        UNREACHABLE,
      ]
      backend.on('GET', CHANGES, () => answers.shift() ?? { status: 200, body: workbenchChanges() })
      await page.goto('/workbench')
      await rowOf(page, '+601000001100').click()
      await expect(heading(page)).toHaveText('+601000001100')

      await nextAsk(page, backend)
      await expect(listRows(page).first()).toContainText('+601000001010')
      await expect(rowOf(page, '+601000001200')).toHaveCount(0)
      await expect(rowOf(page, '+601000001060')).toHaveCount(0)
      // The second fails; the third gives the same again; the fourth starts a new lap.
      for (let round = 0; round < 3; round += 1) await nextAsk(page, backend)

      const given = heldOf(backend).map((each) => each!.split(',').map(Number))
      expect(given).toHaveLength(4)
      for (const each of given) {
        expect(each.length).toBeLessThanOrEqual(200)
        expect(each[0]).toBe(1100)
        expect(new Set(each).size).toBe(each.length)
      }
      expect(given[0]).toEqual([1100, ...down(1250, 1101), ...down(1099, 1051)])
      // Only those left of the lap, in the list's order now: 1010 first.
      const rest = [1100, 1010, ...down(1050, 1011), ...down(1009, 1001)]
      expect(given[1]).toEqual(rest)
      expect(given[2]).toEqual(rest)
      expect(new Set([...given[0], ...given[1]]).size).toBe(250)
      expect(given[3]).toEqual(
        [
          1100,
          1010,
          ...down(1250, 1201),
          ...down(1199, 1101),
          ...down(1099, 1061),
          ...down(1059, 1011),
          ...down(1009, 1001),
        ].slice(0, 200),
      )
    })

    test('gone: its rows leave the list, the chat open not among them stays; a too_many round too; an answer without it fails', async ({
      page,
      backend,
    }) => {
      chatOf(backend)
      const changes = changing(backend)
      const whole: { now: Reply | Promise<Reply> } = { now: { status: 200, body: WORKBENCH_LIST } }
      backend.on('GET', CONVERSATIONS, () => whole.now)
      await openMine(page)

      changes.now = workbenchChanges({ gone: [103, 104] })
      await nextAsk(page, backend)
      await expect(rowOf(page, '+60100000103')).toHaveCount(0)
      await expect(rowOf(page, '+60100000104')).toHaveCount(0)
      await expect(listRows(page)).toHaveCount(5)
      await expect(heading(page)).toHaveText('+60100000101')
      await expect(goneTitle(page)).toHaveCount(0)

      // too_many: taken out before the list is read whole again.
      const slow = held()
      whole.now = slow.reply
      changes.now = workbenchChanges({ too_many: true, gone: [102] })
      await nextAsk(page, backend)
      changes.now = workbenchChanges()
      await expect(rowOf(page, '+60100000102')).toHaveCount(0)
      await expect(listRows(page)).toHaveCount(4)
      const left = { ...WORKBENCH_LIST, conversations: WORKBENCH_ROWS.filter((row) => ![102, 103, 104].includes(row.id)) }
      whole.now = { status: 200, body: left }
      slow.release({ status: 200, body: left })
      await expect(listRows(page)).toHaveCount(4)
      await expect(heading(page)).toHaveText('+60100000101')

      // No gone, then one not of ids: two failures, the band up, and nothing of them merged.
      const later = { ...WORKBENCH_ROWS[6], last_message_at: workbenchMoment('14:50'), updated_at: workbenchMoment('14:50') }
      changes.now = { ...workbenchChanges({ conversations: [later] }), gone: undefined }
      await nextAsk(page, backend)
      changes.now = { ...workbenchChanges({ conversations: [later] }), gone: ['106'] }
      await nextAsk(page, backend)
      await expect(page.getByText(IN_EN.lost, { exact: true })).toBeVisible()
      await expect(listRows(page).first()).toContainText('+60100000101')
      changes.now = workbenchChanges()
      await nextAsk(page, backend)
      await expect(page.getByText(IN_EN.lost, { exact: true })).toHaveCount(0)
    })

    for (const words of [KEPT, '']) {
      test(`the chat open said gone, ${words ? 'words in its box: crm-taken' : 'its box empty: chat-gone'}; given back, its row returns and opens when clicked`, async ({
        page,
        backend,
      }) => {
        chatOf(backend)
        const changes = changing(backend)
        await openMine(page)
        if (words) await boxOf(page).fill(words)
        changes.now = workbenchChanges({ gone: [101] })
        await nextAsk(page, backend)
        changes.now = workbenchChanges()
        if (words) await kept(page, words)
        else {
          await expect(goneTitle(page)).toBeVisible()
          await expect(chat(page).locator('textarea')).toHaveCount(0)
        }
        await expect(rowOf(page, '+60100000101')).toHaveCount(0)
        await nextAsk(page, backend)
        expect(heldOf(backend)[1]?.split(',')).not.toContain('101')

        await backAgain(page, backend, changes)
        await settle()
        await expect(goneTitle(page)).toBeVisible()
        await rowOf(page, '+60100000101').click()
        await expect(heading(page)).toHaveText('+60100000101')
        await expect(boxOf(page)).toHaveValue(words)
        await expect(boxOf(page)).toBeEditable()
        expect(chatReads(backend, 101).filter((query) => query.background === undefined)).toHaveLength(2)
      })
    }

    test('an answer come once another chat was opened closes only the one it says', async ({ page, backend }) => {
      chatOf(backend)
      const slow = held()
      const answers: Promise<Reply>[] = [slow.reply]
      backend.on('GET', CHANGES, () => answers.shift() ?? { status: 200, body: workbenchChanges() })
      await openMine(page)
      await nextAsk(page, backend)
      expect(heldOf(backend)[0]?.split(',')[0]).toBe('101')
      await rowOf(page, '+60100000103').click()
      await expect(heading(page)).toHaveText('+60100000103')
      slow.release({ status: 200, body: workbenchChanges({ gone: [101] }) })
      await expect(rowOf(page, '+60100000101')).toHaveCount(0)
      await settle()
      await expect(heading(page)).toHaveText('+60100000103')
      await expect(goneTitle(page)).toHaveCount(0)
    })
  })

  test.describe('on a 375-pixel phone', () => {
    test.use({ viewport: { width: 375, height: 812 } })

    for (const zh of [false, true]) {
      test(`crm-taken${zh ? ', in Chinese' : ''}: Back, the inbox's title and who is signed in; nothing scrolls sideways, Copy text on one line`, async ({
        page,
        backend,
      }) => {
        if (zh) await inChinese(page)
        const t = zh ? ZH : EN
        const words = zh ? IN_ZH : IN_EN
        backend.on('GET', SESSION, () => ({ status: 200, body: { ...CRM_SESSION, username: LONG } }))
        chatOf(backend)
        backend.on('POST', path('handback'), () => NOT_FOUND)
        await page.goto('/workbench')
        await expect(page.getByText('+60100000103', { exact: true })).toBeVisible()
        await rowOf(page, '+60100000101').click()
        await expect(heading(page)).toHaveText('+60100000101')
        const text = `${'w'.repeat(120)} ${'长'.repeat(80)}`
        await boxOf(page, zh).fill(text)
        await chat(page).getByRole('button', { name: words.handback, exact: true }).click()

        await kept(page, text, zh)
        await expect(heading(page)).toHaveText(t.inbox)
        await expect(asMe(page)).toHaveText((zh ? CRM_ZH : CRM_EN).as_me.replace('{name}', LONG))
        await expect(asMe(page)).toHaveAttribute('title', LONG)
        await expect(chat(page).locator('.wb-chat-heads p')).toHaveCount(1)
        await expect(chat(page).locator('.wb-chat-head').getByRole('button')).toHaveCount(1)
        const copy = chat(page).getByRole('button', { name: words.copy, exact: true })
        await oneLine(copy)
        const place = (await copy.boundingBox())!
        expect(place.x + place.width).toBeLessThanOrEqual(375)
        await fitsAcross(page)
      })
    }
  })
})
