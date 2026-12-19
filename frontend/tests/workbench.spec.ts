import { readFileSync } from 'node:fs'
import type { Page } from '@playwright/test'
import { WORKBENCH_TEXT, type WorkbenchKey } from '../src/i18n/workbench'
import { WORKBENCH_SESSION } from './data'
import { expect, test, type Reply } from './fixtures'

// The workbench's sign-in and the shell behind it (CHAT-TASK-092), held to the
// boards, colours and words in docs/design/workbench/.

const SESSION = '/api/workbench/session'
const EN = WORKBENCH_TEXT.en
const ZH = WORKBENCH_TEXT.zh

const SIGNED_OUT: Reply = { status: 401, body: { detail: 'not_authenticated' } }
const SIGNED_IN: Reply = { status: 200, body: WORKBENCH_SESSION }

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

  await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()
  await expect(page.getByText(EN.home_sub)).toBeVisible()
  await expect(page.getByText(EN.inbox, { exact: true })).toBeVisible()
  await expect(page.getByText(WORKBENCH_SESSION.username, { exact: true })).toBeVisible()
  await expect(page.getByText(EN.agent, { exact: true })).toBeVisible()
  await expect(page.locator('input')).toHaveCount(0)
  // Changing the password and signing out come with CHAT-TASK-104.
  await expect(page.getByRole('button', { name: EN.out })).toHaveCount(0)

  await page.getByRole('button', { name: '中文' }).click()
  await expect(page.getByRole('heading', { name: ZH.home_h })).toBeVisible()
  await expect(page.getByText(ZH.agent, { exact: true })).toBeVisible()
  await expect(page.locator('html')).toHaveAttribute('lang', 'zh-CN')

  expect(await missingPaths(page, 'home-desktop')).toEqual([])
  expect(await missingPaths(page, 'home-phone')).toEqual([])
  expect(backend.calls.map((call) => `${call.method} ${call.path}`)).toEqual([`GET ${SESSION}`])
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
    await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()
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
  await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()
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

  for (const call of backend.calls) {
    expect([`GET ${SESSION}`, `POST ${SESSION}`]).toContain(`${call.method} ${call.path}`)
    expect(call.headers).not.toHaveProperty('x-console-token')
  }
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
  await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()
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
    await expect(page.getByRole('heading', { name: EN.home_h })).toBeVisible()
    await fitsAcross(page)

    const name = page.getByText(username, { exact: true })
    await expect(name).toHaveAttribute('title', username)
    await expect(name).toHaveCSS('text-overflow', 'ellipsis')
    expect(await name.evaluate((element) => element.scrollWidth > element.clientWidth)).toBe(true)
    const role = page.getByText(EN.lead, { exact: true })
    await expect(role).toBeVisible()
    expect(await role.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
  })
})
