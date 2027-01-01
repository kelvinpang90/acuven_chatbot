import {
  CHAT,
  CLOSE,
  ELSEWHERE,
  FRAME,
  HOST,
  LOADER,
  READY,
  SITE_KEY,
  chatFrame,
  embed,
  expect,
  focused,
  heard,
  refused,
  say,
  sayingReady,
  test,
  visit,
} from './widget'
import type { Locator, Page } from '@playwright/test'

// The button and the window's frame on a website (CHAT-TASK-170):
// backend/app/widget/loader.js, DESIGN_WEB_CHAT.md W-1, W-7, 5.3, and the
// part of docs/design/web-chat/README.md that is the loader's. The words are
// COPY.md's.

const COPY = {
  en: {
    launch: 'Chat with us',
    opening: 'Opening chat…',
    off: 'Chat isn’t available right now',
    off2: 'Please try again later.',
    close: 'Close chat',
  },
  zh: { launch: '在线咨询', opening: '正在打开…', off: '在线咨询暂时用不了', off2: '请稍后再试。', close: '关闭窗口' },
  ms: {
    launch: 'Sembang dengan kami',
    opening: 'Membuka sembang…',
    off: 'Sembang tidak tersedia buat masa ini',
    off2: 'Sila cuba lagi nanti.',
    close: 'Tutup sembang',
  },
}

const DESKTOP = { width: 1440, height: 900 }
const PHONE = { width: 390, height: 844 }

function launcher(page: Page, name = COPY.en.launch) {
  return page.getByRole('button', { name })
}

function panel(page: Page) {
  return page.getByRole('dialog')
}

function iframe(page: Page) {
  return page.locator('acuven-chat').locator('iframe')
}

function opening(page: Page, text = COPY.en.opening) {
  return panel(page).getByRole('status').filter({ hasText: text })
}

function off(page: Page) {
  return panel(page).getByRole('alert')
}

async function box(locator: Locator) {
  const found = await locator.boundingBox()
  expect(found).not.toBeNull()
  return found!
}

// --- nothing until pressed

test('only the loader is fetched until the button is pressed, then the iframe with the site_key and language', async ({ page, sites }) => {
  sites.host(`<h1>A website</h1>${embed()}`)
  await visit(page)
  await page.waitForLoadState('networkidle')
  expect(sites.requests).toEqual([`${HOST}/`, LOADER])
  await expect(iframe(page)).toHaveCount(0)

  await launcher(page).click()
  await expect(iframe(page)).toHaveCount(1)
  await chatFrame(page)
  expect(sites.frames()).toEqual([`${FRAME}?site_key=${SITE_KEY}&lang=en`])
  await expect(iframe(page)).toHaveAttribute('src', `${FRAME}?site_key=${SITE_KEY}&lang=en`)
  await expect(iframe(page)).toHaveAttribute('title', COPY.en.launch)
})

test('put on the page twice, there is one button', async ({ page, sites }) => {
  sites.host(`${embed()}<p>Hello</p>${embed()}`)
  await visit(page)
  await page.waitForLoadState('networkidle')
  await expect(page.locator('acuven-chat')).toHaveCount(1)
  await expect(launcher(page)).toHaveCount(1)
  await launcher(page).click()
  await chatFrame(page)
  expect(sites.frames()).toHaveLength(1)
})

// --- opening, ready, not available

test('pressed, it says opening until the window is ready, then lays the window over and hands it the focus', async ({ page, sites }) => {
  sites.host(embed())
  await visit(page)
  await launcher(page).click()
  await expect(opening(page)).toBeVisible()
  await expect(launcher(page)).toBeHidden()
  await expect(panel(page).getByRole('button', { name: COPY.en.close })).toBeVisible()
  expect(await focused(page)).toBe('close')
  const frame = await chatFrame(page)
  await expect(iframe(page)).toBeHidden()

  await say(frame, READY)
  await expect(iframe(page)).toBeVisible()
  await expect(opening(page)).toBeHidden()
  expect(await focused(page)).toBe('iframe')
  expect(await frame.evaluate(() => document.hasFocus())).toBe(true)
})

test('ten seconds without ready: the iframe goes, "not available" stays; a late message changes nothing; closed and pressed again it tries again', async ({ page, sites }) => {
  await page.clock.install()
  sites.host(embed())
  await visit(page)
  await launcher(page).click()
  await chatFrame(page)
  const first = await page.evaluateHandle(
    () => document.querySelector('acuven-chat')!.shadowRoot!.querySelector('iframe')!.contentWindow,
  )

  // The fake clock also runs on by itself, a little, between these steps.
  await page.clock.runFor(5_000)
  await expect(opening(page)).toBeVisible()
  await expect(iframe(page)).toHaveCount(1)
  await page.clock.runFor(5_000)
  await expect(off(page)).toContainText(COPY.en.off)
  await expect(off(page)).toContainText(COPY.en.off2)
  await expect(opening(page)).toBeHidden()
  await expect(iframe(page)).toHaveCount(0)

  // What the first iframe says now, after it was taken away.
  const late = (source: unknown) =>
    window.dispatchEvent(new MessageEvent('message', { data: { type: 'acuven-chat:ready' }, origin: 'https://chat.example.net', source: source as Window }))
  await page.evaluate(late, first)
  await expect(off(page)).toBeVisible()
  await expect(iframe(page)).toHaveCount(0)

  await panel(page).getByRole('button', { name: COPY.en.close }).click()
  await expect(panel(page)).toBeHidden()
  expect(await focused(page)).toBe('launch')

  await launcher(page).click()
  await expect(opening(page)).toBeVisible()
  await expect(off(page)).toHaveCount(0)
  await expect.poll(() => sites.frames().length).toBe(2)
  const second = await chatFrame(page)
  await page.evaluate(late, first)
  await page.clock.runFor(5_000)
  await expect(opening(page)).toBeVisible()
  await expect(iframe(page)).toBeHidden()

  await say(second, READY)
  await expect(iframe(page)).toBeVisible()
  await page.clock.runFor(10_000)
  await expect(iframe(page)).toBeVisible()
  await expect(off(page)).toHaveCount(0)
})

test('only its own iframe, on the loader’s origin, is listened to', async ({ page, sites }) => {
  sites.serve(`${CHAT}/other`, { body: sayingReady() })
  sites.serve(`${ELSEWHERE}/forged`, { body: sayingReady() })
  sites.host(embed())
  await visit(page)
  await launcher(page).click()
  const frame = await chatFrame(page)

  // The website itself.
  await page.evaluate((data) => window.postMessage(data, '*'), READY)
  await heard(page, HOST)
  // Another window on the Chatbot's origin.
  await page.evaluate((src) => {
    const other = document.createElement('iframe')
    other.src = src
    document.body.append(other)
  }, `${CHAT}/other`)
  await heard(page, CHAT)
  // Its own iframe, saying something else.
  await say(frame, { type: 'acuven-chat:hello' })
  await say(frame, 'acuven-chat:ready')
  await heard(page, CHAT, 3)
  await expect(opening(page)).toBeVisible()
  await expect(iframe(page)).toBeHidden()

  // Its own iframe, gone to another origin.
  await frame.goto(`${ELSEWHERE}/forged`)
  await heard(page, ELSEWHERE)
  await expect(opening(page)).toBeVisible()
  await expect(iframe(page)).toBeHidden()
})

// --- closing, Esc and the focus

test('Esc closes it and the focus goes back to the button; a window that was ready is only hidden', async ({ page, sites }) => {
  sites.host(embed())
  await visit(page)
  await launcher(page).click()
  await expect(opening(page)).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(panel(page)).toBeHidden()
  await expect(launcher(page)).toBeVisible()
  expect(await focused(page)).toBe('launch')
  await expect(iframe(page)).toHaveCount(0)

  await page.keyboard.press('Enter')
  const frame = await chatFrame(page)
  await say(frame, READY)
  await expect(iframe(page)).toBeVisible()
  await frame.evaluate(() => {
    document.body.dataset.kept = 'yes'
  })

  await say(frame, CLOSE)
  await expect(panel(page)).toBeHidden()
  expect(await focused(page)).toBe('launch')

  await launcher(page).click()
  await expect(iframe(page)).toBeVisible()
  await expect(opening(page)).toHaveCount(0)
  expect(await focused(page)).toBe('iframe')
  expect(await frame.evaluate(() => document.body.dataset.kept)).toBe('yes')
  await expect(iframe(page)).toHaveCount(1)
})

test('Esc closes "not available" too', async ({ page, sites }) => {
  await page.clock.install()
  sites.host(embed())
  await visit(page)
  await launcher(page).click()
  await page.clock.runFor(10_000)
  await expect(off(page)).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(panel(page)).toBeHidden()
  expect(await focused(page)).toBe('launch')
})

// --- the website's CSP

test('a website whose CSP allows no inline style still gets the button and the frame drawn right', async ({ page, sites }) => {
  sites.host(embed(), {
    headers: {
      'Content-Security-Policy': `default-src 'none'; script-src ${CHAT}; frame-src ${CHAT}; img-src data:`,
    },
  })
  await page.setViewportSize(DESKTOP)
  await visit(page)
  const button = launcher(page)
  const drawn = await button.evaluate((element) => {
    const style = getComputedStyle(element)
    return [style.position, style.backgroundColor, style.color, style.borderRadius, style.height]
  })
  expect(drawn).toEqual(['fixed', 'rgb(21, 87, 224)', 'rgb(255, 255, 255)', '28px', '56px'])
  const at = await box(button)
  expect([at.x + at.width, at.y + at.height]).toEqual([1416, 876])

  await button.click()
  expect(await box(panel(page))).toEqual({ x: 1016, y: 216, width: 400, height: 660 })
  const spinning = await panel(page).locator('.spin').evaluate((element) => getComputedStyle(element).animationName)
  expect(spinning).toBe('wc-spin')
  expect(await refused(page)).toEqual([])
})

// --- where it is drawn

test('on a desktop it is a panel in the corner, shorter on a short window, and the window fills it', async ({ page, sites }) => {
  sites.host(embed())
  await page.setViewportSize(DESKTOP)
  await visit(page)
  const at = await box(launcher(page))
  expect([at.x + at.width, at.y + at.height, at.height]).toEqual([1416, 876, 56])
  await expect(launcher(page)).toHaveText(COPY.en.launch)

  await launcher(page).click()
  expect(await box(panel(page))).toEqual({ x: 1016, y: 216, width: 400, height: 660 })
  const frame = await chatFrame(page)
  await say(frame, READY)
  await expect(iframe(page)).toBeVisible()
  expect(await box(iframe(page))).toEqual({ x: 1016, y: 216, width: 400, height: 660 })

  await page.setViewportSize({ width: 1440, height: 500 })
  await expect.poll(async () => (await box(panel(page))).height).toBe(452)
  expect(await box(panel(page))).toEqual({ x: 1016, y: 24, width: 400, height: 452 })
  // The website still scrolls under a panel.
  expect(await page.evaluate(() => document.body.style.position)).toBe('')
})

test('narrower than 600 it fills the screen, the website holds still and is back where it was when closed', async ({ page, sites }) => {
  sites.host(`${embed()}<div class="tall">A long page</div>`, {
    head: '<style>html { scroll-behavior: smooth } .tall { height: 5000px }</style>',
  })
  await page.setViewportSize(PHONE)
  await visit(page)
  const at = await box(launcher(page))
  expect(at).toEqual({ x: 318, y: 772, width: 56, height: 56 })
  await expect(launcher(page)).toHaveAccessibleName(COPY.en.launch)

  await page.evaluate(() => window.scrollTo({ top: 1500, behavior: 'instant' }))
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(1500)
  const before = await page.evaluate(() => document.body.getBoundingClientRect().top)

  await launcher(page).click()
  expect(await box(panel(page))).toEqual({ x: 0, y: 0, width: 390, height: 844 })
  expect(await page.evaluate(() => document.body.getBoundingClientRect().top)).toBe(before)
  await page.mouse.move(195, 400)
  await page.mouse.wheel(0, 800)
  await page.waitForTimeout(200)
  expect(await page.evaluate(() => [document.body.getBoundingClientRect().top, document.scrollingElement!.scrollTop])).toEqual([before, 0])

  const frame = await chatFrame(page)
  await say(frame, READY)
  await expect(iframe(page)).toBeVisible()
  expect(await box(iframe(page))).toEqual({ x: 0, y: 0, width: 390, height: 844 })
  const sheet = await page.evaluate(() =>
    Array.from(document.querySelector('acuven-chat')!.shadowRoot!.adoptedStyleSheets[0].cssRules, (rule) => rule.cssText).join('\n'),
  )
  for (const side of ['top', 'right', 'bottom', 'left']) expect(sheet).toContain(`env(safe-area-inset-${side}`)

  await say(frame, CLOSE)
  await expect(panel(page)).toBeHidden()
  expect(await page.evaluate(() => [window.scrollY, document.body.style.position, document.documentElement.style.overflow])).toEqual([1500, '', ''])
})

test('the frame follows the visual viewport when a keyboard comes up, and goes back when it goes', async ({ page, sites }) => {
  sites.host(embed())
  await page.setViewportSize(PHONE)
  await visit(page)
  await launcher(page).click()
  await say(await chatFrame(page), READY)
  await expect(iframe(page)).toBeVisible()

  const keyboard = (height: number | null, offsetTop: number) =>
    page.evaluate(
      ([height, offsetTop]) => {
        const viewport = window.visualViewport!
        if (height === null) {
          delete (viewport as unknown as Record<string, unknown>).height
          delete (viewport as unknown as Record<string, unknown>).offsetTop
        } else {
          Object.defineProperty(viewport, 'height', { configurable: true, get: () => height })
          Object.defineProperty(viewport, 'offsetTop', { configurable: true, get: () => offsetTop })
        }
        viewport.dispatchEvent(new Event('resize'))
      },
      [height, offsetTop] as const,
    )

  await keyboard(500, 0)
  await expect.poll(async () => (await box(panel(page))).height).toBe(500)
  expect(await box(panel(page))).toEqual({ x: 0, y: 0, width: 390, height: 500 })
  expect(await box(iframe(page))).toEqual({ x: 0, y: 0, width: 390, height: 500 })

  await keyboard(500, 120)
  await expect.poll(async () => (await box(panel(page))).y).toBe(120)

  await keyboard(null, 0)
  await expect.poll(async () => (await box(panel(page))).height).toBe(844)
  expect((await box(panel(page))).y).toBe(0)
})

test('with reduced motion asked for, nothing spins', async ({ page, sites }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  sites.host(embed())
  await visit(page)
  await launcher(page).click()
  await expect(opening(page)).toBeVisible()
  const spinning = await panel(page).locator('.spin').evaluate((element) => getComputedStyle(element).animationName)
  expect(spinning).toBe('none')
})

// --- the words, in the language of the embed code or the page

const LANGUAGES: { title: string; attributes?: Record<string, string>; lang?: string; is: keyof typeof COPY }[] = [
  { title: 'data-lang zh', attributes: { 'data-lang': 'zh' }, lang: 'en', is: 'zh' },
  { title: 'data-lang ms', attributes: { 'data-lang': 'ms' }, is: 'ms' },
  { title: 'html lang zh-CN', lang: 'zh-CN', is: 'zh' },
  { title: 'html lang ms-MY', lang: 'ms-MY', is: 'ms' },
  { title: 'html lang en-GB', lang: 'en-GB', is: 'en' },
  { title: 'html lang fr', lang: 'fr', is: 'en' },
  { title: 'no language at all', is: 'en' },
  { title: 'data-lang not known, html lang zh-Hant-TW', attributes: { 'data-lang': 'xx' }, lang: 'zh-Hant-TW', is: 'zh' },
]

for (const { title, attributes, lang, is } of LANGUAGES) {
  test(`the words are COPY.md's in the language of ${title}`, async ({ page, sites }) => {
    const copy = COPY[is]
    await page.clock.install()
    sites.host(embed(attributes), { lang })
    await page.setViewportSize(DESKTOP)
    await visit(page, copy.launch)
    await expect(launcher(page, copy.launch)).toHaveText(copy.launch)

    await launcher(page, copy.launch).click()
    await expect(page.getByRole('dialog', { name: copy.launch })).toBeVisible()
    await expect(opening(page, copy.opening)).toHaveText(copy.opening)
    await expect(panel(page).getByRole('button', { name: copy.close })).toBeVisible()
    await chatFrame(page)
    expect(sites.frames()).toEqual([`${FRAME}?site_key=${SITE_KEY}&lang=${is}`])
    await expect(iframe(page)).toHaveAttribute('title', copy.launch)

    await page.clock.runFor(10_000)
    await expect(off(page).getByRole('heading')).toHaveText(copy.off)
    await expect(off(page).locator('p')).toHaveText(copy.off2)
  })
}

test('the language is the one the page has when the button is pressed', async ({ page, sites }) => {
  sites.host(embed(), { lang: 'en' })
  await visit(page)
  await page.evaluate(() => {
    document.documentElement.lang = 'ms-MY'
  })
  await launcher(page).click()
  await expect(opening(page, COPY.ms.opening)).toBeVisible()
  await chatFrame(page)
  expect(sites.frames()).toEqual([`${FRAME}?site_key=${SITE_KEY}&lang=ms`])
  await page.keyboard.press('Escape')
  await expect(launcher(page, COPY.ms.launch)).toBeVisible()
})

// --- the contract's queue

test('the commands a website queues, before the loader and after, are taken; the function is not called until the window asks', async ({ page, sites }) => {
  const queue = `
    window.AcuvenChat = window.AcuvenChat || { q: [] };
    AcuvenChat.q.push(["identityProvider", async () => { window.asked = true; return null }]);
  `
  sites.host(`<script>${queue}</script>${embed()}`)
  await visit(page)
  // The same, once the loader has run.
  await page.evaluate(() => {
    const host = window as unknown as { AcuvenChat?: { q: unknown[] }; asked?: boolean }
    host.AcuvenChat = host.AcuvenChat || { q: [] }
    host.AcuvenChat.q.push([
      'identityProvider',
      async () => {
        host.asked = true
        return null
      },
    ])
    host.AcuvenChat.q.push(['logout'])
  })
  await launcher(page).click()
  await say(await chatFrame(page), READY)
  await expect(iframe(page)).toBeVisible()
  expect(await page.evaluate(() => (window as unknown as { asked?: boolean }).asked)).toBeUndefined()
  await expect(page.locator('acuven-chat')).toHaveCount(1)
})

// --- tokens, opened and logout (CHAT-TASK-219, DESIGN_INTEGRATION.md 15.20).
// The tokens are plain words: the secret scan before a push knows only their shape.

const OPENED = { type: 'acuven-chat:opened' }
const LOGOUT = { type: 'acuven-chat:logout' }
const request = (id: string) => ({ type: 'acuven-chat:token-request', id })

// The website's function, as a test sets it: `window.give` is what it does.
const PROVIDER = `<script>
window.AcuvenChat = window.AcuvenChat || { q: [] };
window.calls = 0;
AcuvenChat.q.push(["identityProvider", function () { window.calls++; return window.give() }]);
</script>`

/** The window ready, and what it hears kept in it: where each came from, and what. */
async function readyFrame(page: Page) {
  await launcher(page).click()
  const frame = await chatFrame(page)
  await frame.evaluate(() => {
    const kept = window as unknown as { got: [string, unknown][] }
    kept.got = []
    window.addEventListener('message', (event) => kept.got.push([event.origin, event.data]))
  })
  await say(frame, READY)
  await expect(iframe(page)).toBeVisible()
  return frame
}

async function got(frame: Awaited<ReturnType<typeof chatFrame>>): Promise<[string, unknown][]> {
  return frame.evaluate(() => (window as unknown as { got: [string, unknown][] }).got)
}

async function gives(page: Page, body: string): Promise<void> {
  await page.evaluate((code) => {
    ;(window as unknown as { give: unknown }).give = new Function(code)
  }, body)
}

const GIVEN: [string, string, Record<string, unknown>][] = [
  ['a string', "return 'pass-alice-1'", { token: 'pass-alice-1' }],
  ['a promise of a string', "return Promise.resolve('pass-alice-2')", { token: 'pass-alice-2' }],
  ['null', 'return null', { token: null }],
  ['undefined', 'return undefined', { token: null }],
  ['an empty string', "return ''", { token: null }],
  ['a number', 'return 42', { failed: true }],
  ['a throw', "throw new Error('no token')", { failed: true }],
  ['a rejected promise', "return Promise.reject(new Error('no token'))", { failed: true }],
]

for (const [title, body, answer] of GIVEN) {
  test(`the website's function giving ${title}: the window is answered with its id, on the Chatbot's origin`, async ({ page, sites }) => {
    sites.host(`${PROVIDER}${embed()}`)
    await visit(page)
    await gives(page, body)
    const frame = await readyFrame(page)
    await say(frame, request('one'))
    await expect.poll(() => got(frame)).toEqual([[HOST, { type: 'acuven-chat:token', id: 'one', ...answer }]])
    expect(await page.evaluate(() => (window as unknown as { calls: number }).calls)).toBe(1)
  })
}

test('no function given is no one signed in; five seconds without a token is failed; the later function is used', async ({ page, sites }) => {
  await page.clock.install()
  sites.host(embed())
  await visit(page)
  const frame = await readyFrame(page)
  await say(frame, request('none'))
  await expect.poll(() => got(frame)).toEqual([[HOST, { type: 'acuven-chat:token', id: 'none', token: null }]])

  await page.evaluate(() => {
    const host = window as unknown as { AcuvenChat: { q: unknown[] } }
    host.AcuvenChat.q.push(['identityProvider', () => 'pass-first-1'])
    host.AcuvenChat.q.push(['identityProvider', () => new Promise(() => {})])
  })
  await say(frame, request('slow'))
  await page.clock.runFor(4_000)
  expect(await got(frame)).toHaveLength(1)
  await page.clock.runFor(1_000)
  await expect.poll(async () => (await got(frame))[1]).toEqual([HOST, { type: 'acuven-chat:token', id: 'slow', failed: true }])
})

test('commands queued before the loader are done in order; logout then tells the window, and a token asked for before it is not given', async ({ page, sites }) => {
  const queue = `<script>
    window.AcuvenChat = { q: [] };
    AcuvenChat.q.push(["identityProvider", function () { return "pass-early-1" }]);
    AcuvenChat.q.push(["logout"]);
    AcuvenChat.q.push(["identityProvider", function () { return new Promise(function (resolve) { window.release = resolve }) }]);
  </script>`
  sites.host(`${queue}${embed()}`)
  await visit(page)
  const frame = await readyFrame(page)
  // Nothing was there to tell of the logout before the window.
  expect(await got(frame)).toEqual([])

  await say(frame, request('before'))
  await expect.poll(() => page.evaluate(() => typeof (window as unknown as { release?: unknown }).release)).toBe('function')
  await page.evaluate(() => (window as unknown as { AcuvenChat: { q: unknown[] } }).AcuvenChat.q.push(['logout']))
  await expect.poll(() => got(frame)).toEqual([[HOST, LOGOUT]])
  await page.evaluate(() => (window as unknown as { release: (token: string) => void }).release('pass-late-1'))
  await page.waitForTimeout(300)
  expect(await got(frame)).toEqual([[HOST, LOGOUT]])
})

test('opened is told to a window that was ready, each time it is shown again, and not the first time', async ({ page, sites }) => {
  sites.host(embed())
  await visit(page)
  const frame = await readyFrame(page)
  expect(await got(frame)).toEqual([])
  for (const times of [1, 2]) {
    await say(frame, CLOSE)
    await expect(panel(page)).toBeHidden()
    expect(await got(frame)).toHaveLength(times - 1)
    await launcher(page).click()
    await expect(iframe(page)).toBeVisible()
    await expect.poll(async () => (await got(frame)).length).toBe(times)
  }
  expect(await got(frame)).toEqual([
    [HOST, OPENED],
    [HOST, OPENED],
  ])
})

test('a token is asked for only by its own iframe on the Chatbot’s origin, and given only there', async ({ page, sites }) => {
  sites.serve(`${CHAT}/other`, { body: '<!doctype html><html><head><link rel="icon" href="data:,"></head><body></body></html>' })
  sites.serve(`${ELSEWHERE}/forged`, { body: '<!doctype html><html><head><link rel="icon" href="data:,"></head><body></body></html>' })
  sites.host(`${PROVIDER}${embed()}`)
  await visit(page)
  await gives(page, "return new Promise(function (resolve) { window.release = resolve })")
  const frame = await readyFrame(page)
  const calls = () => page.evaluate(() => (window as unknown as { calls: number }).calls)

  // The website itself, and another window on the Chatbot's origin.
  await page.evaluate((data) => window.postMessage(data, '*'), request('page'))
  await page.evaluate((src) => {
    const other = document.createElement('iframe')
    other.src = src
    document.body.append(other)
  }, `${CHAT}/other`)
  const isOther = (found: { url(): string }) => found.url() === `${CHAT}/other`
  await expect.poll(() => page.frames().some(isOther)).toBe(true)
  const other = page.frames().find(isOther)!
  await other.waitForLoadState()
  await say(other, request('other'))
  await heard(page, CHAT, 2)
  expect(await calls()).toBe(0)

  // Its own, asking; then gone to another origin before the token comes: not given there.
  await say(frame, request('own'))
  await expect.poll(calls).toBe(1)
  await frame.goto(`${ELSEWHERE}/forged`)
  await frame.evaluate(() => {
    const kept = window as unknown as { got: unknown[] }
    kept.got = []
    window.addEventListener('message', (event) => kept.got.push(event.data))
  })
  await page.evaluate(() => (window as unknown as { release: (token: string) => void }).release('pass-alice-1'))
  await page.waitForTimeout(300)
  expect(await frame.evaluate(() => (window as unknown as { got: unknown[] }).got)).toEqual([])
  // From another origin, it is not asked at all.
  await say(frame, request('forged'))
  await heard(page, ELSEWHERE)
  expect(await calls()).toBe(1)
})
