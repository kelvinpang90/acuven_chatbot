import { readFileSync } from 'node:fs'
import { test as base, expect, type Frame, type Locator, type Page, type Request } from '@playwright/test'

// The web chat's page tests (CHAT-TASK-170, 171, 172, 219, 220, 221, 222): the files in backend/app/widget/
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

// --- the window in the iframe (CHAT-TASK-171, 172): backend/app/widget/frame.html,
// chat.js and chat.css read from disk and served with the frame's CSP of
// DESIGN_WEB_CHAT.md 5.3, inside the real loader on a made-up website; the
// endpoints of section 13 made up below. The words are COPY.md's, read from
// docs/design/web-chat/.

export const API = `${CHAT}/api/widget/v1`
export const POLICY =
  "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; " +
  'frame-ancestors https://shop.example.com'
export const STORED = `acuven-chat:${SITE_KEY}`
export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/
export const DESKTOP = { width: 1440, height: 900 }
export const PHONE = { width: 390, height: 844 }
// Something on the website to put the focus on.
export const OUTSIDE = '<input aria-label="Somewhere else">'

export type Lang = 'en' | 'zh' | 'ms'
export const LANGS: Lang[] = ['en', 'zh', 'ms']

export function design(name: string): string {
  return readFileSync(new URL(`../../docs/design/web-chat/${name}`, import.meta.url), 'utf8')
}

// COPY.md's table: each key's words in each language.
function copyTable(): Record<Lang, Record<string, string>> {
  const words: Record<Lang, Record<string, string>> = { en: {}, zh: {}, ms: {} }
  for (const line of design('COPY.md').split('\n')) {
    const cells = line.split('|').map((cell) => cell.trim())
    const key = /^`([a-z0-9]+)`$/.exec(cells[1] ?? '')
    if (!key || cells.length < 6) continue
    words.en[key[1]] = cells[3]
    words.zh[key[1]] = cells[4]
    words.ms[key[1]] = cells[5]
  }
  return words
}

export const WORDS = copyTable()

export const CONFIG = {
  name: 'Acuven Technology',
  greeting: 'I’m Acuven’s AI assistant. I can answer questions about what we do.\n\nHow can I help you today?',
  quick_questions: [
    'What kind of systems do you build?',
    'Can you connect to the software we already use?',
    'Do you offer staff training?',
  ],
  whatsapp_url: 'https://wa.me/60123456789',
  privacy_url: 'https://www.example.com/privacy',
}

export const echo = (text: string) => `You said: ${text}`

// --- the made-up Chatbot

export interface Line {
  role: 'user' | 'assistant'
  content: string
}

export interface Sentence {
  message_id: string
  text: string
  credential: string | null
}

/**
 * How an endpoint fails: a status with the code section 13 gives it, the
 * status with `detail` as said (left out, no code at all), or null for no
 * answer at all, as with no network.
 */
export type Failure = number | { status: number; detail?: string } | null

/**
 * A confirmation card as the window's endpoints give it (CHAT-TASK-220,
 * DESIGN_INTEGRATION.md 15.18).
 */
export interface Card {
  id: string
  status: string
  code: string | null
  summary: string
  result: string | null
  expires_in: number | null
  can_recheck: boolean
  member: boolean
  seen: boolean
}

/** The summary the boards have, line breaks and all. */
export const SUMMARY = 'Order 1023\nReturn 1 × Blue T-shirt (M)\nRefund RM 59.00'

const DRAFT: Omit<Card, 'id'> = {
  status: 'draft',
  code: null,
  summary: SUMMARY,
  result: null,
  expires_in: 600,
  can_recheck: false,
  member: false,
  seen: false,
}

/** A card's two endpoints: Check again is a confirm too. */
export type Press = 'confirm' | 'cancel'

/** What a card's endpoint was given. */
export interface Pressed {
  id: string
  press: Press
  credential: string | null
  body: unknown
}

/** What a press answers: the card as it is now, with why it did not go through; or how it fails. */
export type Pressing = { action: Card; not_through?: string | null } | Failure

/** A reply, with the card it brings and whether one before holds it up, if a test gives them; or how a sentence fails. */
export type Reply = { reply: string; person?: boolean; action?: Card | null; held?: boolean } | Failure

/** What GET /actions answers (CHAT-TASK-221): the cards, or how it fails. */
export type Listing = Card[] | Failure

export type Held = 'config' | 'recall' | 'reply' | 'open' | 'end' | 'identity' | 'press' | 'list' | 'seen'

/** What POST /actions/{id}/seen was given (CHAT-TASK-222). */
export interface Seen {
  id: string
  credential: string | null
  body: unknown
}

/** What POST /identity was given (CHAT-TASK-219). */
export interface Checked {
  token: string | null
  credential: string | null
}

// The code each status has when a test gives only the status.
const CODES: Record<number, string> = {
  401: 'conversation_ended',
  403: 'cross_site_request',
  404: 'not_available',
  409: 'still_answering',
  415: 'unsupported_media_type',
  422: 'invalid_request',
  503: 'unavailable',
}

export function json(value: unknown, status = 200): Served {
  return { body: JSON.stringify(value), type: 'application/json', status }
}

function failing(failure: Failure): Served | null {
  if (failure === null) return null
  const { status, detail } = typeof failure === 'number' ? { status: failure, detail: CODES[failure] ?? 'unavailable' } : failure
  return json(detail === undefined ? {} : { detail }, status)
}

function bearer(request: Request): string | null {
  const value = request.headers()['authorization'] ?? ''
  return value.startsWith('Bearer ') ? value.slice('Bearer '.length) : null
}

export class Chatbot {
  /** What /config answers; a number is the status it fails with, null no answer at all. */
  config: Record<string, unknown> | number | null = CONFIG
  /** The languages /config was asked in. */
  readonly langs: string[] = []
  /** The bodies of POST /conversations. */
  readonly opened: unknown[] = []
  readonly said: Sentence[] = []
  /** The credentials GET /messages was given. */
  readonly recalls: (string | null)[] = []
  /** The credentials POST /conversations/end was given. */
  readonly ended: (string | null)[] = []
  /** The conversations by credential, as the server keeps them. */
  readonly kept = new Map<string, Line[]>()
  reply: (text: string, sentence: Sentence) => Reply = (text) => ({ reply: echo(text) })
  /** How the next opening, reading back and ending fail, one each time, before they work again. */
  readonly openFails: Failure[] = []
  readonly recallFails: Failure[] = []
  readonly endFails: Failure[] = []
  // Members (CHAT-TASK-219, DESIGN_INTEGRATION.md 15.12, 15.17, 15.18). A
  // token is made of plain words, `pass-<who>-<n>`; anything else is refused.
  /** The bodies of POST /identity, with the credential. */
  readonly identities: Checked[] = []
  readonly identityFails: Failure[] = []
  /** Whose each member's conversation is, by credential. */
  readonly members = new Map<string, string>()
  /** The member's conversations whose identity has lapsed. */
  readonly lapsed = new Set<string>()
  /** Every token refused, as with the website's key set wrong. */
  refuse = false
  /** POST /identity answers 200 and the identity stays lapsed even so. */
  stayLapsed = false
  expiresIn = 600
  // Cards (CHAT-TASK-220): only those made with card() have endpoints.
  /** Every press of a card's button, in order. */
  readonly presses: Pressed[] = []
  /** What a press answers, from the card as it was made: by default, confirmed it waits for the team, cancelled it is. */
  pressed: (press: Press, card: Card) => Pressing = (press, card) => ({
    action: { ...card, status: press === 'confirm' ? 'pending' : 'cancelled', expires_in: null },
  })
  /** Every card made, as the server has it now: a press answered with a card changes it. */
  readonly now = new Map<string, Card>()
  /** The credentials GET /actions was given, in order. */
  readonly lists: (string | null)[] = []
  /** What GET /actions answers: by default every card made, as it is now. */
  listing: () => Listing = () => [...this.now.values()]
  // Seen (CHAT-TASK-222): told, the card is seen from then on.
  /** Every /seen, in order. */
  readonly seens: Seen[] = []
  /** How the next /seen fail, one each time, before they work again. */
  readonly seenFails: Failure[] = []
  private made = 0
  private cards = 0
  private readonly sites: Sites
  private readonly gates: Partial<Record<Held, Promise<void>>> = {}

  constructor(sites: Sites) {
    this.sites = sites
    sites.serve(FRAME, {
      body: widgetFile('frame.html').replaceAll('{{COMMIT}}', 'c0ffee'),
      headers: { 'Content-Security-Policy': POLICY },
    })
    sites.serve(`${CHAT}/widget/v1/chat.js`, { body: widgetFile('chat.js'), type: 'text/javascript; charset=utf-8' })
    sites.serve(`${CHAT}/widget/v1/chat.css`, { body: widgetFile('chat.css'), type: 'text/css; charset=utf-8' })
    sites.serve(`${API}/config`, (request) => this.configured(request))
    sites.serve(`${API}/conversations`, (request) => this.open(request))
    sites.serve(`${API}/conversations/end`, (request) => this.end(request))
    sites.serve(`${API}/messages`, (request) => (request.method() === 'GET' ? this.recall(request) : this.answer(request)))
    sites.serve(`${API}/identity`, (request) => this.identify(request))
    sites.serve(`${API}/actions`, (request) => this.list(request))
  }

  /** A card waiting to be pressed, unless `fields` say otherwise; its three endpoints answer from now on. */
  card(fields: Partial<Card> = {}): Card {
    const card: Card = { ...DRAFT, id: `act_${++this.cards}`, ...fields }
    this.now.set(card.id, card)
    for (const press of ['confirm', 'cancel'] as const) {
      this.sites.serve(`${API}/actions/${card.id}/${press}`, (request) => this.press(request, card, press))
    }
    this.sites.serve(`${API}/actions/${card.id}/seen`, (request) => this.see(request, card.id))
    return card
  }

  /** Who a token signs in, or null if it is refused. */
  subject(token: string): string | null {
    const found = /^pass-([a-z]+)-\d+$/.exec(token)
    return this.refuse || !found ? null : found[1]
  }

  /** Hold every answer of `what` until the function given back is called. */
  hold(what: Held): () => void {
    let open = () => {}
    this.gates[what] = new Promise<void>((resolve) => {
      open = () => resolve()
    })
    return () => {
      delete this.gates[what]
      open()
    }
  }

  private async configured(request: Request): Promise<Served | null> {
    this.langs.push(new URL(request.url()).searchParams.get('lang') ?? '')
    await this.gates.config
    if (this.config === null) return null
    if (typeof this.config === 'number') return json({ detail: 'unavailable' }, this.config)
    return json(this.config)
  }

  private async open(request: Request): Promise<Served | null> {
    const body = request.postDataJSON() as { token?: string | null }
    this.opened.push(body)
    await this.gates.open
    const failure = this.openFails.shift()
    if (failure !== undefined) return failing(failure)
    const who = typeof body.token === 'string' && body.token ? this.subject(body.token) : undefined
    if (who === null) return failing({ status: 403, detail: 'identity_refused' })
    const credential = `credential-${++this.made}`
    this.kept.set(credential, [])
    if (who === undefined) return json({ credential }, 201)
    this.members.set(credential, who)
    return json({ credential, expires_in: this.expiresIn }, 201)
  }

  private async identify(request: Request): Promise<Served | null> {
    const body = request.postDataJSON() as { token: string | null }
    const credential = bearer(request)
    this.identities.push({ token: body.token, credential })
    await this.gates.identity
    const failure = this.identityFails.shift()
    if (failure !== undefined) return failing(failure)
    if (credential === null || !this.kept.has(credential)) return failing(401)
    const owner = this.members.get(credential) ?? null
    const another = { status: 409, detail: 'another_person' }
    if (body.token === null) return owner === null ? json({ expires_in: null }) : failing(another)
    const who = this.subject(body.token)
    if (who === null) return failing({ status: 403, detail: 'identity_refused' })
    if (who !== owner) return failing(another)
    if (!this.stayLapsed) this.lapsed.delete(credential)
    return json({ expires_in: this.expiresIn })
  }

  private lapsedFor(credential: string | null): boolean {
    return credential !== null && this.lapsed.has(credential)
  }

  private async recall(request: Request): Promise<Served | null> {
    const credential = bearer(request)
    this.recalls.push(credential)
    await this.gates.recall
    const failure = this.recallFails.shift()
    if (failure !== undefined) return failing(failure)
    if (this.lapsedFor(credential)) return failing({ status: 403, detail: 'identity_expired' })
    const context = credential === null ? undefined : this.kept.get(credential)
    if (context === undefined) return failing(401)
    return json({ messages: context })
  }

  private async answer(request: Request): Promise<Served | null> {
    const body = request.postDataJSON() as { message_id: string; text: string }
    const sentence = { message_id: body.message_id, text: body.text, credential: bearer(request) }
    this.said.push(sentence)
    await this.gates.reply
    const context = sentence.credential === null ? undefined : this.kept.get(sentence.credential)
    if (context === undefined) return failing(401)
    if (this.lapsedFor(sentence.credential)) return failing({ status: 403, detail: 'identity_expired' })
    const reply = this.reply(body.text, sentence)
    if (reply === null || typeof reply === 'number' || 'status' in reply) return failing(reply)
    context.push({ role: 'user', content: body.text }, { role: 'assistant', content: reply.reply })
    const answer: Record<string, unknown> = { reply: reply.reply, person: reply.person ?? false }
    if (reply.action !== undefined || reply.held !== undefined) {
      Object.assign(answer, { action: reply.action ?? null, held: reply.held ?? false })
    }
    return json(answer)
  }

  private async press(request: Request, card: Card, press: Press): Promise<Served | null> {
    const credential = bearer(request)
    this.presses.push({ id: card.id, press, credential, body: request.postDataJSON() })
    await this.gates.press
    if (this.lapsedFor(credential)) return failing({ status: 403, detail: 'identity_expired' })
    const answer = this.pressed(press, card)
    if (answer === null || typeof answer === 'number' || 'status' in answer) return failing(answer)
    this.now.set(card.id, answer.action)
    return json({ action: answer.action, not_through: answer.not_through ?? null })
  }

  private async see(request: Request, id: string): Promise<Served | null> {
    const credential = bearer(request)
    this.seens.push({ id, credential, body: request.postDataJSON() })
    await this.gates.seen
    const failure = this.seenFails.shift()
    if (failure !== undefined) return failing(failure)
    if (this.lapsedFor(credential)) return failing({ status: 403, detail: 'identity_expired' })
    const card = { ...this.now.get(id)!, seen: true }
    this.now.set(id, card)
    return json({ action: card, not_through: null })
  }

  private async list(request: Request): Promise<Served | null> {
    const credential = bearer(request)
    this.lists.push(credential)
    await this.gates.list
    if (this.lapsedFor(credential)) return failing({ status: 403, detail: 'identity_expired' })
    const answer = this.listing()
    if (Array.isArray(answer)) return json({ actions: answer })
    return failing(answer)
  }

  private async end(request: Request): Promise<Served | null> {
    const credential = bearer(request)
    this.ended.push(credential)
    await this.gates.end
    const failure = this.endFails.shift()
    if (failure !== undefined) return failing(failure)
    if (credential !== null) this.kept.delete(credential)
    return { body: '', status: 204 }
  }
}

export function setUp(sites: Sites, attributes: Record<string, string> = {}): Chatbot {
  sites.host(`${OUTSIDE}${embed(attributes)}`)
  return new Chatbot(sites)
}

// --- the page

export function iframe(page: Page): Locator {
  return page.locator('acuven-chat').locator('iframe')
}

/** Open the website, press the button, and wait for the window to be ready. */
export async function opened(page: Page, name = WORDS.en.launch): Promise<Frame> {
  await visit(page, name)
  await page.getByRole('button', { name }).click()
  const frame = await chatFrame(page)
  await expect(iframe(page)).toBeVisible()
  return frame
}

/** Reload the website and open the window again. */
export async function reopened(page: Page, name = WORDS.en.launch): Promise<Frame> {
  await page.reload()
  await expect(page.getByRole('button', { name })).toBeVisible()
  await page.getByRole('button', { name }).click()
  const frame = await chatFrame(page)
  await expect(iframe(page)).toBeVisible()
  return frame
}

export function parts(frame: Frame, words = WORDS.en) {
  return {
    log: frame.getByRole('log'),
    input: frame.getByRole('textbox', { name: words.type }),
    send: frame.getByRole('button', { name: words.send, exact: true }),
    close: frame.getByRole('button', { name: words.close }),
    chips: frame.locator('.chips .chip'),
    // Only those shown: toHaveText and toHaveCount take hidden ones too, so
    // with the window still covered they would pass before it is checked.
    bubbles: frame.locator('.log .msg:not(.dots)').filter({ visible: true }),
    dots: frame.getByRole('img', { name: words.typing }),
    person: frame.getByRole('link', { name: words.person }),
    go: frame.getByRole('link', { name: words.go }),
    privacy: frame.getByRole('link', { name: words.privacy }),
  }
}

export type Parts = ReturnType<typeof parts>

/** Type `text` and press Enter. */
export async function ask(chat: Parts, text: string): Promise<void> {
  await chat.input.fill(text)
  await chat.input.press('Enter')
}

/** How many messages the website heard from the window. */
export async function heardFromWindow(page: Page): Promise<number> {
  return page.evaluate((from) => (window as unknown as { __heard: string[] }).__heard.filter((o) => o === from).length, CHAT)
}

export async function refusedIn(frame: Frame): Promise<string[]> {
  return frame.evaluate(() => (window as unknown as { __refused: string[] }).__refused)
}

/** What in the window has the focus: its tag, and its classes after a dot. */
export async function active(frame: Frame): Promise<string> {
  return frame.evaluate(() => {
    const element = document.activeElement
    return element ? `${element.tagName.toLowerCase()}${element.className ? `.${element.className}` : ''}` : ''
  })
}

export async function stored(frame: Frame): Promise<Record<string, string>> {
  return frame.evaluate(() => Object.fromEntries(Object.entries(localStorage)))
}

export async function style(locator: Locator, ...names: string[]): Promise<string[]> {
  return locator.evaluate((element, wanted) => {
    const computed = getComputedStyle(element)
    return wanted.map((name) => computed.getPropertyValue(name))
  }, names)
}

export async function box(locator: Locator) {
  const found = await locator.boundingBox()
  expect(found).not.toBeNull()
  return found!
}

/** How far the log is from its bottom, in pixels. */
export async function fromBottom(log: Locator): Promise<number> {
  return log.evaluate((element) => element.scrollHeight - element.scrollTop - element.clientHeight)
}

/** Let the frame draw twice, so a scroll is heard. */
export async function drawn(frame: Frame): Promise<void> {
  await frame.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
}

// --- a card beside its board (CHAT-TASK-220, 221)

// What is compared of a card and its board: every element with its
// attributes and text, but where a link goes and the focus the window gives
// it; the computed styles of each part; and the business system's words.
const PIECES = ['', '.state', '.state svg', '.state .spin', '.what', '.reply', '.next', '.press', '.press button', '.press .yes', '.wa']
const PROPERTIES = ['display', 'background-color', 'color', 'border-top-color', 'border-top-width', 'border-radius', 'padding', 'margin', 'font-size', 'font-weight', 'line-height', 'white-space', 'min-height', 'gap']

export interface Look {
  shape: unknown
  styles: (string[] | null)[]
  summary: string
  result: string | null
}

export async function look(card: Locator): Promise<Look> {
  return card.evaluate(
    (root, [pieces, properties]) => {
      const kept = (element: Element) =>
        [...element.attributes]
          .map((attribute) => attribute.name)
          .filter((name) => !['tabindex', 'href', 'target', 'rel', 'referrerpolicy'].includes(name))
          .sort()
          .map((name) => `${name}=${element.getAttribute(name)}`)
      const shape = (node: Node): unknown =>
        node.nodeType === Node.TEXT_NODE
          ? node.textContent
          : [(node as Element).tagName.toLowerCase(), ...kept(node as Element), [...node.childNodes].map(shape)]
      const styles = pieces.map((piece) => {
        const found = piece ? root.querySelector(piece) : root
        if (!found) return null
        const computed = getComputedStyle(found)
        return properties.map((name) => computed.getPropertyValue(name))
      })
      return {
        shape: shape(root),
        styles,
        summary: root.querySelector('.what')?.textContent ?? '',
        result: root.querySelector('.reply')?.textContent ?? null,
      }
    },
    [PIECES, PROPERTIES] as const,
  )
}

// Each board comes in these widths and languages.
export const VARIANTS = [
  { suffix: 'desktop', lang: 'en', viewport: DESKTOP },
  { suffix: 'phone', lang: 'en', viewport: PHONE },
  { suffix: 'desktop-zh', lang: 'zh', viewport: DESKTOP },
  { suffix: 'phone-zh', lang: 'zh', viewport: PHONE },
  { suffix: 'phone-ms', lang: 'ms', viewport: PHONE },
] as const

export type Variant = (typeof VARIANTS)[number]

/** The board, opened on the website's origin with the design's own CSS; `look` is then of its card. */
export async function openBoard(page: Page, sites: Sites, name: string, variant: Variant): Promise<void> {
  const file = `action-${name}-${variant.suffix}.html`
  sites.serve(`${HOST}/boards/${file}`, { body: design(`boards/${file}`) })
  sites.serve(`${HOST}/chat.css`, { body: design('chat.css'), type: 'text/css; charset=utf-8' })
  sites.serve(`${HOST}/action.css`, { body: design('action.css'), type: 'text/css; charset=utf-8' })
  sites.serve(`${HOST}/favicon.ico`, { body: '', type: 'image/x-icon' })
  await page.goto(`${HOST}/boards/${file}`)
}

/** A touch screen, as the window asks: `(pointer: coarse)`. */
export async function touchScreen(page: Page): Promise<void> {
  await page.addInitScript((chat) => {
    if (location.origin !== chat) return
    const real = window.matchMedia.bind(window)
    window.matchMedia = (query: string) =>
      query.includes('pointer: coarse') ? ({ matches: true, media: query } as MediaQueryList) : real(query)
  }, CHAT)
}
