import { readFileSync } from 'node:fs'
import type { Page } from '@playwright/test'
import { WORKBENCH_TEXT, type WorkbenchKey } from '../src/i18n/workbench'
import { WORKBENCH_INBOX_TEXT } from '../src/i18n/workbenchInbox'
import { WORKBENCH_LIST, WORKBENCH_SESSION, workbenchChanges } from './data'
import { expect, test, type FakeBackend, type Reply } from './fixtures'

// The workbench's sign-in and the shell behind it (CHAT-TASK-092), the change of
// password and signing out (CHAT-TASK-104), held to the boards, colours and
// words in docs/design/workbench/. Since CHAT-TASK-106 the shell is the list of
// conversations, which workbenchInbox.spec.ts tests; here it is only there,
// and since CHAT-TASK-108 it asks for the changes every 3 seconds, nothing changed.

const SESSION = '/api/workbench/session'
const PASSWORD = '/api/workbench/password'
const CONVERSATIONS = '/api/workbench/conversations'
const CHANGES = '/api/workbench/changes'
const EN = WORKBENCH_TEXT.en
const ZH = WORKBENCH_TEXT.zh

const SIGNED_OUT: Reply = { status: 401, body: { detail: 'not_authenticated' } }
const SIGNED_IN: Reply = { status: 200, body: WORKBENCH_SESSION }

// The shell reads the list as it opens, and then the changes: an answer for each, in every test.
test.beforeEach(({ backend }) => {
  backend.on('GET', CONVERSATIONS, WORKBENCH_LIST)
  backend.on('GET', CHANGES, workbenchChanges())
})

/** The shell is up: the inbox's filters, in the language given, and a row of the list. */
async function listed(page: Page, lang: 'en' | 'zh' = 'en') {
  await expect(page.getByRole('group', { name: WORKBENCH_TEXT[lang].inbox, exact: true })).toBeVisible()
  const all = page.getByRole('button', { name: WORKBENCH_INBOX_TEXT[lang].all, exact: true })
  await expect(all).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByText('+60100000103', { exact: true })).toBeVisible()
}

/** Not the shell: no list of conversations. */
async function notListed(page: Page) {
  await expect(page.getByRole('group', { name: EN.inbox, exact: true })).toHaveCount(0)
}

/** The requests made, the list's reads and the changes not counted. */
function counted(backend: FakeBackend) {
  return backend.calls.filter((call) => !(call.method === 'GET' && [CONVERSATIONS, CHANGES].includes(call.path)))
}

/** A file in the repository, by its path from the root. */
function repo(path: string): string {
  return readFileSync(new URL(`../../${path}`, import.meta.url), 'utf8')
}

/** Each theme's --wb-* variables in a stylesheet, by theme. */
function themes(css: string): Record<string, Record<string, string>> {
  const bare = css.replace(/\/\*[\s\S]*?\*\//g, '')
  const found: Record<string, Record<string, string>> = {}
  for (const [, theme, block] of bare.matchAll(/:root\[data-wb-theme='(\w+)'\]\s*\{([^}]*)\}/g)) {
    const variables = (found[theme] ??= {})
    for (const [, name, value] of block.matchAll(/(--wb-[\w-]+)\s*:\s*([^;]+);/g)) variables[name] = value.trim()
  }
  return found
}

const COLORS = themes(repo('docs/design/workbench/colors.css'))
const LIGHT = COLORS.light
const DARK = COLORS.dark

/** `#rrggbb` as the browser reports a computed colour. */
function rgb(hex: string): string {
  const n = Number.parseInt(hex.slice(1), 16)
  return `rgb(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255})`
}

/** The table in COPY.md, by language. */
function copyTable(): { en: Record<string, string>; zh: Record<string, string> } {
  const en: Record<string, string> = {}
  const zh: Record<string, string> = {}
  for (const line of repo('docs/design/workbench/COPY.md').split(/\r?\n/)) {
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

/** A reply the test lets go of when it is ready. */
function held() {
  let release!: (reply: Reply) => void
  const reply = new Promise<Reply>((resolve) => {
    release = resolve
  })
  return { reply, release: (answer: Reply) => release(answer) }
}

function field(page: Page, label: string) {
  return page.getByLabel(label, { exact: true })
}

async function fill(page: Page, tenant: string, username: string, password: string) {
  await field(page, EN.company).fill(tenant)
  await field(page, EN.user).fill(username)
  await field(page, EN.pw).fill(password)
}

function signIn(page: Page) {
  return page.getByRole('button', { name: EN.in_b, exact: true }).click()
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

/** Below 1000 pixels: the account button, then the menu it opens. */
async function openMenu(page: Page, username: string) {
  await page.getByRole('button', { name: `${WORKBENCH_INBOX_TEXT.en.account}: ${username}`, exact: true }).click()
  const menu = page.getByRole('dialog', { name: WORKBENCH_INBOX_TEXT.en.account })
  await expect(menu).toBeVisible()
  return menu
}

// -- opening the page ---------------------------------------------------------

test('nothing to type into while the session is read; without one, the sign-in', async ({ page, backend }) => {
  const gate = held()
  backend.on('GET', SESSION, () => gate.reply)
  await page.goto('/workbench')

  await expect(page.getByRole('heading', { name: EN.load_h })).toBeVisible()
  await expect(page.locator('input')).toHaveCount(0)
  await expect(page.getByRole('button', { name: EN.in_b, exact: true })).toHaveCount(0)

  gate.release(SIGNED_OUT)
  await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
  await expect(page.getByText(EN.in_sub)).toBeVisible()
  await expect(field(page, EN.company)).toHaveAttribute('autocomplete', 'organization')
  await expect(field(page, EN.user)).toHaveAttribute('autocomplete', 'username')
  await expect(field(page, EN.pw)).toHaveAttribute('autocomplete', 'current-password')
  await expect(field(page, EN.pw)).toHaveAttribute('type', 'password')
  await expect(page.locator('html')).toHaveAttribute('lang', 'en')
  expect(backend.sent('GET', SESSION)).toHaveLength(1)
})

test('signed in already: the shell says who, in either language', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  await page.goto('/workbench/')

  await listed(page)
  await expect(page.getByRole('button', { name: WORKBENCH_INBOX_TEXT.en.mine, exact: true })).toBeVisible()
  await expect(page.getByText(EN.inbox, { exact: true })).toBeVisible()
  await expect(page.getByText(WORKBENCH_SESSION.username, { exact: true })).toBeVisible()
  await expect(page.getByText(EN.agent, { exact: true })).toBeVisible()
  await expect(page.locator('input')).toHaveCount(0)
  // Changing the password and signing out, since CHAT-TASK-104.
  await expect(page.getByRole('button', { name: EN.ch_h, exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: EN.out, exact: true })).toBeVisible()

  await page.getByRole('button', { name: '中文' }).click()
  await listed(page, 'zh')
  await expect(page.getByText(ZH.agent, { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: ZH.ch_h, exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: ZH.out, exact: true })).toBeVisible()
  await expect(page.locator('html')).toHaveAttribute('lang', 'zh-CN')

  // The old home's circuit lines are gone with it: the inbox's board, with the numbers' arrow.
  expect(await missingPaths(page, 'inbox-none')).toEqual([])
  expect(await missingPaths(page, 'inbox-empty')).toEqual([])
  expect(paths(backend)).toEqual([`GET ${SESSION}`])
})

test('a 404 means the workbench is off here: no sign-in form', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => ({ status: 404, body: { detail: 'Not Found' } }))
  await page.goto('/workbench')

  await expect(page.getByRole('heading', { name: EN.off_h })).toBeVisible()
  await expect(page.getByText(EN.off_sub)).toBeVisible()
  await expect(page.locator('input')).toHaveCount(0)
  await expect(page.getByRole('button', { name: EN.retry })).toHaveCount(0)
  expect(await missingPaths(page, 'state-off')).toEqual([])
})

const UNREACHABLE: { name: string; reply: Reply }[] = [
  { name: 'a 503', reply: { status: 503, body: { detail: 'database_unreachable' } } },
  { name: 'no network', reply: { offline: true } },
  { name: 'a 200 that is not JSON', reply: { status: 200, text: '<!doctype html><title>Not the API</title>' } },
  { name: 'a 200 missing fields', reply: { status: 200, body: { username: 'meiling', role: 'agent' } } },
  { name: 'a 200 with another role', reply: { status: 200, body: { ...WORKBENCH_SESSION, role: 'admin' } } },
]

for (const { name, reply } of UNREACHABLE) {
  test(`${name} is "can't connect", not signed out, and trying again gets in`, async ({ page, backend }) => {
    let answer = reply
    backend.on('GET', SESSION, () => answer)
    await page.goto('/workbench')

    await expect(page.getByRole('heading', { name: EN.down_h })).toBeVisible()
    await expect(page.getByText(EN.down_sub)).toBeVisible()
    await expect(page.locator('input')).toHaveCount(0)

    answer = SIGNED_IN
    await page.getByRole('button', { name: EN.retry }).click()
    await listed(page)
    expect(backend.sent('GET', SESSION)).toHaveLength(2)
  })
}

// -- signing in ---------------------------------------------------------------

test('signing in sends the three fields as JSON, keeps no secret, and fills in the company next time', async ({
  page,
  backend,
}) => {
  backend.on('GET', SESSION, () => SIGNED_OUT)
  backend.on('POST', SESSION, () => SIGNED_IN)
  await page.goto('/workbench')

  const password = '  pass word  '
  await fill(page, '  demo-shop  ', ' meiling ', password)
  await signIn(page)
  await listed(page)
  await expect(page.getByText(WORKBENCH_SESSION.username, { exact: true })).toBeVisible()

  const logins = backend.calls.filter((call) => call.method === 'POST')
  expect(logins).toHaveLength(1)
  expect(logins[0].headers['content-type']).toBe('application/json')
  expect(logins[0].body).toEqual({ tenant: 'demo-shop', username: 'meiling', password })
  // The login's answer is the session: it is not read again.
  expect(backend.sent('GET', SESSION)).toHaveLength(1)

  const kept = await page.evaluate(() =>
    JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage), window.location.href]),
  )
  expect(kept).not.toContain('pass word')
  expect(kept).not.toContain(WORKBENCH_SESSION.csrf_token)
  expect(page.url()).not.toContain('pass')

  await page.reload()
  await expect(field(page, EN.company)).toHaveValue('demo-shop')
  await expect(field(page, EN.user)).toHaveValue('')
  await expect(field(page, EN.pw)).toHaveValue('')

  for (const call of counted(backend)) {
    expect([`GET ${SESSION}`, `POST ${SESSION}`]).toContain(`${call.method} ${call.path}`)
  }
  for (const call of backend.calls) expect(call.headers).not.toHaveProperty('x-console-token')
})

test('a field left empty is said under it, and nothing is sent', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_OUT)
  await page.goto('/workbench')

  await fill(page, '   ', 'meiling', 'secret-pass')
  await field(page, EN.pw).press('Enter')
  await expect(page.getByRole('alert')).toHaveText(EN.empty)
  await expect(field(page, EN.company)).toHaveAttribute('aria-invalid', 'true')
  await expect(field(page, EN.company)).toHaveAccessibleDescription(EN.empty)
  await expect(field(page, EN.user)).not.toHaveAttribute('aria-invalid', 'true')

  // With a field empty only that is said, however long the others are.
  await fill(page, '', 'u'.repeat(65), '')
  await signIn(page)
  await expect(page.getByRole('alert')).toHaveCount(2)
  await expect(field(page, EN.company)).toHaveAccessibleDescription(EN.empty)
  await expect(field(page, EN.pw)).toHaveAccessibleDescription(EN.empty)
  await expect(page.getByText(EN.wrong)).toHaveCount(0)
  await expect(field(page, EN.user)).toHaveValue('u'.repeat(65))

  expect(backend.sent('POST', SESSION)).toEqual([])
})

test('a field longer than the backend takes is not sent, and is said as a 401 is', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_OUT)
  backend.on('POST', SESSION, () => ({ status: 401, body: { detail: 'invalid_credentials' } }))
  await page.goto('/workbench')

  const TOO_LONG = [
    ['t'.repeat(65), 'meiling', 'secret-pass'],
    // Counted in characters, not in UTF-16 units: 65 of these are 130 units.
    ['😀'.repeat(65), 'meiling', 'secret-pass'],
    ['demo-shop', 'u'.repeat(65), 'secret-pass'],
    ['demo-shop', 'meiling', 'p'.repeat(257)],
  ]
  for (const [tenant, username, password] of TOO_LONG) {
    await fill(page, tenant, username, password)
    await signIn(page)
    await expect(page.getByRole('alert')).toHaveText(EN.wrong)
    await expect(field(page, EN.pw)).toHaveValue('')
    await expect(field(page, EN.company)).toHaveValue(tenant)
    await expect(field(page, EN.user)).toHaveValue(username)
  }
  expect(backend.sent('POST', SESSION)).toEqual([])

  // Exactly as long as allowed, counted after the spaces are trimmed, is sent.
  await fill(page, ` ${'😀'.repeat(64)} `, ` ${'u'.repeat(64)} `, 'p'.repeat(256))
  await signIn(page)
  await expect.poll(() => backend.sent('POST', SESSION)).toEqual([
    { tenant: '😀'.repeat(64), username: 'u'.repeat(64), password: 'p'.repeat(256) },
  ])
})

const FAILURES: { name: string; reply: Reply; says: WorkbenchKey; tone: string; clears: boolean }[] = [
  { name: 'a 401', reply: { status: 401, body: { detail: 'invalid_credentials' } }, says: 'wrong', tone: '--wb-err-bg', clears: true },
  { name: 'a 429', reply: { status: 429, body: { detail: 'login_locked' } }, says: 'locked', tone: '--wb-err-bg', clears: false },
  { name: 'a 503 login_busy', reply: { status: 503, body: { detail: 'login_busy' } }, says: 'crowded', tone: '--wb-warn-bg', clears: false },
  { name: 'a 503 database_unreachable', reply: { status: 503, body: { detail: 'database_unreachable' } }, says: 'in_fail', tone: '--wb-err-bg', clears: false },
  { name: 'no network', reply: { offline: true }, says: 'in_fail', tone: '--wb-err-bg', clears: false },
  { name: 'a 200 that is not JSON', reply: { status: 200, text: 'OK' }, says: 'in_fail', tone: '--wb-err-bg', clears: false },
]

for (const { name, reply, says, tone, clears } of FAILURES) {
  test(`a login answered with ${name} says ${says}`, async ({ page, backend }) => {
    backend.on('GET', SESSION, () => SIGNED_OUT)
    backend.on('POST', SESSION, () => reply)
    await page.goto('/workbench')

    await fill(page, 'demo-shop', 'meiling', 'secret-pass')
    await signIn(page)
    const alert = page.getByRole('alert')
    await expect(alert).toHaveText(EN[says])
    await expect(alert).toHaveCSS('background-color', rgb(LIGHT[tone]))
    await expect(field(page, EN.company)).toHaveValue('demo-shop')
    await expect(field(page, EN.user)).toHaveValue('meiling')
    await expect(field(page, EN.pw)).toHaveValue(clears ? '' : 'secret-pass')
    await expect(page.getByRole('button', { name: EN.in_b, exact: true })).toBeEnabled()
    expect(backend.sent('POST', SESSION)).toHaveLength(1)
  })
}

test('Enter sends the login once; Enter and clicks while it is out send nothing more', async ({ page, backend }) => {
  const gate = held()
  backend.on('GET', SESSION, () => SIGNED_OUT)
  backend.on('POST', SESSION, () => gate.reply)
  await page.goto('/workbench')

  await fill(page, 'demo-shop', 'meiling', 'secret-pass')
  await field(page, EN.pw).press('Enter')
  const waiting = page.getByRole('button', { name: EN.in_w })
  await expect(waiting).toBeDisabled()
  await expect(waiting).toHaveCSS('background-color', rgb(LIGHT['--wb-busy']))
  await expect.poll(() => backend.sent('POST', SESSION).length).toBe(1)

  await field(page, EN.pw).press('Enter')
  await field(page, EN.company).press('Enter')
  await waiting.click({ force: true })
  await waiting.click({ force: true })

  gate.release(SIGNED_IN)
  await listed(page)
  expect(backend.sent('POST', SESSION)).toHaveLength(1)
})

test('a double click sends the login once', async ({ page, backend }) => {
  const gate = held()
  backend.on('GET', SESSION, () => SIGNED_OUT)
  backend.on('POST', SESSION, () => gate.reply)
  await page.goto('/workbench')

  await fill(page, 'demo-shop', 'meiling', 'secret-pass')
  await page.getByRole('button', { name: EN.in_b, exact: true }).dblclick()
  await expect(page.getByRole('button', { name: EN.in_w })).toBeDisabled()

  gate.release({ status: 401, body: { detail: 'invalid_credentials' } })
  await expect(page.getByRole('alert')).toHaveText(EN.wrong)
  expect(backend.sent('POST', SESSION)).toHaveLength(1)
})

// -- themes and languages -----------------------------------------------------

test('the two themes are colors.css, name for name and value for value', () => {
  expect(Object.keys(COLORS).sort()).toEqual(['dark', 'light'])
  expect(Object.keys(LIGHT).length).toBeGreaterThan(30)
  expect(Object.keys(DARK).sort()).toEqual(Object.keys(LIGHT).sort())
  expect(themes(repo('frontend/src/pages/Workbench.css'))).toEqual(COLORS)
})

test('the words are COPY.md, key for key and letter for letter', () => {
  const table = copyTable()
  expect(Object.keys(table.en).length).toBeGreaterThan(50)
  expect(WORKBENCH_TEXT.en).toEqual(table.en)
  expect(WORKBENCH_TEXT.zh).toEqual(table.zh)
})

test('white the first time on a dark device; dark once picked, kept, and filled-in fields stay', async ({
  page,
  backend,
}) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  backend.on('GET', SESSION, () => SIGNED_OUT)
  await page.goto('/workbench')

  const html = page.locator('html')
  const heading = page.getByRole('heading', { level: 1 })
  await expect(html).toHaveAttribute('data-wb-theme', 'light')
  await expect(html).toHaveCSS('color-scheme', 'light')
  await expect(html).toHaveCSS('background-color', rgb(LIGHT['--wb-bg']))
  await expect(heading).toHaveCSS('color', rgb(LIGHT['--wb-text']))

  await fill(page, 'demo-shop', 'meiling', 'secret-pass')
  await page.getByRole('button', { name: EN.to_dark }).click()
  await expect(html).toHaveAttribute('data-wb-theme', 'dark')
  await expect(html).toHaveCSS('color-scheme', 'dark')
  await expect(html).toHaveCSS('background-color', rgb(DARK['--wb-bg']))
  await expect(heading).toHaveCSS('color', rgb(DARK['--wb-text']))
  await expect(page.getByRole('button', { name: EN.to_light })).toHaveAttribute('title', EN.to_light)
  await expect(field(page, EN.company)).toHaveValue('demo-shop')
  await expect(field(page, EN.user)).toHaveValue('meiling')
  await expect(field(page, EN.pw)).toHaveValue('secret-pass')

  // Kept, and the device's setting still does not count.
  await page.emulateMedia({ colorScheme: 'light' })
  await page.reload()
  await expect(html).toHaveAttribute('data-wb-theme', 'dark')
  await expect(html).toHaveCSS('background-color', rgb(DARK['--wb-bg']))
  await expect(heading).toHaveCSS('color', rgb(DARK['--wb-text']))
})

test('the other pages keep index.css on a dark device', async ({ page, backend }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  backend.on('GET', SESSION, () => SIGNED_OUT)
  await page.goto('/workbench')
  await page.getByRole('button', { name: EN.to_dark }).click()
  await expect(page.locator('html')).toHaveAttribute('data-wb-theme', 'dark')

  await page.goto('/admin')
  const html = page.locator('html')
  await expect(page.getByPlaceholder('console token')).toBeVisible()
  await expect(html).not.toHaveAttribute('data-wb-theme')
  await expect(html).toHaveCSS('color-scheme', 'light dark')
  await expect(html).toHaveCSS('background-color', 'rgb(22, 23, 29)')
})

test('switching language changes the notice shown and keeps what was typed', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_OUT)
  backend.on('POST', SESSION, () => ({ status: 503, body: { detail: 'login_busy' } }))
  await page.goto('/workbench')

  await fill(page, 'demo-shop', 'meiling', 'secret-pass')
  await signIn(page)
  await expect(page.getByRole('alert')).toHaveText(EN.crowded)

  await page.getByRole('button', { name: '中文' }).click()
  await expect(page.locator('html')).toHaveAttribute('lang', 'zh-CN')
  await expect(page.getByRole('heading', { name: ZH.in_h })).toBeVisible()
  await expect(page.getByText(ZH.in_sub)).toBeVisible()
  await expect(page.getByRole('alert')).toHaveText(ZH.crowded)
  await expect(page.getByRole('group', { name: ZH.lang_label })).toBeVisible()
  await expect(page.getByRole('button', { name: '中文' })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('button', { name: ZH.to_dark })).toBeVisible()
  await expect(field(page, ZH.company)).toHaveValue('demo-shop')
  await expect(field(page, ZH.user)).toHaveValue('meiling')
  await expect(field(page, ZH.pw)).toHaveValue('secret-pass')
  await expect(page.getByRole('button', { name: ZH.in_b, exact: true })).toBeVisible()

  // A theme switched keeps the notice and the fields too.
  await page.getByRole('button', { name: ZH.to_dark }).click()
  await expect(page.getByRole('alert')).toHaveText(ZH.crowded)
  await expect(page.getByRole('alert')).toHaveCSS('background-color', rgb(DARK['--wb-warn-bg']))
  await expect(field(page, ZH.pw)).toHaveValue('secret-pass')

  // A field left empty is said in the language picked, and follows a switch.
  await field(page, ZH.user).fill('')
  await page.getByRole('button', { name: ZH.in_b, exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText(ZH.empty)
  await page.getByRole('button', { name: 'English' }).click()
  await expect(page.getByRole('alert')).toHaveText(EN.empty)
  await expect(page.locator('html')).toHaveAttribute('lang', 'en')
  await page.getByRole('button', { name: '中文' }).click()

  await page.reload()
  await expect(page.getByRole('heading', { name: ZH.in_h })).toBeVisible()
  await expect(page.locator('html')).toHaveAttribute('lang', 'zh-CN')
  await expect(page.locator('html')).toHaveAttribute('data-wb-theme', 'dark')
})

// -- the drawings and the layout ----------------------------------------------

test('the marks, the circuit lines and the sample chat are the boards, and hidden from screen readers', async ({
  page,
  backend,
}) => {
  backend.on('GET', SESSION, () => SIGNED_OUT)
  await page.goto('/workbench')
  await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()

  expect(await missingPaths(page, 'login-desktop')).toEqual([])
  expect(await missingPaths(page, 'login-phone')).toEqual([])

  const hero = page.locator('.wb-hero')
  for (const key of ['hero', 'q', 'tool', 'a', 'm', 'passed'] as const) {
    await expect(hero.getByText(EN[key], { exact: true })).toBeVisible()
  }
  await expect(hero.getByText('AI Chatbot', { exact: true })).toBeVisible()
  await expect(hero.getByText('Acuven Technology', { exact: true })).toBeVisible()

  expect(await page.locator('svg:not([aria-hidden="true"])').count()).toBe(0)
  const chats = page.locator('.wb-chat')
  expect(await chats.count()).toBeGreaterThan(0)
  for (const chat of await chats.all()) await expect(chat).toHaveAttribute('aria-hidden', 'true')
  await expect(page.getByRole('img')).toHaveCount(0)
})

test('the light runs along the lines, and stops when motion is reduced', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_OUT)
  await page.goto('/workbench')

  const flow = page.locator('.wb-hero .wb-flow').first()
  const pulse = page.locator('.wb-hero .wb-pulse').first()
  await expect(flow).toHaveCSS('animation-name', 'wb-flow')
  await expect(pulse).toHaveCSS('animation-name', 'wb-pulse')

  await page.emulateMedia({ reducedMotion: 'reduce' })
  await expect(flow).toHaveCSS('animation-name', 'none')
  await expect(pulse).toHaveCSS('animation-name', 'none')
})

test('two columns from 1000 pixels wide, one below', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_OUT)
  await page.setViewportSize({ width: 1000, height: 800 })
  await page.goto('/workbench')

  const hero = page.locator('.wb-hero')
  const card = page.locator('.wb-login-card')
  const strip = page.locator('.wb-strip')
  await expect(hero).toBeVisible()
  await expect(strip).toBeHidden()
  const left = (await hero.boundingBox())!
  const right = (await card.boundingBox())!
  expect(left.x + left.width).toBeLessThanOrEqual(right.x)
  expect(right.y).toBeLessThan(left.y + left.height)

  await page.setViewportSize({ width: 999, height: 800 })
  await expect(hero).toBeHidden()
  await expect(strip).toBeVisible()
  const above = (await strip.boundingBox())!
  const below = (await card.boundingBox())!
  expect(below.y).toBeGreaterThanOrEqual(above.y + above.height)
})

test.describe('on a 375-pixel phone', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('reading, then the sign-in with a notice, fit across', async ({ page, backend }) => {
    const gate = held()
    backend.on('GET', SESSION, () => gate.reply)
    backend.on('POST', SESSION, () => ({ status: 401, body: { detail: 'invalid_credentials' } }))
    await page.goto('/workbench')
    await expect(page.getByRole('heading', { name: EN.load_h })).toBeVisible()
    await fitsAcross(page)

    gate.release(SIGNED_OUT)
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.locator('.wb-strip')).toBeVisible()
    await fitsAcross(page)
    await fill(page, 'demo-shop', 'meiling', 'secret-pass')
    await signIn(page)
    await expect(page.getByRole('alert')).toHaveText(EN.wrong)
    await fitsAcross(page)
  })

  test('switched off fits across', async ({ page, backend }) => {
    backend.on('GET', SESSION, () => ({ status: 404, body: { detail: 'Not Found' } }))
    await page.goto('/workbench')
    await expect(page.getByRole('heading', { name: EN.off_h })).toBeVisible()
    await fitsAcross(page)
  })

  test("can't connect fits across", async ({ page, backend }) => {
    backend.on('GET', SESSION, () => ({ status: 503, body: { detail: 'database_unreachable' } }))
    await page.goto('/workbench')
    await expect(page.getByRole('heading', { name: EN.down_h })).toBeVisible()
    await fitsAcross(page)
  })

  test('the shell fits across a 32-character supervisor, cutting the name and not the role', async ({
    page,
    backend,
  }) => {
    const username = 'w'.repeat(32)
    backend.on('GET', SESSION, () => ({
      status: 200,
      body: { ...WORKBENCH_SESSION, username, role: 'supervisor' },
    }))
    await page.goto('/workbench')
    await listed(page)
    await fitsAcross(page)

    const name = page.getByText(username, { exact: true })
    await expect(name).toHaveAttribute('title', username)
    await expect(name).toHaveCSS('text-overflow', 'ellipsis')
    expect(await name.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true)
    // The role is in the account menu since CHAT-TASK-105.
    const menu = await openMenu(page, username)
    const role = menu.getByText(EN.lead, { exact: true })
    await expect(role).toBeVisible()
    expect(await role.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
  })
})

// -- changing the password (CHAT-TASK-104) -------------------------------------

const TEMPORARY: Reply = { status: 200, body: { ...WORKBENCH_SESSION, must_change_password: true } }
const DONE: Reply = { status: 204, empty: true }
const CSRF = WORKBENCH_SESSION.csrf_token

const OLD = 'old-pass-word'
const NEW = 'new-pass-word-2026'

/** The field's own alerts, under it. */
function under(page: Page, label: string) {
  return page.locator('.wb-field').filter({ has: field(page, label) }).getByRole('alert')
}

async function fillPassword(page: Page, current: string, next: string, again: string, first: string = EN.cur) {
  await field(page, first).fill(current)
  await field(page, EN.new).fill(next)
  await field(page, EN.again).fill(again)
}

function save(page: Page) {
  return page.getByRole('button', { name: EN.save, exact: true }).click()
}

/** The shell, then its change-password button. */
async function openChange(page: Page, name: string = EN.ch_h) {
  await page.goto('/workbench')
  await page.getByRole('button', { name, exact: true }).click()
  await expect(page.getByRole('heading', { name: EN.ch_h })).toBeVisible()
}

/** The requests made, in order, the list's reads and the changes not counted. */
function paths(backend: FakeBackend): string[] {
  return counted(backend).map((call) => `${call.method} ${call.path}`)
}

test('a temporary password goes to the forced change, on login and on opening, and to the shell once changed', async ({
  page,
  backend,
}) => {
  let reading: Reply = SIGNED_OUT
  backend.on('GET', SESSION, () => reading)
  backend.on('POST', SESSION, () => TEMPORARY)
  backend.on('POST', PASSWORD, () => {
    reading = SIGNED_IN
    return DONE
  })
  await page.goto('/workbench')

  await fill(page, 'demo-shop', 'meiling', OLD)
  await signIn(page)
  await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
  await expect(page.getByText(EN.first_sub)).toBeVisible()
  await notListed(page)
  await expect(page.getByRole('button', { name: EN.cancel })).toHaveCount(0)
  await expect(page.getByRole('button', { name: EN.ch_h })).toHaveCount(0)
  await expect(page.getByRole('button', { name: EN.out, exact: true })).toBeVisible()
  await expect(field(page, EN.temp)).toHaveAttribute('autocomplete', 'current-password')
  await expect(field(page, EN.new)).toHaveAttribute('autocomplete', 'new-password')
  await expect(field(page, EN.again)).toHaveAttribute('autocomplete', 'new-password')
  for (const label of [EN.temp, EN.new, EN.again]) await expect(field(page, label)).toHaveAttribute('type', 'password')
  await expect(page.getByText(EN.rule)).toBeVisible()
  expect(await missingPaths(page, 'first-password-desktop')).toEqual([])
  expect(await missingPaths(page, 'first-password-phone')).toEqual([])

  // Opened again, the session read says the same.
  reading = TEMPORARY
  await page.reload()
  await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
  await notListed(page)
  await expect(page.getByRole('button', { name: EN.cancel })).toHaveCount(0)

  await fillPassword(page, OLD, NEW, NEW, EN.temp)
  await save(page)
  await listed(page)
  const alert = page.getByRole('alert')
  await expect(alert).toHaveText(EN.changed)
  await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-ok-bg']))
  expect(await missingPaths(page, 'inbox-none')).toEqual([])

  expect(backend.sent('POST', PASSWORD)).toEqual([{ current_password: OLD, new_password: NEW }])
  expect(paths(backend)).toEqual([
    `GET ${SESSION}`,
    `POST ${SESSION}`,
    `GET ${SESSION}`,
    `POST ${PASSWORD}`,
    `GET ${SESSION}`,
  ])
})

test('changing it from the shell: Cancel goes back; saved, the session is read again and the shell says so', async ({
  page,
  backend,
}) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('POST', PASSWORD, () => DONE)
  await openChange(page)

  await expect(page.getByText(EN.ch_sub)).toBeVisible()
  await expect(field(page, EN.cur)).toHaveAttribute('autocomplete', 'current-password')
  await expect(field(page, EN.new)).toHaveAttribute('autocomplete', 'new-password')
  await expect(field(page, EN.again)).toHaveAttribute('autocomplete', 'new-password')
  expect(await missingPaths(page, 'password-desktop')).toEqual([])
  expect(await missingPaths(page, 'password-phone')).toEqual([])

  await fillPassword(page, OLD, NEW, NEW)
  await page.getByRole('button', { name: EN.cancel, exact: true }).click()
  await listed(page)
  await expect(page.getByRole('alert')).toHaveCount(0)

  // Back again, nothing typed before is kept.
  await page.getByRole('button', { name: EN.ch_h, exact: true }).click()
  await expect(field(page, EN.cur)).toHaveValue('')
  await fillPassword(page, OLD, NEW, NEW)
  await save(page)
  await listed(page)
  await expect(page.getByRole('alert')).toHaveText(EN.changed)
  await expect(page.getByRole('alert')).toHaveCSS('background-color', rgb(LIGHT['--wb-ok-bg']))

  const changes = backend.calls.filter((call) => call.path === PASSWORD)
  expect(changes).toHaveLength(1)
  expect(changes[0].method).toBe('POST')
  expect(changes[0].headers['content-type']).toBe('application/json')
  expect(changes[0].headers['x-csrf-token']).toBe(CSRF)
  expect(changes[0].body).toEqual({ current_password: OLD, new_password: NEW })
  expect(backend.sent('GET', SESSION)).toHaveLength(2)
})

const USERNAME = 'Meiling-Agent-1'

const CHECKS: { name: string; values: [string, string, string]; says: Partial<Record<'cur' | 'new' | 'again', WorkbenchKey>> }[] = [
  { name: 'all three empty', values: ['', '', ''], says: { cur: 'empty', new: 'empty', again: 'empty' } },
  { name: 'a current password over 256 characters', values: ['p'.repeat(257), NEW, NEW], says: { cur: 'bad' } },
  { name: 'a new password of 11', values: [OLD, 'n'.repeat(11), 'n'.repeat(11)], says: { new: 'short' } },
  { name: '11 emoji, 22 UTF-16 units', values: [OLD, '😀'.repeat(11), '😀'.repeat(11)], says: { new: 'short' } },
  { name: 'a new password of 129', values: [OLD, 'n'.repeat(129), 'n'.repeat(129)], says: { new: 'long' } },
  { name: '129 emoji', values: [OLD, '😀'.repeat(129), '😀'.repeat(129)], says: { new: 'long' } },
  { name: 'the username in other case', values: [OLD, 'mEILING-agent-1', 'mEILING-agent-1'], says: { new: 'same_user' } },
  { name: 'the current password again', values: [NEW, NEW, NEW], says: { new: 'same_old' } },
  { name: 'a confirmation that differs', values: [OLD, NEW, `${NEW} `], says: { again: 'differ' } },
  { name: 'only the first rule broken is said', values: ['', 'short', 'shorter'], says: { cur: 'empty', new: 'short', again: 'differ' } },
  { name: 'empty before anything else', values: [OLD, '', 'x'], says: { new: 'empty', again: 'differ' } },
]

test('each rule the page checks is said under its field, and nothing is sent', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => ({ status: 200, body: { ...WORKBENCH_SESSION, username: USERNAME } }))
  await openChange(page)

  const labels = { cur: EN.cur, new: EN.new, again: EN.again }
  for (const { name, values, says } of CHECKS) {
    await fillPassword(page, ...values)
    await field(page, EN.again).press('Enter')
    for (const [key, label] of Object.entries(labels) as [keyof typeof labels, string][]) {
      const said = says[key]
      if (said === undefined) {
        await expect(under(page, label), `${name}: ${key}`).toHaveCount(0)
        await expect(field(page, label)).not.toHaveAttribute('aria-invalid', 'true')
      } else {
        await expect(under(page, label), `${name}: ${key}`).toHaveText(EN[said])
        await expect(field(page, label)).toHaveAttribute('aria-invalid', 'true')
        await expect(under(page, label)).toHaveCSS('color', rgb(LIGHT['--wb-error']))
      }
    }
    // What was typed is kept as typed.
    await expect(field(page, EN.cur)).toHaveValue(values[0])
    await expect(field(page, EN.new)).toHaveValue(values[1])
    await expect(field(page, EN.again)).toHaveValue(values[2])
  }
  expect(backend.sent('POST', PASSWORD)).toEqual([])
})

test('lengths are counted in characters: 12 and 128 emoji are sent, and so are a 256-emoji current one and spaces as typed', async ({
  page,
  backend,
}) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  // Refused, so the page stays: 422 invalid_request is "not changed".
  backend.on('POST', PASSWORD, () => ({ status: 422, body: { detail: 'invalid_request' } }))
  await openChange(page)

  const sent: { current_password: string; new_password: string }[] = []
  for (const [current, next] of [
    [OLD, '😀'.repeat(12)],
    [OLD, '😀'.repeat(128)],
    ['😀'.repeat(256), NEW],
    // Not trimmed: ten letters and two spaces are twelve characters.
    [` ${OLD} `, ` ${'n'.repeat(10)} `],
  ]) {
    await fillPassword(page, current, next, next)
    await save(page)
    sent.push({ current_password: current, new_password: next })
    await expect.poll(() => backend.sent('POST', PASSWORD)).toEqual(sent)
    await expect(page.getByRole('alert')).toHaveText(EN.not_saved)
    await expect(page.getByRole('alert')).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
    await expect(field(page, EN.cur)).toHaveValue(current)
    await expect(field(page, EN.new)).toHaveValue(next)
    await expect(field(page, EN.again)).toHaveValue(next)
  }
})

test('a wrong current password is said under it and empties only that field', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('POST', PASSWORD, () => ({ status: 403, body: { detail: 'bad_current_password' } }))
  await openChange(page)

  await fillPassword(page, OLD, NEW, NEW)
  await save(page)
  await expect(under(page, EN.cur)).toHaveText(EN.bad)
  await expect(field(page, EN.cur)).toHaveValue('')
  await expect(field(page, EN.new)).toHaveValue(NEW)
  await expect(field(page, EN.again)).toHaveValue(NEW)
  await expect(page.getByRole('heading', { name: EN.ch_h })).toBeVisible()
  expect(backend.sent('POST', PASSWORD)).toHaveLength(1)
})

test('a new password the backend refuses says the rule again under it, and keeps everything', async ({
  page,
  backend,
}) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('POST', PASSWORD, () => ({ status: 422, body: { detail: 'weak_password' } }))
  await openChange(page)

  await fillPassword(page, OLD, NEW, NEW)
  await save(page)
  await expect(under(page, EN.new)).toHaveText(EN.rule)
  await expect(field(page, EN.cur)).toHaveValue(OLD)
  await expect(field(page, EN.new)).toHaveValue(NEW)
  await expect(field(page, EN.again)).toHaveValue(NEW)
  expect(backend.sent('POST', PASSWORD)).toHaveLength(1)
})

test('a session ended meanwhile goes to the sign-in, told so, with nothing kept', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('POST', PASSWORD, () => ({ status: 401, body: { detail: 'not_authenticated' } }))
  await openChange(page)

  await fillPassword(page, OLD, NEW, NEW)
  await save(page)
  await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
  const alert = page.getByRole('alert')
  await expect(alert).toHaveText(EN.expired)
  await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
  await expect(field(page, EN.pw)).toHaveValue('')
  // Not read again: the 401 said it all.
  expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${PASSWORD}`])
})

test('a session swapped in another tab: all three emptied, the session read again, and not sent again', async ({
  page,
  backend,
}) => {
  const other = { ...WORKBENCH_SESSION, username: 'someone-else', csrf_token: 'another-tab-token' }
  let reading: Reply = SIGNED_IN
  backend.on('GET', SESSION, () => reading)
  backend.on('POST', PASSWORD, () => DONE)
  backend.on('DELETE', SESSION, () => DONE)
  await openChange(page)

  // The other tab signed someone else in: the session's token is not this page's any more.
  backend.csrfToken = other.csrf_token
  reading = { status: 200, body: other }
  await fillPassword(page, OLD, NEW, NEW)
  await save(page)

  await listed(page)
  await expect(page.getByText(other.username, { exact: true })).toBeVisible()
  const alert = page.getByRole('alert')
  await expect(alert).toHaveText(EN.other_tab)
  await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
  expect(backend.sent('POST', PASSWORD)).toHaveLength(1)
  expect(backend.calls.find((call) => call.path === PASSWORD)!.headers['x-csrf-token']).toBe(CSRF)

  // Nothing typed survives, and the next request carries the token just read.
  await page.getByRole('button', { name: EN.ch_h, exact: true }).click()
  await expect(field(page, EN.cur)).toHaveValue('')
  await expect(field(page, EN.new)).toHaveValue('')
  await expect(field(page, EN.again)).toHaveValue('')
  await page.getByRole('button', { name: EN.cancel, exact: true }).click()
  await page.getByRole('button', { name: EN.out, exact: true }).click()
  await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
  expect(backend.calls.find((call) => call.method === 'DELETE')!.headers['x-csrf-token']).toBe(other.csrf_token)
  expect(backend.sent('POST', PASSWORD)).toHaveLength(1)
})

test('on the forced change, a session swapped elsewhere lands where the session read says, told so', async ({
  page,
  backend,
}) => {
  let reading: Reply = TEMPORARY
  backend.on('GET', SESSION, () => reading)
  await page.goto('/workbench')
  await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()

  backend.csrfToken = 'another-tab-token'
  reading = { status: 200, body: { ...WORKBENCH_SESSION, must_change_password: true, csrf_token: 'another-tab-token' } }
  await fillPassword(page, OLD, NEW, NEW, EN.temp)
  await save(page)
  await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveText(EN.other_tab)
  await expect(field(page, EN.temp)).toHaveValue('')
  await expect(field(page, EN.new)).toHaveValue('')
  await expect(field(page, EN.again)).toHaveValue('')
  expect(backend.sent('POST', PASSWORD)).toHaveLength(1)
})

const UNSURE: { name: string; reply: Reply }[] = [
  { name: 'no network', reply: { offline: true } },
  { name: 'a 503', reply: { status: 503, body: { detail: 'database_unreachable' } } },
  { name: 'a 502 that is not JSON', reply: { status: 502, text: '<html>Bad Gateway</html>' } },
  { name: 'a 200 instead of a 204', reply: { status: 200, body: {} } },
]

for (const { name, reply } of UNSURE) {
  test(`a change answered with ${name} is unsure, never "not changed", and keeps everything`, async ({
    page,
    backend,
  }) => {
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('POST', PASSWORD, () => reply)
    await openChange(page)

    await fillPassword(page, OLD, NEW, NEW)
    await save(page)
    const alert = page.getByRole('alert')
    await expect(alert).toHaveText(EN.unsure)
    await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
    await expect(page.getByText(EN.not_saved)).toHaveCount(0)
    await expect(field(page, EN.cur)).toHaveValue(OLD)
    await expect(field(page, EN.new)).toHaveValue(NEW)
    await expect(field(page, EN.again)).toHaveValue(NEW)
    await expect(page.getByRole('button', { name: EN.save, exact: true })).toBeEnabled()
    // Not sent again behind the person's back, and the session not read again.
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `POST ${PASSWORD}`])
  })
}

test('a change answered 415 was not changed, and keeps everything', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('POST', PASSWORD, () => ({ status: 415, body: { detail: 'unsupported_media_type' } }))
  await openChange(page)

  await fillPassword(page, OLD, NEW, NEW)
  await save(page)
  const alert = page.getByRole('alert')
  await expect(alert).toHaveText(EN.not_saved)
  await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
  await expect(field(page, EN.cur)).toHaveValue(OLD)
  await expect(field(page, EN.new)).toHaveValue(NEW)
  await expect(field(page, EN.again)).toHaveValue(NEW)
  expect(backend.sent('POST', PASSWORD)).toHaveLength(1)
})

test('Enter sends the change once; Enter and clicks while it is out send nothing more', async ({ page, backend }) => {
  const gate = held()
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('POST', PASSWORD, () => gate.reply)
  await openChange(page)

  await fillPassword(page, OLD, NEW, NEW)
  await field(page, EN.again).press('Enter')
  const button = page.getByRole('button', { name: EN.save, exact: true })
  await expect(button).toBeDisabled()
  await expect(button).toHaveCSS('background-color', rgb(LIGHT['--wb-busy']))
  await expect(page.getByRole('button', { name: EN.cancel, exact: true })).toBeDisabled()
  await expect.poll(() => backend.sent('POST', PASSWORD).length).toBe(1)

  await field(page, EN.again).press('Enter')
  await field(page, EN.cur).press('Enter')
  await button.click({ force: true })
  await button.dblclick({ force: true })

  gate.release(DONE)
  await expect(page.getByRole('alert')).toHaveText(EN.changed)
  expect(backend.sent('POST', PASSWORD)).toHaveLength(1)
})

test('the notice carried after a change waits through "can\'t connect" and shows once a retry gets in', async ({
  page,
  backend,
}) => {
  let reading: Reply = SIGNED_IN
  backend.on('GET', SESSION, () => reading)
  backend.on('POST', PASSWORD, () => {
    reading = { status: 503, body: { detail: 'database_unreachable' } }
    return DONE
  })
  await openChange(page)

  await fillPassword(page, OLD, NEW, NEW)
  await save(page)
  await expect(page.getByRole('heading', { name: EN.down_h })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)

  reading = SIGNED_IN
  await page.getByRole('button', { name: EN.retry }).click()
  await listed(page)
  await expect(page.getByRole('alert')).toHaveText(EN.changed)
  expect(backend.sent('POST', PASSWORD)).toHaveLength(1)
})

test('the notice carried after a change shows on the sign-in, and not on "switched off"', async ({
  page,
  backend,
}) => {
  let reading: Reply = SIGNED_IN
  let after: Reply = SIGNED_OUT
  backend.on('GET', SESSION, () => reading)
  backend.on('POST', PASSWORD, () => {
    reading = after
    return DONE
  })
  await openChange(page)
  await fillPassword(page, OLD, NEW, NEW)
  await save(page)
  await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveText(EN.changed)
  // It goes with the next try.
  await fill(page, 'demo-shop', '', NEW)
  await signIn(page)
  await expect(page.getByText(EN.changed)).toHaveCount(0)

  reading = SIGNED_IN
  after = { status: 404, body: { detail: 'Not Found' } }
  await openChange(page)
  await fillPassword(page, OLD, NEW, NEW)
  await save(page)
  await expect(page.getByRole('heading', { name: EN.off_h })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
})

// -- signing out (CHAT-TASK-104) ----------------------------------------------

for (const { name, reply } of [
  { name: '204', reply: DONE },
  { name: '401', reply: { status: 401, body: { detail: 'not_authenticated' } } as Reply },
]) {
  test(`signing out answered ${name} goes to the sign-in`, async ({ page, backend }) => {
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('DELETE', SESSION, () => reply)
    await page.goto('/workbench')

    await page.getByRole('button', { name: EN.out, exact: true }).click()
    await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
    const out = backend.calls.filter((call) => call.method === 'DELETE')
    expect(out).toHaveLength(1)
    expect(out[0].path).toBe(SESSION)
    expect(out[0].headers['x-csrf-token']).toBe(CSRF)
    expect(backend.sent('GET', SESSION)).toHaveLength(1)
  })
}

for (const { name, reply } of [
  { name: 'a 503', reply: { status: 503, body: { detail: 'database_unreachable' } } as Reply },
  { name: 'no network', reply: { offline: true } as Reply },
]) {
  test(`signing out answered with ${name} stays, and says it may not have`, async ({ page, backend }) => {
    backend.on('GET', SESSION, () => SIGNED_IN)
    backend.on('DELETE', SESSION, () => reply)
    await page.goto('/workbench')

    const button = page.getByRole('button', { name: EN.out, exact: true })
    await button.click()
    const alert = page.getByRole('alert')
    await expect(alert).toHaveText(EN.not_out)
    await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-err-bg']))
    await listed(page)
    await expect(button).toBeEnabled()
    expect(await missingPaths(page, 'inbox-none')).toEqual([])
    expect(paths(backend)).toEqual([`GET ${SESSION}`, `DELETE ${SESSION}`])
  })
}

test('signing out with a session swapped in another tab reads it again and says it did not', async ({
  page,
  backend,
}) => {
  let reading: Reply = SIGNED_IN
  backend.on('GET', SESSION, () => reading)
  await page.goto('/workbench')
  // The first read answered before the swap, or the page would hold the new token.
  await listed(page)

  backend.csrfToken = 'another-tab-token'
  reading = { status: 200, body: { ...WORKBENCH_SESSION, username: 'someone-else', csrf_token: 'another-tab-token' } }
  await page.getByRole('button', { name: EN.out, exact: true }).click()
  await expect(page.getByText('someone-else', { exact: true })).toBeVisible()
  const alert = page.getByRole('alert')
  await expect(alert).toHaveText(EN.out_tab)
  await expect(alert).toHaveCSS('background-color', rgb(LIGHT['--wb-warn-bg']))
  expect(paths(backend)).toEqual([`GET ${SESSION}`, `DELETE ${SESSION}`, `GET ${SESSION}`])
})

test('signing out from the forced change: a failure stays there, a 204 goes to the sign-in', async ({
  page,
  backend,
}) => {
  let out: Reply = { status: 503, body: { detail: 'database_unreachable' } }
  backend.on('GET', SESSION, () => TEMPORARY)
  backend.on('DELETE', SESSION, () => out)
  await page.goto('/workbench')
  await fillPassword(page, OLD, NEW, NEW, EN.temp)

  await page.getByRole('button', { name: EN.out, exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText(EN.not_out)
  await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
  await expect(field(page, EN.temp)).toHaveValue(OLD)

  out = DONE
  await page.getByRole('button', { name: EN.out, exact: true }).click()
  await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
  await expect(field(page, EN.pw)).toHaveValue('')
  const sent = backend.calls.filter((call) => call.method === 'DELETE')
  expect(sent).toHaveLength(2)
  for (const call of sent) expect(call.headers['x-csrf-token']).toBe(CSRF)
  expect(backend.sent('POST', PASSWORD)).toEqual([])
})

test('a double click signs out once', async ({ page, backend }) => {
  const gate = held()
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('DELETE', SESSION, () => gate.reply)
  await page.goto('/workbench')

  const button = page.getByRole('button', { name: EN.out, exact: true })
  await button.dblclick()
  await expect(button).toBeDisabled()
  await button.click({ force: true })
  await expect.poll(() => backend.calls.filter((call) => call.method === 'DELETE').length).toBe(1)

  gate.release(DONE)
  await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
  expect(backend.calls.filter((call) => call.method === 'DELETE')).toHaveLength(1)
})

// -- what the whole round leaves behind ---------------------------------------

test('signed in, password changed and signed out: no secret kept, and only the four endpoints asked', async ({
  page,
  backend,
}) => {
  const logged: string[] = []
  page.on('console', (message) => logged.push(message.text()))
  const temporary = 'temp-pass-4821'
  let reading: Reply = SIGNED_OUT
  backend.on('GET', SESSION, () => reading)
  backend.on('POST', SESSION, () => TEMPORARY)
  backend.on('POST', PASSWORD, () => {
    reading = SIGNED_IN
    return DONE
  })
  backend.on('DELETE', SESSION, () => DONE)
  await page.goto('/workbench')

  await fill(page, 'demo-shop', 'meiling', temporary)
  await signIn(page)
  await fillPassword(page, temporary, NEW, NEW, EN.temp)
  await save(page)
  await expect(page.getByRole('alert')).toHaveText(EN.changed)
  await page.getByRole('button', { name: EN.out, exact: true }).click()
  await expect(page.getByRole('heading', { name: EN.in_h })).toBeVisible()
  await expect(field(page, EN.pw)).toHaveValue('')

  const kept = await page.evaluate(() =>
    JSON.stringify([Object.entries(localStorage), Object.entries(sessionStorage), window.location.href]),
  )
  for (const secret of [temporary, NEW, CSRF]) {
    expect(kept).not.toContain(secret)
    expect(page.url()).not.toContain(secret)
    expect(logged.join('\n')).not.toContain(secret)
  }

  const allowed = [`GET ${SESSION}`, `POST ${SESSION}`, `POST ${PASSWORD}`, `DELETE ${SESSION}`]
  expect(paths(backend)).toEqual([
    `GET ${SESSION}`,
    `POST ${SESSION}`,
    `POST ${PASSWORD}`,
    `GET ${SESSION}`,
    `DELETE ${SESSION}`,
  ])
  for (const call of counted(backend)) expect(allowed).toContain(`${call.method} ${call.path}`)
  for (const call of backend.calls) expect(call.headers).not.toHaveProperty('x-console-token')
})

test('switching language and theme on the change of password: the notices follow, what was typed stays', async ({
  page,
  backend,
}) => {
  backend.on('GET', SESSION, () => TEMPORARY)
  backend.on('POST', PASSWORD, () => ({ status: 415, body: { detail: 'unsupported_media_type' } }))
  await page.goto('/workbench')

  await fillPassword(page, '', 'short', 'shorter', EN.temp)
  await save(page)
  await expect(under(page, EN.temp)).toHaveText(EN.empty)
  await expect(under(page, EN.new)).toHaveText(EN.short)
  await expect(under(page, EN.again)).toHaveText(EN.differ)

  await page.getByRole('button', { name: '中文' }).click()
  await expect(page.getByRole('heading', { name: ZH.first_h })).toBeVisible()
  await expect(under(page, ZH.temp)).toHaveText(ZH.empty)
  await expect(under(page, ZH.new)).toHaveText(ZH.short)
  await expect(under(page, ZH.again)).toHaveText(ZH.differ)
  await expect(field(page, ZH.new)).toHaveValue('short')
  await expect(field(page, ZH.again)).toHaveValue('shorter')

  await field(page, ZH.temp).fill(OLD)
  await field(page, ZH.new).fill(NEW)
  await field(page, ZH.again).fill(NEW)
  await page.getByRole('button', { name: ZH.save, exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText(ZH.not_saved)

  await page.getByRole('button', { name: 'English' }).click()
  await expect(page.getByRole('alert')).toHaveText(EN.not_saved)
  await page.getByRole('button', { name: EN.to_dark }).click()
  await expect(page.getByRole('alert')).toHaveText(EN.not_saved)
  await expect(page.getByRole('alert')).toHaveCSS('background-color', rgb(DARK['--wb-err-bg']))
  await expect(field(page, EN.temp)).toHaveValue(OLD)
  await expect(field(page, EN.new)).toHaveValue(NEW)
  await expect(field(page, EN.again)).toHaveValue(NEW)
  expect(backend.sent('POST', PASSWORD)).toHaveLength(1)
})

test('switching language and theme on the shell: its notice follows', async ({ page, backend }) => {
  backend.on('GET', SESSION, () => SIGNED_IN)
  backend.on('DELETE', SESSION, () => ({ offline: true }))
  await page.goto('/workbench')

  await page.getByRole('button', { name: EN.out, exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText(EN.not_out)
  await page.getByRole('button', { name: '中文' }).click()
  await expect(page.getByRole('alert')).toHaveText(ZH.not_out)
  await page.getByRole('button', { name: ZH.to_dark }).click()
  await expect(page.getByRole('alert')).toHaveText(ZH.not_out)
  await expect(page.getByRole('alert')).toHaveCSS('background-color', rgb(DARK['--wb-err-bg']))
})

test('from 1000 pixels the shell says "Change password", and a long name moves the buttons, never wraps them', async ({
  page,
  backend,
}) => {
  const username = 'w'.repeat(32)
  backend.on('GET', SESSION, () => ({ status: 200, body: { ...WORKBENCH_SESSION, username, role: 'supervisor' } }))
  await page.setViewportSize({ width: 1000, height: 800 })
  await page.goto('/workbench')

  await expect(page.getByRole('button', { name: EN.ch_h, exact: true })).toBeVisible()
  await fitsAcross(page)
  for (const name of [EN.ch_h, EN.out]) {
    const button = page.getByRole('button', { name, exact: true })
    await expect(button).toHaveCSS('white-space', 'nowrap')
    expect(await button.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
  }
})

test.describe('the change of password on a 375-pixel phone', () => {
  test.use({ viewport: { width: 375, height: 812 } })

  test('the forced change fits across, with its notices', async ({ page, backend }) => {
    backend.on('GET', SESSION, () => TEMPORARY)
    backend.on('POST', PASSWORD, () => ({ offline: true }))
    await page.goto('/workbench')
    await expect(page.getByRole('heading', { name: EN.first_h })).toBeVisible()
    await expect(page.locator('.wb-strip')).toHaveCount(0)
    await fitsAcross(page)

    await fillPassword(page, OLD, NEW, NEW, EN.temp)
    await save(page)
    await expect(page.getByRole('alert')).toHaveText(EN.unsure)
    await fitsAcross(page)
  })

  test('the shell of a 32-character supervisor and its change of password fit across', async ({ page, backend }) => {
    const username = 'w'.repeat(32)
    backend.on('GET', SESSION, () => ({ status: 200, body: { ...WORKBENCH_SESSION, username, role: 'supervisor' } }))
    await page.goto('/workbench')
    await listed(page)
    await expect(page.getByRole('button', { name: EN.ch_h, exact: true })).toHaveCount(0)
    // Changing the password, signing out and the role are in the account menu since CHAT-TASK-105.
    const menu = await openMenu(page, username)
    for (const name of [EN.ch_h, EN.out]) {
      const button = menu.getByRole('button', { name, exact: true })
      await expect(button).toBeVisible()
      await expect(button).toHaveCSS('white-space', 'nowrap')
      expect(await button.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
    }
    await expect(menu.getByText(EN.lead, { exact: true })).toBeVisible()
    await fitsAcross(page)

    await menu.getByRole('button', { name: EN.ch_h, exact: true }).click()
    await expect(page.getByRole('heading', { name: EN.ch_h })).toBeVisible()
    await fitsAcross(page)
    await fillPassword(page, OLD, 'short', 'shorter')
    await save(page)
    await expect(under(page, EN.new)).toHaveText(EN.short)
    await fitsAcross(page)
  })
})
