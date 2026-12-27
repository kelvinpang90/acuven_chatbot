import { readFileSync } from 'node:fs'
import { test as base, expect, type Frame, type Page, type Request } from '@playwright/test'

// The web chat's page tests (CHAT-TASK-170, 171): the files in backend/app/widget/
// read from disk, on a made-up website and a made-up Chatbot, two origins,
// every request answered here. Not the console's fixtures: those answer one
// origin, the preview server's, and these never ask it for anything.

export { expect }

/** The website that embeds the chat, the Chatbot it comes from, and a third origin. */
export const HOST = 'https://shop.example.com'
export const CHAT = 'https://chat.example.net'
export const ELSEWHERE = 'https://elsewhere.example.org'

export const SITE_KEY = 'ws_0123456789abcdef01234567'
export const LOADER = `${CHAT}/widget/v1/loader.js`
export const FRAME = `${CHAT}/widget/v1/frame`

/** The window's two messages to the website (DESIGN_WEB_CHAT.md section 13). */
export const READY = { type: 'acuven-chat:ready' }
export const CLOSE = { type: 'acuven-chat:close' }

/** One of the widget's files as it is on disk. */
export function widgetFile(name: string): string {
  return readFileSync(new URL(`../../backend/app/widget/${name}`, import.meta.url), 'utf8')
}

/** The embed code of the contract, section 8, with `attributes` besides. */
export function embed(attributes: Record<string, string> = {}): string {
  const more = Object.entries(attributes)
    .map(([name, value]) => ` ${name}="${value}"`)
    .join('')
  return `<script src="${LOADER}" async data-site-key="${SITE_KEY}"${more}></script>`
}

/** What one address answers. */
export interface Served {
  body: string
  type?: string
  headers?: Record<string, string>
  /** 200 unless said. */
  status?: number
}

/** What an address answers: always the same, or worked out for each request; null is no answer at all, as with no network. */
export type Answer = Served | ((request: Request) => Served | null | Promise<Served | null>)

// No favicon is asked for: an icon of no bytes, given in the page.
const NO_ICON = '<link rel="icon" href="data:,">'

/** The window in its iframe, made up: a page that says nothing until a test makes it. */
export const FAKE_WINDOW = `<!doctype html><html><head><meta charset="utf-8">${NO_ICON}</head><body><p>The window</p></body></html>`

/** A page whose script tells its parent it is ready the moment it loads, whoever it is. */
export function sayingReady(): string {
  return `<!doctype html><html><head>${NO_ICON}<script>parent.postMessage(${JSON.stringify(READY)}, '*')</script></head><body></body></html>`
}

/** The made-up internet: what each address, query aside, answers; and every request made, in order. */
export class Sites {
  readonly requests: string[] = []
  /** Whether some request was answered with an error, or not at all, as a test chose. */
  failed = false
  private readonly pages = new Map<string, Answer>([
    [LOADER, { body: widgetFile('loader.js'), type: 'text/javascript; charset=utf-8' }],
    [FRAME, { body: FAKE_WINDOW }],
  ])

  serve(address: string, answer: Answer): void {
    this.pages.set(address, answer)
  }

  find(address: string): Answer | undefined {
    return this.pages.get(address)
  }

  /** The website's page at HOST/, with `body` in it. */
  host(body: string, options: { lang?: string; head?: string; headers?: Record<string, string> } = {}): void {
    const lang = options.lang === undefined ? '' : ` lang="${options.lang}"`
    this.serve(`${HOST}/`, {
      body:
        `<!doctype html><html${lang}><head><meta charset="utf-8">` +
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">' +
        `${NO_ICON}<title>A website</title>${options.head ?? ''}</head><body>${body}</body></html>`,
      headers: options.headers,
    })
  }

  /** The addresses the iframe was made with, in order. */
  frames(): string[] {
    return this.requests.filter((address) => address.startsWith(`${FRAME}?`))
  }
}

// Kept by a script of the test's, which no CSP stops: in every page and frame,
// what its CSP refused; in the website's own page, where each message it heard
// came from.
const LISTENING = `
window.__refused = []
document.addEventListener('securitypolicyviolation', (event) => window.__refused.push(event.violatedDirective))
if (window === window.top) {
  window.__heard = []
  window.addEventListener('message', (event) => window.__heard.push(event.origin))
}
`

/**
 * Every test gets the made-up internet. It fails if a page threw or logged an
 * error, or asked for an address nothing answers.
 */
export const test = base.extend<{ sites: Sites }>({
  sites: [
    async ({ context }, use) => {
      const sites = new Sites()
      const problems: string[] = []
      context.on('weberror', (failure) => problems.push(`a page threw: ${failure.error().message}`))
      context.on('console', (message) => {
        if (message.type() !== 'error') return
        // What the browser says of an answer a test chose to be an error, or none.
        if (sites.failed && message.text().startsWith('Failed to load resource')) return
        problems.push(`a page logged: ${message.text()}`)
      })
      await context.addInitScript({ content: LISTENING })
      await context.route('**/*', async (route) => {
        const url = new URL(route.request().url())
        sites.requests.push(url.href)
        const answer = sites.find(`${url.origin}${url.pathname}`)
        if (answer === undefined) {
          problems.push(`nothing answers ${url.href}`)
          return route.abort()
        }
        const served = typeof answer === 'function' ? await answer(route.request()) : answer
        const status = served?.status ?? 200
        if (served === null || status >= 400) sites.failed = true
        if (served === null) return route.abort('failed')
        return route.fulfill({
          status,
          contentType: served.type ?? 'text/html; charset=utf-8',
          headers: served.headers,
          body: served.body,
        })
      })
      await use(sites)
      expect(problems).toEqual([])
    },
    { auto: true },
  ],
})

/** Open the website and wait for the button. */
export async function visit(page: Page, name = 'Chat with us'): Promise<void> {
  await page.goto(`${HOST}/`)
  await expect(page.getByRole('button', { name })).toBeVisible()
}

/** The loader's iframe, once it has an address of the window's. */
export async function chatFrame(page: Page): Promise<Frame> {
  const ours = () => page.frames().filter((frame) => frame.url().startsWith(`${FRAME}?`))
  await expect.poll(() => ours().length).toBe(1)
  return ours()[0]
}

/** `frame` posts `data` to the website, as a window would. */
export async function say(frame: Frame, data: unknown): Promise<void> {
  await frame.evaluate((sent) => parent.postMessage(sent, '*'), data)
}

/** Wait until the website has heard `count` messages from `origin`. */
export async function heard(page: Page, origin: string, count = 1): Promise<void> {
  await expect
    .poll(() => page.evaluate((from) => (window as unknown as { __heard: string[] }).__heard.filter((o) => o === from).length, origin))
    .toBe(count)
}

/** What the website's CSP refused so far. */
export async function refused(page: Page): Promise<string[]> {
  return page.evaluate(() => (window as unknown as { __refused: string[] }).__refused)
}

/** What has the focus: the launch or close button, the iframe, or `body` when nothing of the chat has. */
export async function focused(page: Page): Promise<string> {
  return page.evaluate(() => {
    const active = document.querySelector('acuven-chat')?.shadowRoot?.activeElement
    if (!active) return document.activeElement?.tagName.toLowerCase() ?? ''
    return active.tagName === 'IFRAME' ? 'iframe' : active.className
  })
}
