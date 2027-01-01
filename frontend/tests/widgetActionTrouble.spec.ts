import type { Frame, Locator, Page } from '@playwright/test'
import {
  API,
  CONFIG,
  LANGS,
  OUTSIDE,
  VARIANTS,
  WORDS,
  Chatbot,
  ask,
  chatFrame,
  echo,
  embed,
  expect,
  iframe,
  look,
  openBoard,
  opened,
  parts,
  setUp,
  test,
  visit,
  type Card,
  type Failure,
  type Lang,
  type Listing,
  type Sites,
} from './widget'

// A card's press not answered as it should be (CHAT-TASK-221):
// DESIGN_INTEGRATION.md section 9 and 15.21, the README's "按了没有正常答复"
// of docs/design/web-chat/, one test for each of its cells that can happen;
// the boards action-notsent, action-offline, action-first and action-late; the
// words COPY.md's. Tokens are plain words, `pass-<who>-<n>`: the secret scan
// before a push knows only their shape.

const ACTIONS = { ...CONFIG, actions: true }
const NOW = '2027-01-01T09:00:00.000Z'
const AGAIN = 15_000

type Words = Record<string, string>
type Button = 'confirm' | 'recheck' | 'cancel'

function cardSite(sites: Sites, lang: Lang = 'en'): Chatbot {
  const bot = setUp(sites, lang === 'en' ? {} : { 'data-lang': lang })
  bot.config = ACTIONS
  return bot
}

/** What the next replies bring: a card, or the fixed words of a reply held up by one before. */
type Next = Card | 'first' | 'wait'

/** In an open window, a way to have the next sentence's reply bring a card, or be held up. */
function cardsIn(frame: Frame, bot: Chatbot, lang: Lang = 'en') {
  const words = WORDS[lang]
  const chat = parts(frame, words)
  const next: Next[] = []
  bot.reply = (text) => {
    const coming = next.shift()
    if (coming === undefined) return { reply: echo(text) }
    if (typeof coming === 'string') return { reply: words[coming], action: null, held: true }
    return { reply: words.ask, action: coming }
  }
  const offer = async (card: Card): Promise<Locator> => {
    next.push(card)
    const before = await frame.locator('.act').count()
    await ask(chat, `About ${card.id}`)
    await expect(frame.locator('.act')).toHaveCount(before + 1)
    return frame.locator('.act').nth(before)
  }
  const heldUp = async (why: 'first' | 'wait'): Promise<void> => {
    next.push(why)
    await ask(chat, 'I want a refund for the T-shirt')
    await expect(chat.bubbles.last()).toHaveText(words[why])
  }
  return { frame, chat, words, offer, heldUp }
}

async function openCards(page: Page, bot: Chatbot, lang: Lang = 'en') {
  return cardsIn(await opened(page, WORDS[lang].launch), bot, lang)
}

function button(card: Locator, name: string): Locator {
  return card.getByRole('button', { name, exact: true })
}

/** The card a press of `what` is made on. */
function cardFor(bot: Chatbot, what: Button, fields: Partial<Card> = {}): Card {
  return bot.card(what === 'recheck' ? { status: 'unknown', can_recheck: true, expires_in: null, ...fields } : fields)
}

// Every line of COPY.md's that says nothing was submitted.
const NOT_SUBMITTED = ['notsent', 'changed', 'shut', 'expired', 'cancelled']

async function nothingSubmittedSaid(frame: Frame, words: Words): Promise<void> {
  for (const key of NOT_SUBMITTED) await expect(frame.locator('body')).not.toContainText(words[key])
}

async function pausedClock(page: Page): Promise<void> {
  await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
  await page.clock.pauseAt(new Date(NOW))
}

/** A moment for the window to read what came back: the clock does not move meanwhile. */
async function moment(page: Page): Promise<void> {
  await page.waitForTimeout(200)
}

// --- beside the boards

for (const variant of VARIANTS) {
  const words = WORDS[variant.lang]

  test(`Confirm answered with 503 busy is drawn as action-notsent-${variant.suffix}`, async ({ page, sites }) => {
    await page.setViewportSize(variant.viewport)
    const bot = cardSite(sites, variant.lang)
    bot.pressed = () => ({ status: 503, detail: 'busy' })
    await openBoard(page, sites, 'notsent', variant)
    const wanted = await look(page.locator('.act'))
    const under = await page.locator('.act + .trouble').evaluate((element) => element.outerHTML)
    const { frame, offer } = await openCards(page, bot, variant.lang)
    const card = await offer(bot.card({ summary: wanted.summary }))
    await button(card, words.confirm).click()
    await expect(frame.locator('.act + .trouble')).toHaveText(words.notsent)
    expect(await look(card)).toEqual(wanted)
    expect(await frame.locator('.act + .trouble').evaluate((element) => element.outerHTML)).toBe(under)
  })

  test(`Confirm with no connection and GET /actions not answered is drawn as action-offline-${variant.suffix}`, async ({ page, sites }) => {
    await page.setViewportSize(variant.viewport)
    const bot = cardSite(sites, variant.lang)
    bot.pressed = () => null
    bot.listing = () => null
    await openBoard(page, sites, 'offline', variant)
    const wanted = await look(page.locator('.act'))
    const { frame, offer } = await openCards(page, bot, variant.lang)
    const card = await offer(bot.card({ summary: wanted.summary }))
    await button(card, words.confirm).click()
    await expect(card.getByRole('status')).toHaveText(words.offline)
    expect(await look(card)).toEqual(wanted)
    await expect(card).toHaveAttribute('aria-label', words.offline)
    await expect(card.locator('.next')).toHaveText(words.offline2)
    await nothingSubmittedSaid(frame, words)
  })

  test(`Confirm with no connection and the card not in GET /actions is drawn as action-late-${variant.suffix}`, async ({ page, sites }) => {
    await page.setViewportSize(variant.viewport)
    const bot = cardSite(sites, variant.lang)
    bot.pressed = () => null
    bot.listing = () => []
    await openBoard(page, sites, 'late', variant)
    const wanted = await look(page.locator('.act'))
    const { frame, offer } = await openCards(page, bot, variant.lang)
    const card = await offer(bot.card({ summary: wanted.summary }))
    await button(card, words.confirm).click()
    await expect(card.locator('.next')).toHaveText(words.late)
    expect(await look(card)).toEqual(wanted)
    await nothingSubmittedSaid(frame, words)
  })

  test(`a reply held up by a card not sure moves it to the bottom, drawn as action-first-${variant.suffix}`, async ({ page, sites }) => {
    await page.setViewportSize(variant.viewport)
    const bot = cardSite(sites, variant.lang)
    await openBoard(page, sites, 'first', variant)
    const wanted = await look(page.locator('.act'))
    const { frame, offer, heldUp } = await openCards(page, bot, variant.lang)
    const card = await offer(bot.card({ status: 'unknown', can_recheck: true, expires_in: null, summary: wanted.summary }))
    await heldUp('first')
    await expect(frame.locator('.log > :last-child')).toHaveClass('act warn')
    await expect(frame.locator('.act')).toHaveCount(1)
    expect(await look(card)).toEqual(wanted)
    expect(bot.lists).toEqual(['credential-1'])
  })
}

// --- the README's table, a test for each cell; the languages in turn

const NETWORK: [string, Failure][] = [
  ['no network', null],
  ['a 502 with no code', { status: 502 }],
  ['a 504 with no code', { status: 504 }],
  ['503 unsure', { status: 503, detail: 'unsure' }],
]

const NOT_THROUGH: [string, Failure][] = [
  ['503 busy', { status: 503, detail: 'busy' }],
  ['503 unavailable', { status: 503, detail: 'unavailable' }],
  ['409 answering_another', { status: 409, detail: 'answering_another' }],
]

const GONE: Failure = { status: 404, detail: 'no_such_action' }

interface Drawn {
  /** The COPY keys of its top row, the words under it and its buttons. */
  top: string
  next: string | null
  buttons: string[]
  /** What is under the card: a line of red words, today's limit, or nothing. */
  under?: string
  limit?: boolean
  /** Taken away. */
  gone?: boolean
}

interface Cell {
  title: string
  what: Button
  failure: Failure
  /** What GET /actions answers, from the card; left out, it is never asked. */
  listing?: (card: Card) => Listing
  drawn: Drawn
  /** Not known what became of it: nothing on the page may say it was not submitted. */
  unknown?: boolean
}

const CHECK: Drawn = { top: 'check', next: 'valid', buttons: ['cancel', 'confirm'] }
const STILL: Drawn = { top: 'unsure', next: 'still', buttons: ['recheck'] }
const LATE: Drawn = { top: 'unsure', next: 'late', buttons: [] }
const NOT_CANCELLED: Drawn = { ...CHECK, under: 'notcancelled' }
const now = (status: string) => (card: Card): Listing => [{ ...card, status, expires_in: null }]

const CELLS: Cell[] = [
  ...NETWORK.flatMap(([title, failure]): Cell[] => [
    { title: `${title}, GET /actions not answered`, what: 'confirm', failure, listing: () => null, drawn: { top: 'offline', next: 'offline2', buttons: ['retry'] }, unknown: true },
    { title: `${title}, GET /actions says it waits`, what: 'confirm', failure, listing: (card) => [card], drawn: CHECK, unknown: true },
    { title, what: 'recheck', failure, drawn: STILL, unknown: true },
    { title: `${title}, GET /actions not answered`, what: 'cancel', failure, listing: () => null, drawn: NOT_CANCELLED, unknown: true },
    { title: `${title}, GET /actions says it waits`, what: 'cancel', failure, listing: (card) => [card], drawn: NOT_CANCELLED, unknown: true },
  ]),
  { title: 'no network, GET /actions says it was sent', what: 'confirm', failure: null, listing: now('pending'), drawn: { top: 'pending', next: 'pending3', buttons: [] } },
  { title: 'no network, the card not in GET /actions', what: 'confirm', failure: null, listing: () => [], drawn: LATE, unknown: true },
  { title: 'no network, GET /actions says it is cancelled', what: 'cancel', failure: null, listing: now('cancelled'), drawn: { top: 'cancelled', next: null, buttons: [] } },
  { title: 'no network, the card not in GET /actions', what: 'cancel', failure: null, listing: () => [], drawn: { ...CHECK, gone: true } },
  ...NOT_THROUGH.flatMap(([title, failure]): Cell[] => [
    { title, what: 'confirm', failure, drawn: { ...CHECK, under: 'notsent' } },
    { title, what: 'recheck', failure, drawn: STILL, unknown: true },
    { title, what: 'cancel', failure, drawn: NOT_CANCELLED },
  ]),
  { title: '429 for the minute', what: 'confirm', failure: { status: 429, detail: 'minute' }, drawn: { ...CHECK, under: 'slowcard' } },
  { title: '429 for the minute', what: 'recheck', failure: { status: 429, detail: 'minute' }, drawn: STILL, unknown: true },
  { title: '429 for the day', what: 'confirm', failure: { status: 429, detail: 'day' }, drawn: { ...CHECK, limit: true } },
  { title: '404 no_such_action, GET /actions has it done', what: 'confirm', failure: GONE, listing: now('done'), drawn: { top: 'done', next: null, buttons: [] } },
  { title: '404 no_such_action, the card not in GET /actions', what: 'confirm', failure: GONE, listing: () => [], drawn: LATE },
  { title: '404 no_such_action, GET /actions has it pending', what: 'recheck', failure: GONE, listing: now('pending'), drawn: { top: 'pending', next: 'pending3', buttons: [] } },
  { title: '404 no_such_action, the card not in GET /actions', what: 'recheck', failure: GONE, listing: () => [], drawn: LATE },
  { title: '404 no_such_action, GET /actions has it cancelled', what: 'cancel', failure: GONE, listing: now('cancelled'), drawn: { top: 'cancelled', next: null, buttons: [] } },
  { title: '404 no_such_action, the card not in GET /actions', what: 'cancel', failure: GONE, listing: () => [], drawn: { ...CHECK, gone: true } },
]

const NAMES: Record<Button, string> = { confirm: 'Confirm', recheck: 'Check again', cancel: 'Cancel' }

for (const [at, cell] of CELLS.entries()) {
  const lang = LANGS[at % LANGS.length]
  test(`${NAMES[cell.what]} answered with ${cell.title} (${lang})`, async ({ page, sites }) => {
    const bot = cardSite(sites, lang)
    bot.pressed = () => cell.failure
    const made = cardFor(bot, cell.what)
    if (cell.listing) bot.listing = () => cell.listing!(made)
    const { frame, chat, words, offer } = await openCards(page, bot, lang)
    const card = await offer(made)
    await button(card, words[cell.what]).click()

    const { drawn } = cell
    if (drawn.gone) {
      await expect(frame.locator('.act')).toHaveCount(0)
      await expect(frame.getByRole('alert')).toHaveCount(0)
    } else {
      await expect(card.getByRole('status')).toHaveText(words[drawn.top])
      if (drawn.next) await expect(card.locator('.next')).toHaveText(words[drawn.next])
      else await expect(card.locator('.next')).toHaveCount(0)
      if (drawn.buttons.length > 0) await expect(card.getByRole('button')).toHaveText(drawn.buttons.map((key) => words[key]))
      else await expect(card.getByRole('button')).toHaveCount(0)
      for (const each of await card.getByRole('button').all()) await expect(each).toBeEnabled()
      if (drawn.top === 'unsure' && drawn.next === 'late') await expect(card.getByRole('link', { name: words.go })).toBeVisible()
    }
    if (drawn.under) {
      await expect(frame.locator('.act + .trouble')).toHaveText(words[drawn.under])
      await expect(frame.getByRole('alert')).toHaveText(words[drawn.under])
    } else if (drawn.limit) {
      const limit = frame.locator('.act + .full')
      await expect(limit.locator('p')).toHaveText(words.limit)
      await expect(limit.getByRole('link', { name: words.go })).toHaveAttribute('href', CONFIG.whatsapp_url)
    } else {
      await expect(frame.locator('.trouble, .full')).toHaveCount(0)
    }
    if (cell.unknown) await nothingSubmittedSaid(frame, words)
    await chat.input.fill('Meanwhile')
    await expect(chat.send).toBeEnabled()
    expect(bot.presses).toHaveLength(1)
    expect(bot.lists).toEqual(cell.listing ? ['credential-1'] : [])
  })
}

for (const lang of LANGS) {
  test(`the words under a card are COPY.md’s in ${lang}, and go at the next press`, async ({ page, sites }) => {
    const bot = cardSite(sites, lang)
    const answers: Failure[] = [{ status: 429, detail: 'minute' }, { status: 429, detail: 'day' }, { status: 503, detail: 'busy' }, { status: 503, detail: 'busy' }]
    bot.pressed = (press, card) => answers.shift() ?? { action: { ...card, status: press === 'cancel' ? 'cancelled' : 'pending', expires_in: null } }
    const { frame, words, offer } = await openCards(page, bot, lang)
    const card = await offer(bot.card())
    const under = frame.locator('.act + .trouble, .act + .full')
    await button(card, words.confirm).click()
    await expect(under).toHaveText(words.slowcard)
    await button(card, words.confirm).click()
    await expect(under.locator('p')).toHaveText(words.limit)
    await button(card, words.confirm).click()
    await expect(under).toHaveText(words.notsent)
    await button(card, words.cancel).click()
    await expect(under).toHaveText(words.notcancelled)
    await button(card, words.confirm).click()
    await expect(card.getByRole('status')).toHaveText(words.pending)
    await expect(under).toHaveCount(0)
    const unsure = await offer(bot.card({ status: 'unknown', can_recheck: true, expires_in: null }))
    bot.pressed = () => null
    await button(unsure, words.recheck).click()
    await expect(unsure.locator('.next')).toHaveText(words.still)
  })
}

for (const what of ['confirm', 'recheck', 'cancel'] as const) {
  test(`${NAMES[what]} answered with 404 and another code: the channel is stopped`, async ({ page, sites }) => {
    const bot = cardSite(sites)
    bot.pressed = () => ({ status: 404, detail: 'not_available' })
    const { frame, offer } = await openCards(page, bot)
    const card = await offer(cardFor(bot, what))
    await button(card, WORDS.en[what]).click()
    await expect(frame.getByRole('alert').getByRole('heading')).toHaveText(WORDS.en.off)
    await expect(frame.getByRole('textbox')).toHaveCount(0)
    expect(bot.lists).toEqual([])
  })

  test(`${NAMES[what]} answered with 401: a new conversation, said so; anonymous, nothing asked for`, async ({ page, sites }) => {
    const bot = cardSite(sites)
    bot.pressed = () => 401
    const { frame, chat, offer } = await openCards(page, bot)
    const card = await offer(cardFor(bot, what))
    await button(card, WORDS.en[what]).click()
    await expect(frame.locator('.note')).toHaveText(WORDS.en.fresh)
    await expect(frame.locator('.act')).toHaveCount(0)
    await ask(chat, 'Hello again')
    await expect(chat.bubbles.last()).toHaveText(echo('Hello again'))
    expect(bot.said.at(-1)?.credential).toBe('credential-2')
    expect(bot.lists).toEqual([])
  })
}

// --- who is here (15.20): the press renewed and sent again with 219's functions

// The website's function: `who` signed in with a new token each time; null no
// one; "throw" failing. It counts the window's requests for a token.
const PROVIDER = `<script>
window.AcuvenChat = window.AcuvenChat || { q: [] };
window.who = null; window.made = 0; window.requests = 0;
addEventListener("message", function (event) {
  if (event.data && event.data.type === "acuven-chat:token-request") window.requests++;
});
AcuvenChat.q.push(["identityProvider", function () {
  if (window.who === "throw") throw new Error("token unavailable");
  return window.who === null ? null : "pass-" + window.who + "-" + (++window.made);
}]);
</script>`

function memberSite(sites: Sites): Chatbot {
  sites.host(`${PROVIDER}${OUTSIDE}${embed()}`)
  const bot = new Chatbot(sites)
  bot.config = { ...ACTIONS, identity: true }
  return bot
}

async function signedIn(page: Page, who: string | null): Promise<void> {
  await page.evaluate((value) => {
    ;(window as unknown as { who: string | null }).who = value
  }, who)
}

async function openAs(page: Page, bot: Chatbot, who: string | null) {
  await visit(page)
  await signedIn(page, who)
  await page.getByRole('button', { name: WORDS.en.launch }).click()
  const frame = await chatFrame(page)
  await expect(iframe(page)).toBeVisible()
  await expect(parts(frame).input).toBeVisible()
  return cardsIn(frame, bot)
}

async function requestsForToken(page: Page): Promise<number> {
  return page.evaluate(() => (window as unknown as { requests: number }).requests)
}

async function noid(frame: Frame): Promise<void> {
  await expect(frame.getByRole('alert').getByRole('heading')).toHaveText(WORDS.en.noid)
  await expect(frame.locator('.log')).toBeHidden()
}

for (const what of ['confirm', 'recheck', 'cancel'] as const) {
  test(`${NAMES[what]} answered with 403 identity_expired: the card as it was, grey, and the same press sent again once a token comes`, async ({ page, sites }) => {
    const bot = memberSite(sites)
    const { frame, offer } = await openAs(page, bot, 'ann')
    const made = cardFor(bot, what, { member: true })
    const card = await offer(made)
    const drawnBefore = await card.getByRole('button').allTextContents()
    bot.lapsed.add('credential-1')
    const renewing = bot.hold('identity')
    await button(card, WORDS.en[what]).click()
    await expect.poll(() => bot.identities.length).toBe(1)
    await expect(card.getByRole('button')).toHaveText(drawnBefore)
    for (const each of await card.getByRole('button').all()) await expect(each).toBeDisabled()
    await expect(frame.locator('.trouble')).toHaveCount(0)
    renewing()
    await expect(card.getByRole('status')).toHaveText(what === 'cancel' ? WORDS.en.cancelled : WORDS.en.pending)
    const sent = { id: made.id, press: what === 'cancel' ? 'cancel' : 'confirm', credential: 'credential-1', body: {} }
    expect(bot.presses).toEqual([sent, sent])
    expect(bot.identities).toEqual([{ token: 'pass-ann-2', credential: 'credential-1' }])
  })
}

test('403 identity_expired once more after the token: member-noid, and the press is not sent a third time', async ({ page, sites }) => {
  const bot = memberSite(sites)
  const { frame, offer } = await openAs(page, bot, 'ann')
  const card = await offer(bot.card({ member: true }))
  bot.lapsed.add('credential-1')
  bot.stayLapsed = true
  await button(card, WORDS.en.confirm).click()
  await noid(frame)
  expect(bot.presses).toHaveLength(2)
  expect(bot.identities).toHaveLength(1)
})

test('403 identity_expired and no token to be had: member-noid, the press not sent again', async ({ page, sites }) => {
  const bot = memberSite(sites)
  const { frame, offer } = await openAs(page, bot, 'ann')
  const card = await offer(bot.card({ member: true }))
  bot.lapsed.add('credential-1')
  await signedIn(page, 'throw')
  await button(card, WORDS.en.confirm).click()
  await noid(frame)
  expect(bot.presses).toHaveLength(1)
  expect(bot.identities).toEqual([])
})

test('a member’s identity ending within a minute is renewed before Confirm and Check again, not before Cancel', async ({ page, sites }) => {
  const bot = memberSite(sites)
  bot.expiresIn = 30
  const { offer } = await openAs(page, bot, 'ann')
  const identity = `${API}/identity`
  const renewals = () => sites.requests.filter((address) => address.startsWith(identity)).length
  const draft = await offer(bot.card({ member: true }))
  const before = renewals()
  await button(draft, WORDS.en.cancel).click()
  await expect(draft.getByRole('status')).toHaveText(WORDS.en.cancelled)
  expect(renewals()).toBe(before)

  const card = await offer(bot.card({ member: true }))
  const renewed = renewals()
  await button(card, WORDS.en.confirm).click()
  await expect(card.getByRole('status')).toHaveText(WORDS.en.pending)
  expect(renewals()).toBe(renewed + 1)
  const last = sites.requests.filter((address) => address.startsWith(identity) || address.includes('/confirm'))
  expect(last.at(-1)).toContain(`/actions/${bot.presses.at(-1)!.id}/confirm`)
  expect(last.at(-2)).toContain('/identity')
})

test('an anonymous conversation’s card asks for no token before its press', async ({ page, sites }) => {
  const bot = memberSite(sites)
  const { offer } = await openAs(page, bot, null)
  const card = await offer(bot.card())
  const asked = await requestsForToken(page)
  await button(card, WORDS.en.confirm).click()
  await expect(card.getByRole('status')).toHaveText(WORDS.en.pending)
  expect(await requestsForToken(page)).toBe(asked)
  expect(bot.identities).toEqual([])
})

test('401 for a member: a new conversation of theirs, and their cards with no result yet drawn again', async ({ page, sites }) => {
  const bot = memberSite(sites)
  const { frame, words, offer } = await openAs(page, bot, 'ann')
  // The member's conversation opened with the window is asked once at the
  // opening (15.21, CHAT-TASK-222); after the 401 nothing more goes with it.
  await expect.poll(() => bot.lists).toEqual(['credential-1'])
  const made = bot.card({ member: true })
  const card = await offer(made)
  const waiting = bot.card({ status: 'pending', member: true, expires_in: null })
  const done = bot.card({ status: 'done', member: true, expires_in: null })
  bot.listing = () => [{ ...made, status: 'unknown', can_recheck: true, expires_in: null }, waiting, done]
  bot.pressed = () => 401
  await button(card, words.confirm).click()
  await expect(frame.locator('.note')).toHaveText(words.fresh)
  await expect(frame.locator('.act')).toHaveCount(2)
  await expect(frame.locator('.act').getByRole('status')).toHaveText([words.unsure, words.pending])
  expect(bot.opened.at(-1)).toEqual({ language: 'en', token: 'pass-ann-2' })
  expect(bot.lists).toEqual(['credential-1', 'credential-2'])
})

// --- a reply held up (C-3)

test('held up: the card not sure moves to the bottom, grey till GET /actions answers; Check again not answered is still not sure', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { frame, words, offer, heldUp } = await openCards(page, bot)
  const card = await offer(bot.card({ status: 'unknown', can_recheck: true, expires_in: null }))
  const listing = bot.hold('list')
  await heldUp('first')
  await expect(button(card, words.recheck)).toBeDisabled()
  listing()
  await expect(frame.locator('.log > :last-child')).toHaveClass('act warn')
  await expect(frame.locator('.act')).toHaveCount(1)
  await expect(button(card, words.recheck)).toBeEnabled()
  bot.pressed = () => null
  await button(card, words.recheck).click()
  await expect(card.locator('.next')).toHaveText(words.still)
  await nothingSubmittedSaid(frame, words)
  expect(bot.lists).toHaveLength(1)
})

test('held up by a card sent in another tab: it is drawn at the bottom, once', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { frame, words, heldUp } = await openCards(page, bot)
  // GET /actions has both; only the one with no result yet holds anything up.
  // The other was seen already, so it is not drawn as news from another tab (CHAT-TASK-222).
  bot.card({ status: 'sending', expires_in: null })
  bot.card({ status: 'done', expires_in: null, seen: true })
  await heldUp('wait')
  await expect(frame.locator('.act')).toHaveCount(1)
  await expect(frame.locator('.log > :last-child').getByRole('status')).toHaveText(words.sending)
  await heldUp('wait')
  await expect.poll(() => bot.lists.length).toBe(2)
  await expect(frame.locator('.act')).toHaveCount(1)
  await expect(frame.locator('.log > :last-child').getByRole('status')).toHaveText(words.sending)
})

test('held up and GET /actions not answered: the card stays grey and is asked about again 15 seconds on', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  const { frame, words, offer, heldUp } = await openCards(page, bot)
  const card = await offer(bot.card({ status: 'unknown', can_recheck: true, expires_in: null }))
  bot.listing = () => null
  await heldUp('first')
  await expect.poll(() => bot.lists.length).toBe(1)
  await moment(page)
  await expect(button(card, words.recheck)).toBeDisabled()
  bot.listing = () => [bot.now.get('act_1')!]
  await page.clock.runFor(AGAIN)
  await expect(button(card, words.recheck)).toBeEnabled()
  await expect(frame.locator('.log > :last-child')).toHaveClass('act warn')
  expect(bot.lists).toHaveLength(2)
})

// --- asking GET /actions again (15.21): CHAT-TASK-222's timer, in place of 221's four times

test('“no connection” asks GET /actions again every 15 seconds, past four times, while the window is kept up to date; Try again asks at once', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  bot.pressed = () => null
  bot.listing = () => null
  const { words, offer } = await openCards(page, bot)
  const made = bot.card()
  const card = await offer(made)
  await button(card, words.confirm).click()
  await expect(card.getByRole('status')).toHaveText(words.offline)
  expect(bot.lists).toHaveLength(1)
  for (let asked = 2; asked <= 7; asked++) {
    await page.clock.runFor(AGAIN - 1)
    await moment(page)
    expect(bot.lists).toHaveLength(asked - 1)
    await page.clock.runFor(1)
    await expect.poll(() => bot.lists.length).toBe(asked)
    await moment(page)
    await expect(card.getByRole('status')).toHaveText(words.offline)
  }
  expect(bot.presses).toHaveLength(1)

  // Still there, and only asks: it sends nothing again.
  await button(card, words.retry).click()
  await expect.poll(() => bot.lists.length).toBe(8)
  await moment(page)
  await page.clock.runFor(AGAIN)
  await expect.poll(() => bot.lists.length).toBe(9)
  await moment(page)
  bot.listing = () => [{ ...made, status: 'pending', expires_in: null }]
  await button(card, words.retry).click()
  await expect(card.getByRole('status')).toHaveText(words.pending)
  expect(bot.lists).toHaveLength(10)
  // Waiting for a result now: nothing more till its 15 seconds are up, and still nothing sent.
  await moment(page)
  await page.clock.runFor(AGAIN - 1)
  await moment(page)
  expect(bot.lists).toHaveLength(10)
  await page.clock.runFor(1)
  await expect.poll(() => bot.lists.length).toBe(11)
  expect(bot.presses).toHaveLength(1)
})

test('“no connection” is not asked about while the window is closed; opened and said something, it is again', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  bot.pressed = () => null
  bot.listing = () => null
  const { frame, chat, words, offer } = await openCards(page, bot)
  const card = await offer(bot.card())
  await button(card, words.confirm).click()
  await expect(card.getByRole('status')).toHaveText(words.offline)
  await chat.close.click()
  await expect(iframe(page)).toBeHidden()
  await page.clock.runFor(4 * AGAIN)
  await moment(page)
  expect(bot.lists).toHaveLength(1)

  await page.getByRole('button', { name: words.launch }).click()
  await expect(iframe(page)).toBeVisible()
  await ask(parts(frame), 'Is it through?')
  await expect.poll(() => bot.lists.length).toBeGreaterThanOrEqual(2)
})
