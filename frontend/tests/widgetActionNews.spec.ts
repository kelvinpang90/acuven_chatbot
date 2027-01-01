import type { Frame, Locator, Page } from '@playwright/test'
import {
  CONFIG,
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
  reopened,
  setUp,
  test,
  visit,
  type Card,
  type Failure,
  type Lang,
  type Sites,
} from './widget'

// The window keeping its cards up to date by itself (CHAT-TASK-222):
// DESIGN_INTEGRATION.md section 8 and 15.21, the README's "确认卡与会员身份" of
// docs/design/web-chat/ ("10 分钟", "刷新或再打开", "news"); the boards
// action-news and action-expired; the words COPY.md's. Time is the page's
// made-up clock. Tokens are plain words, `pass-<who>-<n>`: the secret scan
// before a push knows only their shape.

const ACTIONS = { ...CONFIG, actions: true }
const NOW = '2027-01-01T09:00:00.000Z'
const SENDING = 3_000
const AGAIN = 15_000
const SEEN_AGAIN = 3_000
const TEN_MINUTES = 600_000
const HALF_HOUR = 30 * 60_000

function cardSite(sites: Sites, lang: Lang = 'en'): Chatbot {
  const bot = setUp(sites, lang === 'en' ? {} : { 'data-lang': lang })
  bot.config = ACTIONS
  return bot
}

/** In an open window, a way to have the next sentence's reply bring a card. */
function cardsIn(frame: Frame, bot: Chatbot, lang: Lang = 'en') {
  const words = WORDS[lang]
  const chat = parts(frame, words)
  const next: Card[] = []
  bot.reply = (text) => {
    const card = next.shift()
    return card ? { reply: words.ask, action: card } : { reply: echo(text) }
  }
  const offer = async (card: Card): Promise<Locator> => {
    next.push(card)
    const before = await frame.locator('.act').count()
    await ask(chat, `About ${card.id}`)
    await expect(frame.locator('.act')).toHaveCount(before + 1)
    return frame.locator('.act').nth(before)
  }
  return { frame, chat, words, offer }
}

async function openCards(page: Page, bot: Chatbot, lang: Lang = 'en') {
  return cardsIn(await opened(page, WORDS[lang].launch), bot, lang)
}

function button(card: Locator, name: string): Locator {
  return card.getByRole('button', { name, exact: true })
}

async function pausedClock(page: Page): Promise<void> {
  await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
  await page.clock.pauseAt(new Date(NOW))
}

/** A moment for the window to read what came back: the clock does not move meanwhile. */
async function moment(page: Page): Promise<void> {
  await page.waitForTimeout(200)
}

/** The made-up clock moved on, then a moment. */
async function after(page: Page, milliseconds: number): Promise<void> {
  await page.clock.runFor(milliseconds)
  await moment(page)
}

async function close(page: Page, frame: Frame): Promise<void> {
  await parts(frame).close.click()
  await expect(iframe(page)).toBeHidden()
}

async function open(page: Page): Promise<void> {
  await page.getByRole('button', { name: WORDS.en.launch }).click()
  await expect(iframe(page)).toBeVisible()
}

/** The window's tab hidden or shown, as the browser tells it. */
async function tab(frame: Frame, state: 'hidden' | 'visible'): Promise<void> {
  await frame.evaluate((value) => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => value })
    document.dispatchEvent(new Event('visibilitychange'))
  }, state)
}

async function classes(frame: Frame): Promise<string[]> {
  return frame.locator('.log > *').evaluateAll((all) => all.map((element) => element.className))
}

// --- members (15.20): the website's function signs `who` in with a new token each time; null no one; "throw" failing

const PROVIDER = `<script>
window.AcuvenChat = window.AcuvenChat || { q: [] };
window.who = null; window.made = 0;
AcuvenChat.q.push(["identityProvider", function () {
  if (window.who === "throw") throw new Error("token unavailable");
  return window.who === null ? null : "pass-" + window.who + "-" + (++window.made);
}]);
</script>`

function memberSite(sites: Sites, lang: Lang = 'en'): Chatbot {
  sites.host(`${PROVIDER}${OUTSIDE}${embed(lang === 'en' ? {} : { 'data-lang': lang })}`)
  const bot = new Chatbot(sites)
  bot.config = { ...ACTIONS, identity: true }
  return bot
}

async function signedIn(page: Page, who: string | null): Promise<void> {
  await page.evaluate((value) => {
    ;(window as unknown as { who: string | null }).who = value
  }, who)
}

/** The website opened, or loaded again if `again`, `who` signed in, and the window opened and shown. */
async function openAs(page: Page, bot: Chatbot, who: string | null, lang: Lang = 'en', again = false) {
  const launch = page.getByRole('button', { name: WORDS[lang].launch })
  if (again) {
    await page.reload()
    await expect(launch).toBeVisible()
  } else {
    await visit(page, WORDS[lang].launch)
  }
  await signedIn(page, who)
  await launch.click()
  const frame = await chatFrame(page)
  await expect(iframe(page)).toBeVisible()
  await expect(parts(frame, WORDS[lang]).input).toBeVisible()
  return cardsIn(frame, bot, lang)
}

// --- beside the boards

for (const variant of VARIANTS) {
  const words = WORDS[variant.lang]

  test(`a member opening the window is told of a result from before, drawn as action-news-${variant.suffix}`, async ({ page, sites }) => {
    await page.setViewportSize(variant.viewport)
    const bot = memberSite(sites, variant.lang)
    await openBoard(page, sites, 'news', variant)
    const wanted = await look(page.locator('.act'))
    const news = await page.locator('.note').evaluate((element) => element.outerHTML)
    const made = bot.card({ status: 'approved', member: true, expires_in: null, summary: wanted.summary, result: wanted.result })
    const { frame } = await openAs(page, bot, 'ann', variant.lang)
    const card = frame.locator('.act')
    await expect(card).toHaveCount(1)
    expect(await look(card)).toEqual(wanted)
    await expect(frame.locator('.note')).toHaveText(words.news)
    expect(await frame.locator('.note').evaluate((element) => element.outerHTML)).toBe(news)
    // As on the board: the greeting, the news and the card, and no quick questions.
    expect(await classes(frame)).toEqual(['msg ai', 'note', 'act ok'])
    await expect.poll(() => bot.seens).toEqual([{ id: made.id, credential: 'credential-1', body: {} }])
  })

  test(`a card’s ten minutes up and the server saying it expired is drawn as action-expired-${variant.suffix}`, async ({ page, sites }) => {
    await page.setViewportSize(variant.viewport)
    await pausedClock(page)
    const bot = cardSite(sites, variant.lang)
    await openBoard(page, sites, 'expired', variant)
    const wanted = await look(page.locator('.act'))
    const { offer } = await openCards(page, bot, variant.lang)
    const made = bot.card({ summary: wanted.summary })
    bot.listing = () => [{ ...made, status: 'expired', expires_in: null }]
    const card = await offer(made)
    await after(page, TEN_MINUTES)
    await expect(card.getByRole('status')).toHaveText(words.expired)
    expect(await look(card)).toEqual(wanted)
    expect(bot.lists).toHaveLength(1)
  })
}

// --- keeping up to date in an open window

test('approved in the back office: the open window’s card turns approved at the next ask, with no news, and is told seen', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  const { frame, words, offer } = await openCards(page, bot)
  const made = bot.card({ status: 'pending', expires_in: null })
  const card = await offer(made)
  const result = 'RM 59.00 will be back on your card within 7 working days.'
  bot.now.set(made.id, { ...made, status: 'approved', result })
  await after(page, AGAIN - 1)
  expect(bot.lists).toHaveLength(0)
  await expect(card.getByRole('status')).toHaveText(words.pending)
  await after(page, 1)
  await expect(card.getByRole('status')).toHaveText(words.approved)
  await expect(card.locator('.reply')).toHaveText(result)
  await expect(frame.locator('.act')).toHaveCount(1)
  await expect(frame.locator('.note')).toHaveCount(0)
  expect(bot.lists).toEqual(['credential-1'])
  await expect.poll(() => bot.seens.map((seen) => seen.id)).toEqual([made.id])
  // A result waits for nothing: nothing more is asked or told.
  await after(page, 4 * AGAIN)
  expect(bot.lists).toHaveLength(1)
  expect(bot.seens).toHaveLength(1)
})

test('a card being sent is asked about every 3 seconds; waiting for the team, every 15', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  const { words, offer } = await openCards(page, bot)
  const made = bot.card({ status: 'sending', expires_in: null })
  const card = await offer(made)
  for (let asked = 1; asked <= 3; asked++) {
    await after(page, SENDING - 1)
    expect(bot.lists).toHaveLength(asked - 1)
    await after(page, 1)
    expect(bot.lists).toHaveLength(asked)
  }
  bot.now.set(made.id, { ...made, status: 'pending' })
  await after(page, SENDING)
  expect(bot.lists).toHaveLength(4)
  await expect(card.getByRole('status')).toHaveText(words.pending)
  await after(page, AGAIN - 1)
  expect(bot.lists).toHaveLength(4)
  await after(page, 1)
  expect(bot.lists).toHaveLength(5)
})

test('asked for half an hour from the last sentence, not once it is full; the next sentence starts it again', async ({ page, sites }) => {
  test.setTimeout(180_000)
  await pausedClock(page)
  const bot = cardSite(sites)
  const { chat, offer } = await openCards(page, bot)
  await offer(bot.card({ status: 'pending', expires_in: null }))
  const times = HALF_HOUR / AGAIN - 1
  for (let asked = 1; asked <= times; asked++) {
    await page.clock.runFor(AGAIN)
    await expect.poll(() => bot.lists.length, { intervals: [25] }).toBe(asked)
    await page.waitForTimeout(100)
  }
  // Half an hour on to the millisecond: not asked.
  await after(page, AGAIN)
  expect(bot.lists).toHaveLength(times)
  await after(page, 4 * AGAIN)
  expect(bot.lists).toHaveLength(times)
  await ask(chat, 'Any news?')
  await expect(chat.bubbles.last()).toHaveText(echo('Any news?'))
  await after(page, AGAIN)
  expect(bot.lists).toHaveLength(times + 1)
})

test('with no card waiting for a result nothing is asked', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  const { offer } = await openCards(page, bot)
  await offer(bot.card())
  await offer(bot.card({ status: 'done', expires_in: null }))
  await offer(bot.card({ status: 'cancelled', expires_in: null }))
  await after(page, 5 * 60_000)
  expect(bot.lists).toEqual([])
})

test('closed, or its tab hidden, nothing is asked; back, it is asked at once', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  const { frame, offer } = await openCards(page, bot)
  await offer(bot.card({ status: 'pending', expires_in: null }))
  await close(page, frame)
  await after(page, 4 * AGAIN)
  expect(bot.lists).toHaveLength(0)
  await open(page)
  await expect.poll(() => bot.lists.length).toBe(1)
  await moment(page)
  expect(bot.lists).toHaveLength(1)

  await tab(frame, 'hidden')
  await after(page, 4 * AGAIN)
  expect(bot.lists).toHaveLength(1)
  await tab(frame, 'visible')
  await expect.poll(() => bot.lists.length).toBe(2)
  await after(page, AGAIN)
  expect(bot.lists).toHaveLength(3)
})

test('while one GET /actions is on its way no other is asked', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  const { offer } = await openCards(page, bot)
  await offer(bot.card({ status: 'sending', expires_in: null }))
  const answering = bot.hold('list')
  await after(page, SENDING)
  expect(bot.lists).toHaveLength(1)
  await after(page, 4 * SENDING)
  expect(bot.lists).toHaveLength(1)
  answering()
  await moment(page)
  await after(page, SENDING - 1)
  expect(bot.lists).toHaveLength(1)
  await after(page, 1)
  expect(bot.lists).toHaveLength(2)
})

// --- GET /actions not answered: never a word of it

for (const [title, failure] of [
  ['401', 401],
  ['404 not_available', { status: 404, detail: 'not_available' }],
  ['404 with no code', { status: 404 }],
] as [string, Failure][]) {
  test(`GET /actions answered with ${title}: nothing more asked, the page as it was; the next sentence asks again`, async ({ page, sites }) => {
    await pausedClock(page)
    const bot = cardSite(sites)
    bot.listing = () => failure
    const { frame, chat, words, offer } = await openCards(page, bot)
    const card = await offer(bot.card({ status: 'pending', expires_in: null }))
    await after(page, AGAIN)
    expect(bot.lists).toHaveLength(1)
    await after(page, 4 * AGAIN)
    expect(bot.lists).toHaveLength(1)
    await expect(card.getByRole('status')).toHaveText(words.pending)
    await expect(frame.getByRole('alert')).toHaveCount(0)
    await expect(frame.locator('.note, .trouble')).toHaveCount(0)
    await expect(chat.input).toBeVisible()
    await ask(chat, 'Any news?')
    await expect(chat.bubbles.last()).toHaveText(echo('Any news?'))
    await after(page, AGAIN)
    expect(bot.lists).toHaveLength(2)
  })
}

for (const [title, failure] of [
  ['503', 503],
  ['no network', null],
] as [string, Failure][]) {
  test(`GET /actions answered with ${title}: asked again the next time, with no word`, async ({ page, sites }) => {
    await pausedClock(page)
    const bot = cardSite(sites)
    bot.listing = () => failure
    const { frame, words, offer } = await openCards(page, bot)
    const card = await offer(bot.card({ status: 'pending', expires_in: null }))
    for (let asked = 1; asked <= 3; asked++) {
      await after(page, AGAIN)
      expect(bot.lists).toHaveLength(asked)
    }
    await expect(card.getByRole('status')).toHaveText(words.pending)
    await expect(frame.getByRole('alert')).toHaveCount(0)
    await expect(frame.locator('.note, .trouble')).toHaveCount(0)
  })
}

test('GET /actions answered with 403 identity_expired: the identity renewed and asked again; no token, covered', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = memberSite(sites)
  const { frame, offer } = await openAs(page, bot, 'ann')
  const card = await offer(bot.card({ status: 'pending', member: true, expires_in: null }))
  const before = bot.lists.length
  bot.lapsed.add('credential-1')
  await page.clock.runFor(AGAIN)
  await expect.poll(() => bot.lists.length).toBe(before + 2)
  expect(bot.identities).toEqual([{ token: 'pass-ann-2', credential: 'credential-1' }])
  await expect(card.getByRole('status')).toHaveText(WORDS.en.pending)
  await expect(frame.getByRole('alert')).toHaveCount(0)

  bot.lapsed.add('credential-1')
  await signedIn(page, 'throw')
  await page.clock.runFor(AGAIN)
  await expect(frame.getByRole('alert').getByRole('heading')).toHaveText(WORDS.en.noid)
  await expect(frame.locator('.log')).toBeHidden()
  expect(bot.lists).toHaveLength(before + 3)
})

// --- ten minutes (README "10 分钟")

test('ten minutes up: the buttons go grey, then GET /actions; not answered they stay grey and it is asked every 15 seconds; only the server says it expired', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  bot.listing = () => null
  const { frame, chat, words, offer } = await openCards(page, bot)
  const made = bot.card()
  const card = await offer(made)
  await after(page, TEN_MINUTES - 1)
  await expect(button(card, words.confirm)).toBeEnabled()
  expect(bot.lists).toHaveLength(0)
  await after(page, 1)
  await expect(button(card, words.confirm)).toBeDisabled()
  await expect(button(card, words.cancel)).toBeDisabled()
  expect(bot.lists).toHaveLength(1)
  await after(page, AGAIN)
  expect(bot.lists).toHaveLength(2)
  await expect(card.getByRole('status')).toHaveText(words.check)
  await expect(button(card, words.confirm)).toBeDisabled()

  // Still waiting to be pressed with no time left: grey, and asked again.
  bot.listing = () => [{ ...made, expires_in: 0 }]
  await after(page, AGAIN)
  expect(bot.lists).toHaveLength(3)
  await expect(button(card, words.confirm)).toBeDisabled()
  await expect(frame.locator('body')).not.toContainText(words.expired)

  bot.listing = () => [{ ...made, status: 'expired', expires_in: null }]
  await after(page, AGAIN)
  await expect(card.getByRole('status')).toHaveText(words.expired)
  await chat.input.fill('Something else')
  await expect(chat.send).toBeEnabled()
  expect(bot.presses).toEqual([])
})

test('the ten minutes are the seconds the server gave, not the computer’s clock', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  bot.listing = () => null
  const { words, offer } = await openCards(page, bot)
  const card = await offer(bot.card({ expires_in: 30 }))
  await page.clock.setSystemTime(new Date(Date.parse(NOW) + 20 * 60_000))
  await after(page, 1_000)
  await expect(button(card, words.confirm)).toBeEnabled()
  expect(bot.lists).toHaveLength(0)
  await after(page, 28_999)
  await expect(button(card, words.confirm)).toBeEnabled()
  expect(bot.lists).toHaveLength(0)
  await after(page, 1)
  await expect(button(card, words.confirm)).toBeDisabled()
  expect(bot.lists).toHaveLength(1)
})

for (const [title, press] of [
  ['never pressed: the card goes, with no word', null],
  ['only Cancel pressed here: the card goes, with no word', 'cancel'],
  ['Confirm pressed here: it is past telling, as action-late', 'confirm'],
] as const) {
  test(`ten minutes up and not in GET /actions, ${title}`, async ({ page, sites }) => {
    await pausedClock(page)
    const bot = cardSite(sites)
    bot.listing = () => []
    bot.pressed = () => ({ status: 503, detail: 'busy' })
    const { frame, chat, words, offer } = await openCards(page, bot)
    const card = await offer(bot.card())
    if (press) {
      await button(card, words[press]).click()
      await expect(frame.locator('.act + .trouble')).toHaveCount(1)
    }
    await after(page, TEN_MINUTES)
    expect(bot.lists).toHaveLength(1)
    if (press === 'confirm') {
      await expect(card.getByRole('status')).toHaveText(words.unsure)
      await expect(card.locator('.next')).toHaveText(words.late)
    } else {
      await expect(frame.locator('.act')).toHaveCount(0)
      await expect(frame.locator('.trouble')).toHaveCount(0)
    }
    // The words in the conversation stay.
    await expect(chat.bubbles.last()).toHaveText(words.ask)
    await expect(frame.locator('body')).not.toContainText(words.expired)
    await after(page, 4 * AGAIN)
    expect(bot.lists).toHaveLength(1)
  })
}

// --- /seen

test('cards with a result are told seen once each, one after the other; seen, they are not drawn again', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { chat } = await openCards(page, bot)
  await ask(chat, 'Hello')
  await expect(chat.bubbles.last()).toHaveText(echo('Hello'))
  const first = bot.card({ status: 'done', expires_in: null })
  const second = bot.card({ status: 'failed', code: 'NOT_ALLOWED', expires_in: null })
  const telling = bot.hold('seen')
  let frame = await reopened(page)
  await expect(frame.locator('.act')).toHaveCount(2)
  await expect(frame.locator('.note')).toHaveCount(0)
  await expect.poll(() => bot.seens.length).toBe(1)
  await moment(page)
  expect(bot.seens).toHaveLength(1)
  telling()
  await expect.poll(() => bot.seens.map((seen) => seen.id)).toEqual([first.id, second.id])
  await moment(page)
  expect(bot.seens).toHaveLength(2)
  expect(bot.seens.every((seen) => seen.credential === 'credential-1')).toBe(true)

  frame = await reopened(page)
  await expect.poll(() => bot.lists.length).toBe(2)
  await moment(page)
  await expect(frame.locator('.act')).toHaveCount(0)
  expect(bot.seens).toHaveLength(2)
})

test('/seen answered with 409, no network, 503 or 429 is told again 3 seconds on, five times in all; opened again, once more', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  bot.seenFails.push({ status: 409, detail: 'answering_another' }, null, 503, { status: 429, detail: 'minute' }, { status: 409, detail: 'answering_another' }, { status: 409, detail: 'answering_another' })
  const { frame, offer } = await openCards(page, bot)
  await offer(bot.card({ status: 'done', expires_in: null }))
  await expect.poll(() => bot.seens.length).toBe(1)
  for (let told = 2; told <= 5; told++) {
    await after(page, SEEN_AGAIN - 1)
    expect(bot.seens).toHaveLength(told - 1)
    await after(page, 1)
    expect(bot.seens).toHaveLength(told)
  }
  await after(page, 20 * SEEN_AGAIN)
  expect(bot.seens).toHaveLength(5)

  await close(page, frame)
  await open(page)
  await expect.poll(() => bot.seens.length).toBe(6)
  await after(page, SEEN_AGAIN)
  expect(bot.seens).toHaveLength(7)
  await after(page, 20 * SEEN_AGAIN)
  expect(bot.seens).toHaveLength(7)
})

test('a card drawn is told seen only while the window is open', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  bot.seenFails.push(503)
  const { frame, offer } = await openCards(page, bot)
  await offer(bot.card({ status: 'done', expires_in: null }))
  await expect.poll(() => bot.seens.length).toBe(1)
  await close(page, frame)
  await after(page, 10 * SEEN_AGAIN)
  expect(bot.seens).toHaveLength(1)
  await open(page)
  await expect.poll(() => bot.seens.length).toBe(2)
})

for (const failure of [401, { status: 404, detail: 'no_such_action' }] as Failure[]) {
  test(`/seen answered with ${JSON.stringify(failure)} is not told again`, async ({ page, sites }) => {
    await pausedClock(page)
    const bot = cardSite(sites)
    bot.seenFails.push(failure)
    const { frame, offer } = await openCards(page, bot)
    await offer(bot.card({ status: 'done', expires_in: null }))
    await expect.poll(() => bot.seens.length).toBe(1)
    await after(page, 10 * SEEN_AGAIN)
    await close(page, frame)
    await open(page)
    await moment(page)
    expect(bot.seens).toHaveLength(1)
    await expect(frame.getByRole('alert')).toHaveCount(0)
  })
}

test('a sentence said while /seen is on its way is sent once it is answered', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { chat, offer } = await openCards(page, bot)
  const telling = bot.hold('seen')
  await offer(bot.card({ status: 'done', expires_in: null }))
  await expect.poll(() => bot.seens.length).toBe(1)
  await ask(chat, 'What next?')
  await moment(page)
  expect(bot.said).toHaveLength(1)
  telling()
  await expect(chat.bubbles.last()).toHaveText(echo('What next?'))
  expect(bot.said).toHaveLength(2)
})

test('seen in another tab first: the card on the page is only brought up to date, and nothing else is drawn or told', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = cardSite(sites)
  const { frame, words, offer } = await openCards(page, bot)
  const made = bot.card({ status: 'pending', expires_in: null })
  const card = await offer(made)
  bot.now.set(made.id, { ...made, status: 'approved', seen: true })
  bot.card({ status: 'done', expires_in: null, seen: true })
  await after(page, AGAIN)
  await expect(card.getByRole('status')).toHaveText(words.approved)
  await expect(frame.locator('.act')).toHaveCount(1)
  await expect(frame.locator('.note')).toHaveCount(0)
  expect(bot.seens).toEqual([])
})

test('/seen answered with 403 identity_expired: the identity renewed, and told again', async ({ page, sites }) => {
  const bot = memberSite(sites)
  const { offer } = await openAs(page, bot, 'ann')
  const telling = bot.hold('seen')
  const made = bot.card({ status: 'done', member: true, expires_in: null })
  await offer(made)
  await expect.poll(() => bot.seens.length).toBe(1)
  bot.lapsed.add('credential-1')
  telling()
  await expect.poll(() => bot.seens.length).toBe(2)
  expect(bot.identities).toEqual([{ token: 'pass-ann-2', credential: 'credential-1' }])
  await moment(page)
  expect(bot.seens.map((seen) => seen.id)).toEqual([made.id, made.id])
})

// --- refreshed or opened again (README "刷新或再打开")

test('after a refresh the cards waiting to be pressed or for a result are drawn at the end of the conversation, once', async ({ page, sites }) => {
  const bot = cardSite(sites)
  const { offer } = await openCards(page, bot)
  const draft = bot.card()
  const pending = bot.card({ status: 'pending', expires_in: null })
  await offer(draft)
  await offer(pending)
  expect(bot.lists).toEqual([])
  for (let time = 1; time <= 2; time++) {
    const { frame, chat, words } = cardsIn(await reopened(page), bot)
    await expect(frame.locator('.act')).toHaveCount(2)
    await expect(frame.locator('.act').getByRole('status')).toHaveText([words.check, words.pending])
    await expect(chat.bubbles).toHaveText([CONFIG.greeting, `About ${draft.id}`, words.ask, `About ${pending.id}`, words.ask])
    expect(await classes(frame)).toEqual(['msg ai', 'msg me', 'msg ai', 'msg me', 'msg ai', 'act', 'act'])
    await expect(frame.locator('.note')).toHaveCount(0)
    expect(bot.lists).toHaveLength(time)
  }
})

test('a member who saw a result and refreshed without a word still has it, with no news; said something, it is not drawn again', async ({ page, sites }) => {
  const bot = memberSite(sites)
  bot.card({ status: 'approved', member: true, expires_in: null })
  const first = await openAs(page, bot, 'ann')
  await expect(first.frame.locator('.note')).toHaveText(WORDS.en.news)
  await expect.poll(() => bot.seens.length).toBe(1)

  const second = await openAs(page, bot, 'ann', 'en', true)
  await expect(second.frame.locator('.act').getByRole('status')).toHaveText([WORDS.en.approved])
  await expect(second.frame.locator('.note')).toHaveCount(0)
  await ask(second.chat, 'Thank you')
  await expect(second.chat.bubbles.last()).toHaveText(echo('Thank you'))

  const third = await openAs(page, bot, 'ann', 'en', true)
  await expect.poll(() => bot.lists.length).toBe(3)
  await moment(page)
  await expect(third.frame.locator('.act')).toHaveCount(0)
  expect(bot.lists).toEqual(['credential-1', 'credential-1', 'credential-1'])
  expect(bot.seens).toHaveLength(1)
})

test('a channel with no actions never asks, with a conversation in hand or not', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.card({ status: 'pending', expires_in: null })
  const chat = parts(await opened(page))
  await ask(chat, 'Hello')
  await expect(chat.bubbles.last()).toHaveText(echo('Hello'))
  const frame = await reopened(page)
  await expect(parts(frame).bubbles).toHaveText([CONFIG.greeting, 'Hello', echo('Hello')])
  await close(page, frame)
  await open(page)
  await moment(page)
  expect(bot.lists).toEqual([])
  expect(bot.seens).toEqual([])
})

test('with no conversation in hand nothing is asked: opened, closed and opened, or its tab shown again', async ({ page, sites }) => {
  const bot = cardSite(sites)
  bot.card({ status: 'approved', expires_in: null })
  const frame = await opened(page)
  await moment(page)
  await close(page, frame)
  await open(page)
  await tab(frame, 'hidden')
  await tab(frame, 'visible')
  await moment(page)
  expect(bot.lists).toEqual([])
  expect(bot.seens).toEqual([])
  await expect(frame.locator('.act')).toHaveCount(0)
})
