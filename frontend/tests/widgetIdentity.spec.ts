import type { Frame, Page } from '@playwright/test'
import {
  API,
  CONFIG,
  DESKTOP,
  ELSEWHERE,
  LANGS,
  LOADER,
  OUTSIDE,
  PHONE,
  STORED,
  WORDS,
  Chatbot,
  ask,
  box,
  chatFrame,
  echo,
  embed,
  expect,
  iframe,
  parts,
  stored,
  style,
  test,
  visit,
  widgetFile,
  type Failure,
  type Sites,
} from './widget'

// The window and who is here (CHAT-TASK-219): DESIGN_INTEGRATION.md section 5
// and 15.20, the boards member-verify, member-noid and member-signed of
// docs/design/web-chat/, their words COPY.md's. The website's function and the
// made-up Chatbot answer for members; the real loader passes the tokens. The
// tokens are plain words, `pass-<who>-<n>`: the secret scan before a push
// knows only their shape.

const MEMBER = `${STORED}:member`
const MEMBERS = { ...CONFIG, identity: true }

/** The website: who is signed in, how often its function was called, and the ids the window asked with. */
interface Site {
  who: string | null
  asked: number
  requests: string[]
  release?: (value: unknown) => void
  AcuvenChat: { q: unknown[] }
}

// The website's function: `who` signed in with a new token each time; null no
// one; "throw", "hang" and "later" as they say, the last given by `release`.
// `who` is kept in the tab's sessionStorage, so a reload keeps it.
const PROVIDER = `<script>
window.AcuvenChat = window.AcuvenChat || { q: [] };
window.who = sessionStorage.who ? JSON.parse(sessionStorage.who) : null;
window.asked = 0; window.made = 0; window.requests = [];
addEventListener("message", function (event) {
  if (event.data && event.data.type === "acuven-chat:token-request") window.requests.push(event.data.id);
});
AcuvenChat.q.push(["identityProvider", function () {
  window.asked++;
  var who = window.who;
  if (who === "throw") throw new Error("token unavailable");
  if (who === "hang") return new Promise(function () {});
  if (who === "later") return new Promise(function (resolve) { window.release = resolve });
  if (who === null) return null;
  return "pass-" + who + "-" + (++window.made);
}]);
</script>`

// A website with the loader from before CHAT-TASK-219: it says nothing of opening and answers no request.
const OLD_LOADER = widgetFile('loader.js')
  .replace("'acuven-chat:opened'", "'acuven-chat:old-opened'")
  .replace("'acuven-chat:token-request'", "'acuven-chat:old-request'")

function site(sites: Sites, options: { attributes?: Record<string, string>; old?: boolean } = {}): Chatbot {
  sites.host(`${PROVIDER}${OUTSIDE}${embed(options.attributes)}`)
  if (options.old) sites.serve(LOADER, { body: OLD_LOADER, type: 'text/javascript; charset=utf-8' })
  const bot = new Chatbot(sites)
  bot.config = MEMBERS
  return bot
}

async function signedIn(page: Page, who: string | null): Promise<void> {
  await page.evaluate((value) => {
    ;(window as unknown as Site).who = value
    sessionStorage.who = JSON.stringify(value)
  }, who)
}

async function website<T>(page: Page, read: (site: Site) => T): Promise<T> {
  return page.evaluate(`(${read.toString()})(window)`) as Promise<T>
}

async function openAs(page: Page, who: string | null, name = WORDS.en.launch): Promise<Frame> {
  await visit(page, name)
  await signedIn(page, who)
  await page.getByRole('button', { name }).click()
  const frame = await chatFrame(page)
  await expect(iframe(page)).toBeVisible()
  return frame
}

async function closeIt(page: Page, frame: Frame, words = WORDS.en): Promise<void> {
  await parts(frame, words).close.click()
  await expect(page.getByRole('dialog')).toBeHidden()
}

async function openAgain(page: Page, name = WORDS.en.launch): Promise<void> {
  await page.getByRole('button', { name }).click()
  await expect(iframe(page)).toBeVisible()
}

/** Hidden, not covered: not on the page, and nothing reads it out. */
async function covered(frame: Frame): Promise<void> {
  await expect(frame.locator('.log')).toBeHidden()
  await expect(frame.locator('.foot')).toBeHidden()
  await expect(frame.getByRole('log')).toHaveCount(0)
  await expect(frame.getByRole('textbox')).toHaveCount(0)
  expect(await frame.locator('body').ariaSnapshot()).not.toContain('Hello')
}

async function noid(frame: Frame, words = WORDS.en): Promise<void> {
  await covered(frame)
  const alert = frame.getByRole('alert')
  await expect(alert.getByRole('heading')).toHaveText(words.noid)
  await expect(alert.locator('p')).toHaveText(words.noid2)
  await expect(alert.getByRole('button', { name: words.retry })).toBeVisible()
  await expect(frame.locator('.head').getByRole('button', { name: words.end })).toBeHidden()
}

/** What is in the input while covered: read off the element, the accessibility tree has none. */
async function held(frame: Frame): Promise<string> {
  return frame.locator('.foot textarea').inputValue()
}

const EARLIER = [CONFIG.greeting, 'Hello', echo('Hello')]

/** A conversation of one sentence for `who`, the window open on it. */
async function conversation(page: Page, sites: Sites, who: string | null, options: { old?: boolean } = {}) {
  const bot = site(sites, options)
  const frame = await openAs(page, who)
  const chat = parts(frame)
  await ask(chat, 'Hello')
  await expect(chat.bubbles).toHaveText(EARLIER)
  return { bot, frame, chat }
}

/** The same conversation, the window closed and opened again with `who` signed in by then. */
async function backAs(page: Page, sites: Sites, was: string | null, who: string | null, before: (bot: Chatbot) => void = () => {}) {
  const found = await conversation(page, sites, was)
  await found.chat.input.fill('half typed')
  await closeIt(page, found.frame)
  await signedIn(page, who)
  before(found.bot)
  await openAgain(page)
  return found
}

const notes = (frame: Frame) => frame.locator('.log .note')

/** Time stood still, so the loader's five seconds never run out while a test holds a token back. */
async function stillClock(page: Page): Promise<void> {
  await page.clock.install({ time: new Date('2027-01-01T10:00:00+08:00') })
  await page.clock.pauseAt(new Date('2027-01-01T10:01:00+08:00'))
}

async function rounded(locator: Parameters<typeof box>[0]) {
  const found = await box(locator)
  return [found.x, found.y, found.width, found.height].map(Math.round)
}

// --- opening: 15.20's table, a token and a conversation in hand

test('a token, a conversation: 200 shows it as it was, with what was typed', async ({ page, sites }) => {
  const { bot, chat, frame } = await backAs(page, sites, 'alice', 'alice')
  await expect(chat.bubbles).toHaveText(EARLIER)
  await expect(chat.input).toHaveValue('half typed')
  await expect(notes(frame)).toHaveCount(0)
  expect(bot.identities).toEqual([{ token: 'pass-alice-2', credential: 'credential-1' }])
  expect(bot.opened).toEqual([{ language: 'en', token: 'pass-alice-1' }])
})

test('a token, a member’s conversation, 409: someone else; a new one with the same token, no word, nothing typed left', async ({ page, sites }) => {
  const { bot, chat, frame } = await backAs(page, sites, 'alice', 'bob')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.input).toHaveValue('')
  await expect(notes(frame)).toHaveCount(0)
  expect(bot.identities).toEqual([{ token: 'pass-bob-2', credential: 'credential-1' }])
  expect(bot.opened).toEqual([
    { language: 'en', token: 'pass-alice-1' },
    { language: 'en', token: 'pass-bob-2' },
  ])
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-2', [MEMBER]: '1' })
})

test('a token, an anonymous conversation, 409: signed in since; a member’s, said so, and what was typed stays', async ({ page, sites }) => {
  const { bot, chat, frame } = await backAs(page, sites, null, 'alice')
  await expect(notes(frame)).toHaveText(WORDS.en.signed)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.input).toHaveValue('half typed')
  expect(bot.identities).toEqual([{ token: 'pass-alice-1', credential: 'credential-1' }])
  expect(bot.opened).toEqual([{ language: 'en' }, { language: 'en', token: 'pass-alice-1' }])
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-2', [MEMBER]: '1' })
})

for (const [title, was, note] of [
  ['a member’s', 'alice', null],
  ['an anonymous', null, WORDS.en.signed],
] as const) {
  test(`a token, ${title} conversation, 401: a member’s opened, ${note ? 'said so' : 'with no word'}`, async ({ page, sites }) => {
    const { bot, chat, frame } = await backAs(page, sites, was, 'alice', (bot) => bot.kept.clear())
    await expect(chat.bubbles).toHaveText([CONFIG.greeting])
    if (note) await expect(notes(frame)).toHaveText(note)
    else await expect(notes(frame)).toHaveCount(0)
    const given = bot.identities.map((checked) => checked.token)
    expect(given).toHaveLength(1)
    expect(bot.opened.at(-1)).toEqual({ language: 'en', token: given[0] })
    await expect.poll(async () => (await stored(frame))[MEMBER]).toBe('1')
  })
}

test('a token refused with an anonymous conversation in hand: as no one signed in, it shows, and no token is asked for again', async ({ page, sites }) => {
  const { bot, chat, frame } = await backAs(page, sites, null, 'alice', (bot) => (bot.refuse = true))
  await expect(chat.bubbles).toHaveText(EARLIER)
  await expect(notes(frame)).toHaveCount(0)
  expect(bot.identities).toEqual([
    { token: 'pass-alice-1', credential: 'credential-1' },
    { token: null, credential: 'credential-1' },
  ])
  const asked = await website(page, (site) => site.asked)
  await ask(chat, 'More')
  await expect(chat.bubbles).toHaveCount(5)
  expect(await website(page, (site) => site.asked)).toBe(asked)
  expect(bot.opened).toEqual([{ language: 'en' }])
  expect(bot.said.map((sentence) => sentence.credential)).toEqual(['credential-1', 'credential-1'])
})

for (const [title, was, failure] of [
  ['a member’s conversation and 503', 'alice', 503],
  ['a member’s conversation and the token refused', 'alice', { status: 403, detail: 'identity_refused' }],
  ['an anonymous conversation and no answer', null, null],
] as [string, string | null, Failure][]) {
  test(`a token, ${title}: member-noid, the conversation kept`, async ({ page, sites }) => {
    const { bot, frame } = await backAs(page, sites, was, 'alice', (bot) => bot.identityFails.push(failure))
    await noid(frame)
    expect(bot.ended).toEqual([])
    expect((await stored(frame))[STORED]).toBe('credential-1')
  })
}

// --- a token, no conversation

test('a token and no conversation: a member’s opened with it, and the greeting', async ({ page, sites }) => {
  const bot = site(sites)
  const frame = await openAs(page, 'alice')
  const chat = parts(frame)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.chips).toHaveCount(3)
  expect(bot.opened).toEqual([{ language: 'en', token: 'pass-alice-1' }])
  expect(bot.identities).toEqual([])
  expect(bot.recalls).toEqual([])
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-1', [MEMBER]: '1' })
  await ask(chat, 'Hi')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Hi', echo('Hi')])
  expect(bot.said.map((sentence) => sentence.credential)).toEqual(['credential-1'])
})

for (const [title, failure] of [
  ['403', { status: 403, detail: 'identity_refused' }],
  ['503', 503],
  ['no answer', null],
  ['429 for the day', { status: 429, detail: 'day' }],
] as [string, Failure][]) {
  test(`a token and no conversation, the opening answered ${title}: the greeting, as not signed in`, async ({ page, sites }) => {
    const bot = site(sites)
    bot.openFails.push(failure)
    const frame = await openAs(page, 'alice')
    const chat = parts(frame)
    await expect(chat.bubbles).toHaveText([CONFIG.greeting])
    await expect(chat.chips).toHaveCount(3)
    await expect(chat.input).toBeVisible()
    await expect(notes(frame)).toHaveCount(0)
    expect(bot.opened).toEqual([{ language: 'en', token: 'pass-alice-1' }])
    expect(await stored(frame)).toEqual({})
  })
}

// --- no one signed in

test('no one, an anonymous conversation: 200 shows it', async ({ page, sites }) => {
  const { bot, chat } = await backAs(page, sites, null, null)
  await expect(chat.bubbles).toHaveText(EARLIER)
  await expect(chat.input).toHaveValue('half typed')
  expect(bot.identities).toEqual([{ token: null, credential: 'credential-1' }])
})

test('no one, a member’s conversation, 409: cleared to the greeting, nothing typed left, no word, nothing opened', async ({ page, sites }) => {
  const { bot, chat, frame } = await backAs(page, sites, 'alice', null)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.chips).toHaveCount(3)
  await expect(chat.input).toHaveValue('')
  await expect(notes(frame)).toHaveCount(0)
  expect(bot.identities).toEqual([{ token: null, credential: 'credential-1' }])
  expect(bot.opened).toHaveLength(1)
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  expect(await stored(frame)).toEqual({})
})

test('no one, 401: an anonymous conversation is new and said so, a member’s goes to the greeting with no word', async ({ page, sites }) => {
  const anonymous = await backAs(page, sites, null, null, (bot) => bot.kept.clear())
  await expect(notes(anonymous.frame)).toHaveText(WORDS.en.fresh)
  await expect(anonymous.chat.bubbles).toHaveText([CONFIG.greeting])
  expect(await stored(anonymous.frame)).toEqual({})
})

test('no one, a member’s conversation ended, 401: the greeting with no word', async ({ page, sites }) => {
  const { chat, frame } = await backAs(page, sites, 'alice', null, (bot) => bot.kept.clear())
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(notes(frame)).toHaveCount(0)
  await expect(chat.input).toHaveValue('')
  expect(await stored(frame)).toEqual({})
})

test('no one, a conversation, 503: member-noid', async ({ page, sites }) => {
  const { frame } = await backAs(page, sites, null, null, (bot) => bot.identityFails.push(503))
  await noid(frame)
})

test('no one and no conversation: the greeting, and nothing asked of the server', async ({ page, sites }) => {
  const bot = site(sites)
  const frame = await openAs(page, null)
  await expect(parts(frame).bubbles).toHaveText([CONFIG.greeting])
  expect(await website(page, (site) => site.asked)).toBe(1)
  expect(bot.identities).toEqual([])
  expect(bot.opened).toEqual([])
})

// --- the website failing

for (const [title, was] of [
  ['a member’s', 'alice'],
  ['an anonymous', null],
] as const) {
  test(`the website failing, ${title} conversation: member-noid, the conversation kept`, async ({ page, sites }) => {
    const { bot, frame } = await backAs(page, sites, was, 'throw')
    await noid(frame)
    expect(bot.identities).toEqual([])
    expect(bot.ended).toEqual([])
  })
}

test('the website failing and no conversation: the greeting', async ({ page, sites }) => {
  const bot = site(sites)
  const frame = await openAs(page, 'throw')
  await expect(parts(frame).bubbles).toHaveText([CONFIG.greeting])
  expect(bot.opened).toEqual([])
})

test('a loader that never answers: no conversation is the greeting; an anonymous one is checked as no one and shown; a member’s is member-noid', async ({ page, sites }) => {
  await page.clock.install()
  const bot = site(sites, { old: true })
  const frame = await openAs(page, 'alice')
  const chat = parts(frame)
  await covered(frame)
  await page.clock.runFor(7_000)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  // Not asked again until it is opened again: said at once.
  await ask(chat, 'Hello')
  await expect(chat.bubbles).toHaveText(EARLIER)
  expect(bot.opened).toEqual([{ language: 'en' }])

  await closeIt(page, frame)
  await openAgain(page)
  await covered(frame)
  await page.clock.runFor(7_000)
  await expect(chat.bubbles).toHaveText(EARLIER)
  expect(bot.identities).toEqual([{ token: null, credential: 'credential-1' }])

  // A member's, kept from a page with the new loader.
  bot.members.set('credential-1', 'alice')
  await frame.evaluate((key) => localStorage.setItem(key, '1'), MEMBER)
  await page.reload()
  await openAgain(page)
  const again = await chatFrame(page)
  await page.clock.runFor(7_000)
  await noid(again)
})

test('404 not_available when checking: "stopped"', async ({ page, sites }) => {
  const stopped = await backAs(page, sites, 'alice', 'alice', (bot) => bot.identityFails.push(404))
  await expect(stopped.frame.getByRole('alert').getByRole('heading')).toHaveText(WORDS.en.off)
  await expect(stopped.frame.getByRole('log')).toHaveCount(0)
})

test('404 with no code when checking a member’s: cleared to the greeting, and the window no longer covers itself', async ({ page, sites }) => {
  const { bot, chat, frame } = await backAs(page, sites, 'alice', 'alice', (bot) => bot.identityFails.push({ status: 404 }))
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.input).toHaveValue('')
  expect(await stored(frame)).toEqual({})
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  const asked = await website(page, (site) => site.asked)
  await closeIt(page, frame)
  expect(await frame.evaluate(() => document.querySelector<HTMLElement>('.log')!.hidden)).toBe(false)
  await openAgain(page)
  await ask(chat, 'Plain')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Plain', echo('Plain')])
  expect(await website(page, (site) => site.asked)).toBe(asked)
})

// --- before it is checked

test('until it is checked, an earlier conversation is neither on the page nor read out, and not read back', async ({ page, sites }) => {
  const { bot } = await conversation(page, sites, 'alice')
  const release = bot.hold('identity')
  await page.reload()
  await openAgain(page)
  const frame = await chatFrame(page)
  await expect.poll(() => bot.identities.length).toBe(1)
  await covered(frame)
  await expect(frame.getByText('Hello', { exact: true })).toHaveCount(0)
  expect(bot.recalls).toEqual([])
  // Checking takes a moment: then it says so.
  await expect(frame.getByRole('status')).toHaveText(WORDS.en.verify)
  release()
  await expect(parts(frame).bubbles).toHaveText(EARLIER)
  expect(bot.recalls).toEqual(['credential-1'])
  await expect(frame.getByRole('status')).toHaveCount(0)
})

test('covered the moment it is closed; opened again, nothing of it shows until it is checked', async ({ page, sites }) => {
  const { bot, frame, chat } = await conversation(page, sites, 'alice')
  await closeIt(page, frame)
  expect(await frame.evaluate(() => [document.querySelector<HTMLElement>('.log')!.hidden, document.querySelector<HTMLElement>('.foot')!.hidden])).toEqual([true, true])
  await frame.evaluate(() => {
    const log = document.querySelector<HTMLElement>('.log')!
    const seen: boolean[] = ((window as unknown as { seen: boolean[] }).seen = [])
    new MutationObserver(() => seen.push(log.hidden === true)).observe(log, { attributes: true, attributeFilter: ['hidden'] })
  })
  const release = bot.hold('identity')
  await openAgain(page)
  await expect.poll(() => bot.identities.length).toBe(1)
  await covered(frame)
  release()
  await expect(chat.bubbles).toHaveText(EARLIER)
  const seen = await frame.evaluate(() => (window as unknown as { seen: boolean[] }).seen)
  expect(seen.at(-1)).toBe(false)
  expect(seen.slice(0, -1)).not.toContain(false)
})

test('with the loader from before, closed and opened again it is covered too, and checked once on the focus', async ({ page, sites }) => {
  await page.clock.install()
  const bot = site(sites, { old: true })
  const frame = await openAs(page, null)
  const chat = parts(frame)
  await page.clock.runFor(7_000)
  await ask(chat, 'Hello')
  await expect(chat.bubbles).toHaveText(EARLIER)
  await closeIt(page, frame)
  expect(await frame.evaluate(() => document.querySelector<HTMLElement>('.log')!.hidden)).toBe(true)
  await openAgain(page)
  await covered(frame)
  await page.clock.runFor(7_000)
  await expect(chat.bubbles).toHaveText(EARLIER)
  expect(bot.identities).toEqual([{ token: null, credential: 'credential-1' }])
})

// --- logging out

test('logout: the conversation and what was typed go at once, with no word; the server is told', async ({ page, sites }) => {
  const { bot, frame, chat } = await conversation(page, sites, 'alice')
  await chat.input.fill('half typed')
  await page.evaluate(() => (window as unknown as Site).AcuvenChat.q.push(['logout']))
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.input).toHaveValue('')
  await expect(notes(frame)).toHaveCount(0)
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  expect(await stored(frame)).toEqual({})
})

test('logout while a token is being asked for: the greeting, and the token that comes after is not used', async ({ page, sites }) => {
  await stillClock(page)
  const { bot, frame, chat } = await backAs(page, sites, 'alice', 'later')
  await covered(frame)
  await expect.poll(() => website(page, (site) => typeof site.release)).toBe('function')
  await page.evaluate(() => (window as unknown as Site).AcuvenChat.q.push(['logout']))
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.input).toBeVisible()
  await page.evaluate(() => (window as unknown as Site).release!('pass-alice-7'))
  await page.waitForTimeout(500)
  expect(bot.identities).toEqual([])
  expect(bot.opened).toEqual([{ language: 'en', token: 'pass-alice-1' }])
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
})

test('logout while the window is closed: opened again, the greeting', async ({ page, sites }) => {
  const { bot, frame, chat } = await conversation(page, sites, 'alice')
  await closeIt(page, frame)
  await signedIn(page, null)
  await page.evaluate(() => (window as unknown as Site).AcuvenChat.q.push(['logout']))
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  await openAgain(page)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  expect(bot.identities).toEqual([])
})

// --- Try again

test('Try again asks for the config first: the switch turned off clears a member’s, an anonymous one shows as it was', async ({ page, sites }) => {
  const member = await backAs(page, sites, 'alice', 'alice', (bot) => bot.identityFails.push(503))
  await noid(member.frame)
  member.bot.config = CONFIG
  await member.frame.getByRole('button', { name: WORDS.en.retry }).click()
  await expect(member.chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(member.chat.input).toHaveValue('')
  await expect.poll(() => member.bot.ended).toEqual(['credential-1'])
  expect(member.bot.langs).toEqual(['en', 'en'])
})

test('Try again with an anonymous conversation and the switch turned off: it shows as it was', async ({ page, sites }) => {
  const { bot, frame, chat } = await backAs(page, sites, null, 'throw')
  await noid(frame)
  bot.config = CONFIG
  await frame.getByRole('button', { name: WORDS.en.retry }).click()
  await expect(chat.bubbles).toHaveText(EARLIER)
  await expect(chat.input).toHaveValue('half typed')
  expect(bot.ended).toEqual([])
})

test('Try again with a member’s token still refused: cleared to the greeting, with no word', async ({ page, sites }) => {
  const { bot, frame, chat } = await backAs(page, sites, 'alice', 'alice', (bot) => (bot.refuse = true))
  await noid(frame)
  await frame.getByRole('button', { name: WORDS.en.retry }).click()
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.input).toHaveValue('')
  await expect(notes(frame)).toHaveCount(0)
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  expect(bot.identities.map((checked) => checked.credential)).toEqual(['credential-1', 'credential-1'])
})

test('Try again, checked this time: the conversation as it was', async ({ page, sites }) => {
  const { frame, chat } = await backAs(page, sites, 'alice', 'alice', (bot) => bot.identityFails.push(503))
  await noid(frame)
  await frame.getByRole('button', { name: WORDS.en.retry }).click()
  await expect(chat.bubbles).toHaveText(EARLIER)
  await expect(chat.input).toHaveValue('half typed')
})

// --- saying something (5.1, P-1)

test('signed in midway through an anonymous conversation: the next sentence opens a member’s, said to be new, and is said once in it', async ({ page, sites }) => {
  const { bot, frame, chat } = await conversation(page, sites, null)
  await signedIn(page, 'alice')
  await ask(chat, 'Where is my order?')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Where is my order?', echo('Where is my order?')])
  await expect(notes(frame)).toHaveText(WORDS.en.signed)
  await expect(frame.locator('.log > *')).toHaveClass(['note', 'msg ai', 'msg me', 'msg ai'])
  expect(bot.said.map((sentence) => [sentence.text, sentence.credential])).toEqual([
    ['Hello', 'credential-1'],
    ['Where is my order?', 'credential-2'],
  ])
  expect(bot.opened).toEqual([{ language: 'en' }, { language: 'en', token: 'pass-alice-1' }])
  expect(bot.identities).toEqual([])
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-2', [MEMBER]: '1' })
})

test('no one signed in: each sentence is said as before, nothing more asked of the server', async ({ page, sites }) => {
  const { bot, chat } = await conversation(page, sites, null)
  await ask(chat, 'Two')
  await expect(chat.bubbles).toHaveCount(5)
  expect(bot.opened).toEqual([{ language: 'en' }])
  expect(bot.identities).toEqual([])
  expect(bot.said.map((sentence) => sentence.credential)).toEqual(['credential-1', 'credential-1'])
  const asked = sites.requests.filter((address) => address.startsWith(API)).map((address) => new URL(address).pathname)
  expect(asked).toEqual(['/api/widget/v1/config', '/api/widget/v1/conversations', '/api/widget/v1/messages', '/api/widget/v1/messages'])
})

test('a token refused when a sentence is said: as not signed in, every sentence goes through, and a member’s is tried only once', async ({ page, sites }) => {
  const { bot, chat, frame } = await conversation(page, sites, null)
  bot.refuse = true
  await signedIn(page, 'alice')
  // One at a time: while a sentence is being answered, Enter says nothing.
  for (const [index, words] of ['One', 'Two', 'Three'].entries()) {
    await ask(chat, words)
    await expect(chat.bubbles).toHaveCount(5 + 2 * index)
  }
  expect(bot.opened).toEqual([{ language: 'en' }, { language: 'en', token: 'pass-alice-1' }])
  expect(bot.said.map((sentence) => sentence.credential)).toEqual(Array(4).fill('credential-1'))
  expect(await website(page, (site) => site.asked)).toBe(3)
  await expect(notes(frame)).toHaveCount(0)
})

test('a member’s identity lapsed when saying something: renewed, the same message_id said once more, and only once', async ({ page, sites }) => {
  const { bot, chat } = await conversation(page, sites, 'alice')
  bot.lapsed.add('credential-1')
  await ask(chat, 'Again')
  await expect(chat.bubbles).toHaveText([...EARLIER, 'Again', echo('Again')])
  expect(bot.identities).toEqual([{ token: 'pass-alice-2', credential: 'credential-1' }])
  const again = bot.said.slice(1)
  expect(again.map((sentence) => sentence.text)).toEqual(['Again', 'Again'])
  expect(again[0].message_id).toBe(again[1].message_id)
})

test('a member’s identity still lapsed after it is renewed: member-noid, the sentence back in the input', async ({ page, sites }) => {
  const { bot, frame, chat } = await conversation(page, sites, 'alice')
  bot.lapsed.add('credential-1')
  bot.stayLapsed = true
  await ask(chat, 'Again')
  await noid(frame)
  expect(bot.said).toHaveLength(3)
  expect(bot.identities).toHaveLength(1)
  expect(await held(frame)).toBe('Again')
})

for (const [title, who, wait] of [
  ['throws', 'throw', 0],
  ['gives nothing in five seconds', 'hang', 5_000],
] as const) {
  test(`a member’s identity ending and the website’s function ${title}: member-noid, the sentence back in the input, no spinning on`, async ({ page, sites }) => {
    await page.clock.install()
    const bot = site(sites)
    bot.expiresIn = 30
    const frame = await openAs(page, 'alice')
    const chat = parts(frame)
    await expect(chat.bubbles).toHaveText([CONFIG.greeting])
    await signedIn(page, who)
    await ask(chat, 'Next')
    if (wait) await page.clock.runFor(wait)
    await noid(frame)
    await expect(frame.getByRole('img', { name: WORDS.en.typing })).toHaveCount(0)
    expect(bot.said).toEqual([])
    expect(await held(frame)).toBe('Next')
  })
}

test('a member’s identity ending before a sentence: renewed first, then said', async ({ page, sites }) => {
  const bot = site(sites)
  bot.expiresIn = 30
  const frame = await openAs(page, 'alice')
  const chat = parts(frame)
  await ask(chat, 'Next')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Next', echo('Next')])
  expect(bot.identities).toEqual([{ token: 'pass-alice-2', credential: 'credential-1' }])
})

test('someone else signed in when a member says something: cleared, the sentence too, with no word', async ({ page, sites }) => {
  const bot = site(sites)
  bot.expiresIn = 30
  const frame = await openAs(page, 'alice')
  const chat = parts(frame)
  await signedIn(page, 'bob')
  await ask(chat, 'My orders')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.input).toHaveValue('')
  await expect(notes(frame)).toHaveCount(0)
  expect(bot.said).toEqual([])
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
})

test('while open, an identity that ends is renewed; someone else by then, cleared; closed, it waits', async ({ page, sites }) => {
  await page.clock.install()
  const bot = site(sites)
  bot.expiresIn = 120
  const frame = await openAs(page, 'alice')
  const chat = parts(frame)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await page.clock.runFor(120_000)
  await expect.poll(() => bot.identities).toEqual([{ token: 'pass-alice-2', credential: 'credential-1' }])
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])

  await closeIt(page, frame)
  await page.clock.runFor(120_000)
  await page.waitForTimeout(200)
  expect(bot.identities).toHaveLength(1)
  await openAgain(page)
  await expect.poll(() => bot.identities.length).toBe(2)
  await expect(chat.input).toBeVisible()

  await signedIn(page, 'bob')
  await page.clock.runFor(120_000)
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  expect(await stored(frame)).toEqual({})
})

// --- other tabs

test('another tab with someone else: this one is cleared and checks the credential there now', async ({ page, sites, context }) => {
  const { bot, chat } = await conversation(page, sites, 'alice')
  // The website signs in for the whole browser.
  await signedIn(page, 'bob')
  const other = await context.newPage()
  const otherFrame = await openAs(other, 'bob')
  await expect(parts(otherFrame).bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.input).toBeVisible()
  await expect.poll(() => bot.identities.filter((checked) => checked.credential === 'credential-2')).toHaveLength(1)
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  await ask(chat, 'From here')
  await expect.poll(() => bot.said.at(-1)?.credential).toBe('credential-2')
})

test('another tab logged out: this one goes to the greeting and opens nothing', async ({ page, sites, context }) => {
  const { bot, chat, frame } = await conversation(page, sites, 'alice')
  const other = await context.newPage()
  const otherFrame = await openAs(other, 'alice')
  await expect(parts(otherFrame).bubbles).toHaveText(EARLIER)
  await other.evaluate(() => (window as unknown as Site).AcuvenChat.q.push(['logout']))
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(notes(frame)).toHaveCount(0)
  expect(bot.opened).toHaveLength(1)
  expect(await stored(frame)).toEqual({})
})

test('two tabs told "someone else" at once: both end on one new credential, still kept', async ({ page, sites, context }) => {
  const { bot, frame } = await conversation(page, sites, 'alice')
  const other = await context.newPage()
  const otherFrame = await openAs(other, 'alice')
  await expect(parts(otherFrame).bubbles).toHaveText(EARLIER)
  await closeIt(page, frame)
  await closeIt(other, otherFrame)
  await signedIn(page, 'bob')
  await signedIn(other, 'bob')
  const release = bot.hold('identity')
  await openAgain(page)
  await openAgain(other)
  await expect.poll(() => bot.identities.length).toBe(3)
  release()
  await expect(parts(frame).bubbles).toHaveText([CONFIG.greeting])
  await expect(parts(otherFrame).bubbles).toHaveText([CONFIG.greeting])
  await expect.poll(async () => (await stored(frame))[STORED] ?? 'none').toMatch(/^credential-[23]$/)
  await page.waitForTimeout(500)
  const kept = (await stored(frame))[STORED]
  await ask(parts(frame), 'From one')
  await ask(parts(otherFrame), 'From two')
  await expect.poll(() => bot.said.slice(1).map((sentence) => sentence.credential)).toEqual([kept, kept])
  expect((await stored(otherFrame))[STORED]).toBe(kept)
})

// --- what is listened to, and where a token goes

test('a token from the window itself, another iframe, or with another id is let be', async ({ page, sites }) => {
  await stillClock(page)
  sites.serve(`${ELSEWHERE}/forged`, { body: '<!doctype html><html><head><link rel="icon" href="data:,"></head><body></body></html>' })
  const { bot, chat, frame } = await backAs(page, sites, 'alice', 'later')
  await expect.poll(() => website(page, (site) => typeof site.release)).toBe('function')
  const id = await website(page, (site) => site.requests[site.requests.length - 1])
  const forged = { type: 'acuven-chat:token', id, token: 'pass-mallory-1' }

  await page.evaluate(
    (data) => document.querySelector('acuven-chat')!.shadowRoot!.querySelector('iframe')!.contentWindow!.postMessage(data, '*'),
    { ...forged, id: `${id}-not` },
  )
  await frame.evaluate((data) => window.postMessage(data, '*'), forged)
  await page.evaluate((src) => {
    const sibling = document.createElement('iframe')
    sibling.src = src
    document.body.append(sibling)
  }, `${ELSEWHERE}/forged`)
  await expect.poll(() => page.frames().some((found) => found.url() === `${ELSEWHERE}/forged`)).toBe(true)
  const sibling = page.frames().find((found) => found.url() === `${ELSEWHERE}/forged`)!
  await sibling.waitForLoadState()
  await sibling.evaluate((data) => {
    for (let i = 0; i < parent.frames.length; i++) if (parent.frames[i] !== window) parent.frames[i].postMessage(data, '*')
  }, forged)
  await page.waitForTimeout(300)
  expect(bot.identities).toEqual([])
  await covered(frame)

  await page.evaluate(() => (window as unknown as Site).release!('pass-alice-9'))
  await expect(chat.bubbles).toHaveText(EARLIER)
  expect(bot.identities).toEqual([{ token: 'pass-alice-9', credential: 'credential-1' }])
})

test('a token goes only in the body to the Chatbot: not kept, not in an address, not logged', async ({ page, sites, context }) => {
  const logged: string[] = []
  context.on('console', (message) => logged.push(message.text()))
  const { bot, frame } = await backAs(page, sites, 'alice', 'alice')
  await expect(parts(frame).bubbles).toHaveText(EARLIER)
  expect(bot.opened[0]).toEqual({ language: 'en', token: 'pass-alice-1' })
  expect(bot.identities[0].token).toBe('pass-alice-2')
  expect(sites.requests.filter((address) => address.includes('pass-'))).toEqual([])
  expect(JSON.stringify(await stored(frame))).not.toContain('pass-')
  expect(await frame.evaluate(() => JSON.stringify(sessionStorage))).not.toContain('pass-')
  expect(logged.filter((line) => line.includes('pass-'))).toEqual([])
})

// --- a channel that does not know members

test('a channel that does not know members: no token asked for, and the requests as before', async ({ page, sites }) => {
  const bot = site(sites)
  bot.config = CONFIG
  const frame = await openAs(page, 'alice')
  const chat = parts(frame)
  await ask(chat, 'Hello')
  await expect(chat.bubbles).toHaveText(EARLIER)
  await closeIt(page, frame)
  await openAgain(page)
  await expect(chat.bubbles).toHaveText(EARLIER)
  await page.evaluate(() => (window as unknown as Site).AcuvenChat.q.push(['logout']))
  await page.waitForTimeout(300)
  await expect(chat.bubbles).toHaveText(EARLIER)
  expect(await website(page, (site) => site.asked)).toBe(0)
  expect(await website(page, (site) => site.requests)).toEqual([])
  expect(bot.identities).toEqual([])
  expect(bot.opened).toEqual([{ language: 'en' }])
  const asked = sites.requests.filter((address) => address.startsWith(API)).map((address) => new URL(address).pathname)
  expect(asked).toEqual(['/api/widget/v1/config', '/api/widget/v1/conversations', '/api/widget/v1/messages'])
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-1' })
})

test('a member’s credential left from when the channel knew members: not read back, straight to the greeting', async ({ page, sites }) => {
  const { bot } = await conversation(page, sites, 'alice')
  bot.config = CONFIG
  await page.reload()
  await openAgain(page)
  const frame = await chatFrame(page)
  const chat = parts(frame)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.chips).toHaveCount(3)
  await expect(notes(frame)).toHaveCount(0)
  expect(bot.recalls).toEqual([])
  expect(await stored(frame)).toEqual({})
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
})

// --- the boards

for (const lang of LANGS) {
  test(`the words of member-signed, member-verify and member-noid are COPY.md’s in ${lang}`, async ({ page, sites }) => {
    const words = WORDS[lang]
    site(sites, { attributes: { 'data-lang': lang } })
    const frame = await openAs(page, null, words.launch)
    const chat = parts(frame, words)
    await ask(chat, 'Hello')
    await expect(chat.bubbles).toHaveCount(3)
    await signedIn(page, 'alice')
    await ask(chat, 'Again')
    await expect(notes(frame)).toHaveText(words.signed)

    await closeIt(page, frame, words)
    await signedIn(page, 'later')
    await openAgain(page, words.launch)
    await expect(frame.getByRole('status')).toHaveText(words.verify)
    await expect.poll(() => website(page, (site) => typeof site.release)).toBe('function')
    // Something that is no token: failed.
    await page.evaluate(() => (window as unknown as Site).release!(42))
    await noid(frame, words)
  })
}

for (const [name, size] of [
  ['desktop', DESKTOP],
  ['phone', PHONE],
] as const) {
  test(`member-verify and member-noid are drawn as the ${name} boards have them`, async ({ page, sites }) => {
    await page.setViewportSize(size)
    const { frame } = await backAs(page, sites, 'alice', 'later')
    const chat = parts(frame)
    const status = frame.getByRole('status')
    await expect(status).toHaveText(WORDS.en.verify)
    await expect(chat.person).toBeVisible()
    await expect(frame.getByRole('button', { name: WORDS.en.close })).toBeVisible()
    const spin = frame.locator('.middle .spin')
    expect(await style(spin, 'width', 'height', 'border-top-color', 'border-left-color', 'animation-name')).toEqual([
      '28px',
      '28px',
      'rgb(21, 87, 224)',
      'rgb(216, 226, 241)',
      'wc-spin',
    ])
    // Below the row on top, to the bottom of the window, the whole width.
    const [x, y, width, height] = await rounded(iframe(page))
    const row = await rounded(chat.person)
    const middle = await rounded(status)
    expect(middle).toEqual([x, row[1] + row[3], width, y + height - (row[1] + row[3])])

    await expect.poll(() => website(page, (site) => typeof site.release)).toBe('function')
    await page.evaluate(() => (window as unknown as Site).release!(42))
    await noid(frame)
    const alert = frame.getByRole('alert')
    expect(await rounded(alert)).toEqual(middle)
    expect(await style(alert.getByRole('heading'), 'font-size', 'font-weight')).toEqual(['18px', '700'])
    expect(await style(alert.locator('p'), 'color')).toEqual(['rgb(77, 93, 122)'])
    const retry = alert.getByRole('button', { name: WORDS.en.retry })
    expect(await style(retry, 'margin-top', 'min-height', 'color')).toEqual(['12px', '44px', 'rgb(20, 80, 192)'])
    expect(await frame.evaluate(() => document.activeElement === document.body)).toBe(true)
  })
}

test('with reduced motion asked for, the spinner is still', async ({ page, sites }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const { frame } = await backAs(page, sites, 'alice', 'later')
  await expect(frame.getByRole('status')).toBeVisible()
  expect(await style(frame.locator('.spin'), 'animation-name')).toEqual(['none'])
})
