import type { Frame, Page } from '@playwright/test'
import {
  API,
  CHAT,
  CONFIG,
  LANGS,
  PHONE,
  STORED,
  UUID,
  WORDS,
  active,
  ask,
  box,
  echo,
  expect,
  heard,
  heardFromWindow,
  iframe,
  opened,
  parts,
  reopened,
  setUp,
  stored,
  style,
  test,
  touchScreen,
  type Chatbot,
  type Failure,
  type Sites,
} from './widget'

// The window when things go wrong, and ending a conversation (CHAT-TASK-172):
// DESIGN_WEB_CHAT.md 5.1, its table of errors and what follows it, and the
// codes of section 13; the boards failed, slow, limit, stopped, lost, fresh
// and end of docs/design/web-chat/, their words COPY.md's in each language.
// The made-up Chatbot is ./widget's; the time, where it matters, Playwright's
// clock, moved only by the test.

const SENTENCE = 'How much for a small CRM?'
const NOW = '2026-12-27T10:00:00.000+08:00'
const STILL = { status: 409, detail: 'still_answering' }

/** What the window draws of what went wrong, and End chat. */
function trouble(frame: Frame, words = WORDS.en) {
  return {
    alert: frame.getByRole('alert'),
    retry: frame.getByRole('button', { name: words.retry, exact: true }),
    // "Not sent", which is not read out.
    unsent: frame.locator('.log .trouble:not([role])'),
    note: frame.locator('.log .note'),
    end: frame.locator('.head').getByRole('button', { name: words.end, exact: true }),
    sure: frame.getByRole('alertdialog', { name: words.sure }),
  }
}

/** The classes of what is in the log, in order. */
function drawnInLog(frame: Frame) {
  return frame.locator('.log > *')
}

type Kind = 'failed' | 'slow' | 'limit' | 'stopped'

/** The window as the board of `kind` has it, SENTENCE the visitor's words that did not go through. */
async function shows(frame: Frame, kind: Kind, words = WORDS.en): Promise<void> {
  const chat = parts(frame, words)
  const { alert, retry, unsent, end } = trouble(frame, words)
  if (kind === 'stopped') {
    await expect(alert).toHaveClass('middle')
    await expect(alert.getByRole('heading')).toHaveText(words.off)
    await expect(alert.locator('p')).toHaveText(words.off2)
    await expect(chat.log).toHaveCount(0)
    await expect(chat.input).toHaveCount(0)
    await expect(chat.send).toHaveCount(0)
    await expect(chat.person).toBeVisible()
    await expect(end).toBeHidden()
    return
  }
  await expect(chat.dots).toHaveCount(0)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, SENTENCE])
  // The window's words are not the AI's.
  await expect(frame.locator('.log .msg.ai')).toHaveCount(1)
  await expect(alert).toHaveCount(1)
  if (kind === 'failed') {
    await expect(alert).toHaveClass('trouble')
    await expect(alert).toHaveText(`${words.failed}${words.retry}`)
    await expect(alert.getByRole('button', { name: words.retry, exact: true })).toBeVisible()
    await expect(unsent).toHaveCount(0)
  } else if (kind === 'slow') {
    await expect(alert).toHaveClass('trouble')
    await expect(alert).toHaveText(words.slow)
    await expect(retry).toBeVisible()
    await expect(alert.getByRole('button')).toHaveCount(0)
  } else {
    await expect(unsent).toHaveText(words.unsent)
    await expect(alert).toHaveClass('full')
    await expect(alert).toHaveText(`${words.limit}${words.go}`)
    await expect(alert.getByRole('link', { name: words.go })).toHaveAttribute('href', CONFIG.whatsapp_url)
    await expect(retry).toHaveCount(0)
  }
  await expect(end).toBeVisible()
  // Send comes back for whatever is said next.
  await chat.input.fill('Next')
  await expect(chat.send).toBeEnabled()
}

/** The next answer to POST /messages, as the browser has it. */
function answerTo(page: Page) {
  return page.waitForResponse((response) => response.url().startsWith(`${API}/messages`) && response.request().method() === 'POST')
}

/** Wait for `answer`, and a moment more for the window to read it: the clock does not move meanwhile. */
async function settled(page: Page, answer: Promise<unknown>): Promise<void> {
  await answer
  await page.waitForTimeout(200)
}

async function pausedClock(page: Page): Promise<void> {
  await page.clock.install({ time: new Date(Date.parse(NOW) - 60_000) })
  await page.clock.pauseAt(new Date(NOW))
}

/** A conversation with one sentence and its reply, then the window opened again with `before` done first. */
async function earlier(page: Page, sites: Sites, before: (bot: Chatbot) => void = () => {}) {
  const bot = setUp(sites)
  const first = parts(await opened(page))
  await ask(first, 'Hello')
  await expect(first.bubbles).toHaveCount(3)
  before(bot)
  const frame = await reopened(page)
  return { bot, frame, chat: parts(frame), seen: trouble(frame) }
}

// --- a sentence: the table of 5.1, and 403

const ROWS: [string, Failure, Kind][] = [
  ['503', 503, 'failed'],
  ['503 for being busy', { status: 503, detail: 'busy' }, 'failed'],
  ['no answer at all', null, 'failed'],
  ['403', 403, 'failed'],
  ['422', 422, 'failed'],
  ['429 with no reason', { status: 429 }, 'failed'],
  ['409 for another sentence', { status: 409, detail: 'answering_another' }, 'failed'],
  ['429 for the minute', { status: 429, detail: 'minute' }, 'slow'],
  ['429 for the day', { status: 429, detail: 'day' }, 'limit'],
  ['404', 404, 'stopped'],
  ['the framework’s 404', { status: 404, detail: 'Not Found' }, 'stopped'],
]

for (const lang of LANGS) {
  for (const [title, failure, kind] of ROWS) {
    test(`${lang}: a sentence answered with ${title} is ${kind}`, async ({ page, sites }) => {
      const words = WORDS[lang]
      const bot = setUp(sites, { 'data-lang': lang })
      bot.reply = () => failure
      const frame = await opened(page, words.launch)
      await ask(parts(frame, words), SENTENCE)
      await expect.poll(() => bot.said.length).toBe(1)
      await shows(frame, kind, words)
      expect(bot.said).toHaveLength(1)
      expect(await stored(frame)).toEqual({ [STORED]: 'credential-1' })
    })
  }
}

test('the words of what went wrong are in --wc-error, and Try again is big enough', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.reply = () => 503
  const frame = await opened(page)
  await ask(parts(frame), SENTENCE)
  const { alert, retry } = trouble(frame)
  await expect(alert).toBeVisible()
  expect(await style(alert, 'color')).toEqual(['rgb(180, 35, 24)'])
  const { height } = await box(retry)
  expect(height).toBeGreaterThanOrEqual(44)
})

for (const [title, failure, kind] of [
  ['503', 503, 'failed'],
  ['429 for the minute', { status: 429, detail: 'minute' }, 'slow'],
  ['429 for the day', { status: 429, detail: 'day' }, 'limit'],
  ['404', 404, 'stopped'],
] as [string, Failure, Kind][]) {
  test(`opening the conversation answered with ${title} is ${kind} for the sentence`, async ({ page, sites }) => {
    const bot = setUp(sites)
    bot.openFails.push(failure)
    const frame = await opened(page)
    await ask(parts(frame), SENTENCE)
    await expect.poll(() => bot.opened.length).toBe(1)
    await shows(frame, kind)
    expect(bot.said).toEqual([])
    expect(await stored(frame)).toEqual({})
  })
}

test('a sentence whose conversation could not be opened is tried again: opened then, and said', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.openFails.push(503)
  const frame = await opened(page)
  const chat = parts(frame)
  await ask(chat, SENTENCE)
  await shows(frame, 'failed')
  await trouble(frame).retry.click()
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, SENTENCE, echo(SENTENCE)])
  expect(bot.opened).toHaveLength(2)
  expect(bot.said.map((sentence) => [sentence.text, sentence.credential])).toEqual([[SENTENCE, 'credential-1']])
  expect(bot.said[0].message_id).toMatch(UUID)
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-1' })
})

// --- 401: the conversation has ended

test('401: a new conversation is opened and the sentence said once more, the same message_id with the new credential, under the note', async ({ page, sites }) => {
  const bot = setUp(sites)
  const frame = await opened(page)
  const chat = parts(frame)
  const seen = trouble(frame)
  await ask(chat, 'One')
  await expect(chat.bubbles).toHaveCount(3)
  bot.kept.clear()

  await ask(chat, SENTENCE)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, SENTENCE, echo(SENTENCE)])
  await expect(seen.note).toHaveText(WORDS.en.fresh)
  await expect(drawnInLog(frame)).toHaveClass(['note', 'msg ai', 'msg me', 'msg ai'])
  expect(await style(seen.note, 'color')).toEqual(['rgb(77, 93, 122)'])
  await expect(seen.alert).toHaveCount(0)
  await expect(seen.end).toBeVisible()
  expect(bot.opened).toHaveLength(2)
  expect(bot.said.map((sentence) => [sentence.text, sentence.credential])).toEqual([
    ['One', 'credential-1'],
    [SENTENCE, 'credential-1'],
    [SENTENCE, 'credential-2'],
  ])
  expect(bot.said[2].message_id).toBe(bot.said[1].message_id)
  expect(bot.said[1].message_id).not.toBe(bot.said[0].message_id)
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-2' })
})

test('401 again with the new credential is not tried once more: the sentence did not go through', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.reply = () => 401
  const frame = await opened(page)
  await ask(parts(frame), SENTENCE)
  await shows(frame, 'failed')
  await expect(trouble(frame).note).toHaveText(WORDS.en.fresh)
  await page.waitForTimeout(300)
  expect(bot.opened).toHaveLength(2)
  expect(bot.said.map((sentence) => sentence.credential)).toEqual(['credential-1', 'credential-2'])
  expect(bot.said[1].message_id).toBe(bot.said[0].message_id)
})

// --- 409: still being answered

test('409 for the same sentence asks again 2 seconds after, the dots and the grey Send meanwhile, and its reply is drawn as ever', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = setUp(sites)
  let busy = 2
  bot.reply = (text) => (busy-- > 0 ? STILL : { reply: echo(text) })
  const frame = await opened(page)
  const chat = parts(frame)
  const seen = trouble(frame)

  let answer = answerTo(page)
  await ask(chat, SENTENCE)
  await settled(page, answer)
  await chat.input.fill('Meanwhile')
  await page.clock.runFor(1_999)
  await page.waitForTimeout(200)
  expect(bot.said).toHaveLength(1)
  await expect(chat.dots).toBeVisible()
  await expect(chat.send).toBeDisabled()
  await expect(seen.alert).toHaveCount(0)

  answer = answerTo(page)
  await page.clock.runFor(1)
  await settled(page, answer)
  expect(bot.said).toHaveLength(2)
  await expect(chat.dots).toBeVisible()
  await expect(chat.send).toBeDisabled()

  await page.clock.runFor(2_000)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, SENTENCE, echo(SENTENCE)])
  await expect(chat.dots).toHaveCount(0)
  await expect(seen.alert).toHaveCount(0)
  await expect(chat.send).toBeEnabled()
  expect(bot.said).toHaveLength(3)
  expect(new Set(bot.said.map((sentence) => sentence.message_id)).size).toBe(1)
})

test('409 for the same sentence for 60 seconds from the first: it did not go through, and Try again says it with the same message_id', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = setUp(sites)
  let busy = true
  bot.reply = (text) => (busy ? STILL : { reply: echo(text) })
  const frame = await opened(page)
  const chat = parts(frame)
  const seen = trouble(frame)

  let answer = answerTo(page)
  await ask(chat, SENTENCE)
  await settled(page, answer)
  // The one asked 2 seconds after is answered 58 seconds after the first.
  answer = answerTo(page)
  await page.clock.runFor(58_000)
  await settled(page, answer)
  expect(bot.said).toHaveLength(2)

  await page.clock.runFor(1_999)
  await page.waitForTimeout(200)
  expect(bot.said).toHaveLength(2)
  await expect(chat.dots).toBeVisible()
  await expect(seen.alert).toHaveCount(0)

  answer = answerTo(page)
  await page.clock.runFor(1)
  await settled(page, answer)
  await shows(frame, 'failed')
  expect(bot.said).toHaveLength(3)
  await page.clock.runFor(10_000)
  await page.waitForTimeout(200)
  expect(bot.said).toHaveLength(3)

  busy = false
  await seen.retry.click()
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, SENTENCE, echo(SENTENCE)])
  expect(bot.said).toHaveLength(4)
  expect(new Set(bot.said.map((sentence) => sentence.message_id)).size).toBe(1)
})

// --- trying again

for (const [kind, failure] of [
  ['failed', 503],
  ['slow', { status: 429, detail: 'minute' }],
] as ['failed' | 'slow', Failure][]) {
  test(`${kind}: Try again says the same words with the same message_id, and the focus goes to the input`, async ({ page, sites }) => {
    const bot = setUp(sites)
    let first = true
    bot.reply = (text) => {
      if (!first) return { reply: echo(text) }
      first = false
      return failure
    }
    const frame = await opened(page)
    const chat = parts(frame)
    const seen = trouble(frame)
    await ask(chat, SENTENCE)
    await shows(frame, kind)
    await seen.retry.click()
    await expect(chat.bubbles).toHaveText([CONFIG.greeting, SENTENCE, echo(SENTENCE)])
    await expect(seen.alert).toHaveCount(0)
    await expect(seen.retry).toHaveCount(0)
    await expect(seen.unsent).toHaveCount(0)
    expect(await active(frame)).toBe('textarea')
    expect(bot.said).toHaveLength(2)
    expect(bot.said[1]).toEqual(bot.said[0])
  })

  test(`${kind}: another sentence said after takes its Try again away, and only "Not sent" stays under it`, async ({ page, sites }) => {
    const bot = setUp(sites)
    bot.reply = (text) => (text === SENTENCE ? failure : { reply: echo(text) })
    const frame = await opened(page)
    const chat = parts(frame)
    const seen = trouble(frame)
    await ask(chat, SENTENCE)
    await shows(frame, kind)
    await chat.input.press('Enter')
    await expect(chat.bubbles).toHaveText([CONFIG.greeting, SENTENCE, 'Next', echo('Next')])
    await expect(drawnInLog(frame)).toHaveClass(['msg ai', 'msg me', 'trouble', 'msg me', 'msg ai'])
    await expect(seen.unsent).toHaveText(WORDS.en.unsent)
    await expect(seen.retry).toHaveCount(0)
    await expect(seen.alert).toHaveCount(0)
    expect(bot.said.map((sentence) => sentence.text)).toEqual([SENTENCE, 'Next'])
    expect(bot.said[1].message_id).not.toBe(bot.said[0].message_id)
  })
}

test('limit: no Try again, the WhatsApp button; what is said after is said, the limit kept above it', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.reply = (text) => (text === SENTENCE ? { status: 429, detail: 'day' } : { reply: echo(text) })
  const frame = await opened(page)
  const chat = parts(frame)
  const seen = trouble(frame)
  await ask(chat, SENTENCE)
  await shows(frame, 'limit')
  await expect(chat.go).toHaveAttribute('target', '_blank')
  await expect(chat.go).toHaveAttribute('rel', 'noopener noreferrer')
  await chat.input.press('Enter')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, SENTENCE, 'Next', echo('Next')])
  await expect(drawnInLog(frame)).toHaveClass(['msg ai', 'msg me', 'trouble', 'full', 'msg me', 'msg ai'])
  await expect(seen.unsent).toHaveText(WORDS.en.unsent)
  await expect(seen.retry).toHaveCount(0)
})

test('limit with no WhatsApp number says so with no button', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.config = { ...CONFIG, whatsapp_url: null }
  bot.reply = () => ({ status: 429, detail: 'day' })
  const frame = await opened(page)
  await ask(parts(frame), SENTENCE)
  await expect(trouble(frame).alert).toHaveText(WORDS.en.limit)
  await expect(frame.getByRole('link')).toHaveCount(1)
  await expect(frame.getByRole('link', { name: WORDS.en.privacy })).toBeVisible()
})

// --- reading an earlier conversation back

for (const [title, failure] of [
  ['503', 503],
  ['no answer at all', null],
] as [string, Failure][]) {
  test(`an earlier conversation answered with ${title} is lost: its credential kept, no greeting, Send grey; Try again draws it`, async ({ page, sites }) => {
    const { bot, frame, chat, seen } = await earlier(page, sites, (server) => server.recallFails.push(failure))
    await expect(seen.alert).toHaveClass('full')
    await expect(seen.alert).toHaveText(`${WORDS.en.lost}${WORDS.en.retry}`)
    await expect(chat.bubbles).toHaveCount(0)
    await expect(chat.chips).toHaveCount(0)
    await expect(seen.note).toHaveCount(0)
    await expect(chat.person).toBeVisible()
    expect(await stored(frame)).toEqual({ [STORED]: 'credential-1' })
    // Something was said before: End chat is there.
    await expect(seen.end).toBeVisible()
    await chat.input.fill('More')
    await expect(chat.send).toBeDisabled()
    await chat.input.press('Enter')
    expect(bot.said).toHaveLength(1)

    await seen.retry.click()
    await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Hello', echo('Hello')])
    await expect(seen.alert).toHaveCount(0)
    await expect(chat.chips).toHaveCount(0)
    await expect(chat.input).toHaveValue('More')
    await expect(chat.send).toBeEnabled()
    expect(bot.recalls).toEqual(['credential-1', 'credential-1'])
    expect(await active(frame)).toBe('textarea')
  })
}

test('an earlier conversation lost and lost again on Try again stays lost', async ({ page, sites }) => {
  const { bot, seen, chat } = await earlier(page, sites, (server) => server.recallFails.push(503, null))
  await expect(seen.alert).toBeVisible()
  await seen.retry.click()
  await expect.poll(() => bot.recalls).toHaveLength(2)
  await expect(seen.alert).toHaveText(`${WORDS.en.lost}${WORDS.en.retry}`)
  await expect(chat.bubbles).toHaveCount(0)
  await expect(chat.send).toBeDisabled()
})

test('an earlier conversation answered with 404 is stopped', async ({ page, sites }) => {
  const { frame } = await earlier(page, sites, (server) => server.recallFails.push(404))
  await shows(frame, 'stopped')
})

test('an earlier conversation answered with 401 starts afresh: the credential gone, the note, the greeting and the quick questions', async ({ page, sites }) => {
  const { bot, frame, chat, seen } = await earlier(page, sites, (server) => server.kept.clear())
  await expect(drawnInLog(frame)).toHaveClass(['note', 'msg ai', 'chips'])
  await expect(seen.note).toHaveText(WORDS.en.fresh)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.chips).toHaveText(CONFIG.quick_questions)
  await expect(seen.alert).toHaveCount(0)
  await expect(seen.end).toBeHidden()
  expect(await stored(frame)).toEqual({})
  await ask(chat, 'Again')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Again', echo('Again')])
  expect(bot.said[bot.said.length - 1].credential).toBe('credential-2')
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-2' })
})

// --- ending the conversation

test('End chat is there once something is said; asked first, the question is done by keyboard, keeps the focus, and Esc closes it, then the window', async ({ page, sites }) => {
  const bot = setUp(sites)
  const frame = await opened(page)
  const chat = parts(frame)
  const seen = trouble(frame)
  await expect(seen.end).toBeHidden()
  await ask(chat, 'Hello')
  await expect(chat.bubbles).toHaveCount(3)
  await expect(seen.end).toBeVisible()

  await seen.end.focus()
  await page.keyboard.press('Enter')
  await expect(seen.sure).toBeVisible()
  await expect(seen.sure.getByRole('heading')).toHaveText(WORDS.en.sure)
  await expect(seen.sure.locator('p')).toHaveText(WORDS.en.sure2)
  await expect(seen.sure.getByRole('button')).toHaveText([WORDS.en.end, WORDS.en.keep])
  expect(await style(frame.locator('.veil'), 'background-color')).toEqual(['rgba(15, 27, 51, 0.45)'])
  expect(await active(frame)).toBe('button.no')
  await page.keyboard.press('Tab')
  expect(await active(frame)).toBe('button.yes')
  await page.keyboard.press('Tab')
  expect(await active(frame)).toBe('button.no')
  await page.keyboard.press('Shift+Tab')
  expect(await active(frame)).toBe('button.yes')
  await page.keyboard.press('Shift+Tab')
  expect(await active(frame)).toBe('button.no')

  // Away from the window and back, the focus is still in the question.
  await page.getByRole('textbox', { name: 'Somewhere else' }).click()
  await expect.poll(() => frame.evaluate(() => document.hasFocus())).toBe(false)
  await iframe(page).focus()
  await expect.poll(() => frame.evaluate(() => document.hasFocus())).toBe(true)
  expect(await active(frame)).toBe('button.no')
  await page.keyboard.press('Tab')
  expect(await active(frame)).toBe('button.yes')

  // Esc: the question first, the focus back on End chat, the window still open.
  await page.keyboard.press('Escape')
  await expect(seen.sure).toHaveCount(0)
  expect(await active(frame)).toBe('button.plain')
  await expect(iframe(page)).toBeVisible()
  expect(await heardFromWindow(page)).toBe(1)
  await expect(chat.bubbles).toHaveCount(3)
  expect(bot.ended).toEqual([])
  // Then the window.
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toBeHidden()
  await heard(page, CHAT, 2)

  await page.getByRole('button', { name: WORDS.en.launch }).click()
  await expect(iframe(page)).toBeVisible()
  await seen.end.focus()
  await page.keyboard.press('Enter')
  await expect(seen.sure).toBeVisible()
  await page.keyboard.press('Tab')
  expect(await active(frame)).toBe('button.yes')
  await page.keyboard.press('Enter')
  await expect(seen.sure).toHaveCount(0)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.chips).toHaveText(CONFIG.quick_questions)
  await expect(seen.end).toBeHidden()
  await expect(seen.note).toHaveCount(0)
  expect(await stored(frame)).toEqual({})
  expect(await active(frame)).toBe('textarea')
  await expect.poll(() => bot.ended).toEqual(['credential-1'])

  // What is said next is a new conversation.
  await ask(chat, 'Again')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Again', echo('Again')])
  expect(bot.opened).toHaveLength(2)
  expect(bot.said[bot.said.length - 1].credential).toBe('credential-2')
})

test('Keep chatting closes the question, the focus back on End chat, and nothing ended', async ({ page, sites }) => {
  const bot = setUp(sites)
  const frame = await opened(page)
  const chat = parts(frame)
  const seen = trouble(frame)
  await ask(chat, 'Hello')
  await expect(chat.bubbles).toHaveCount(3)
  await seen.end.click()
  await seen.sure.getByRole('button', { name: WORDS.en.keep }).click()
  await expect(seen.sure).toHaveCount(0)
  expect(await active(frame)).toBe('button.plain')
  await expect(chat.bubbles).toHaveCount(3)
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-1' })
  expect(bot.ended).toEqual([])
  // Nothing in the window is left out of reach.
  await chat.input.fill('More')
  await chat.send.click()
  await expect(chat.bubbles).toHaveCount(5)
})

for (const [title, failure] of [
  ['answers', undefined],
  ['fails', 503],
  ['gives no answer at all', null],
] as [string, Failure | undefined][]) {
  test(`ended, the window is back at its welcome at once, not waiting for the server, which ${title}; nothing said of it after`, async ({ page, sites }) => {
    const bot = setUp(sites)
    if (failure !== undefined) bot.endFails.push(failure)
    const frame = await opened(page)
    const chat = parts(frame)
    const seen = trouble(frame)
    await ask(chat, 'Hello')
    await expect(chat.bubbles).toHaveCount(3)

    const release = bot.hold('end')
    await seen.end.click()
    await seen.sure.getByRole('button', { name: WORDS.en.end }).click()
    await expect(chat.bubbles).toHaveText([CONFIG.greeting])
    await expect(chat.chips).toHaveCount(3)
    expect(await stored(frame)).toEqual({})
    expect(await active(frame)).toBe('textarea')
    await expect.poll(() => bot.ended).toEqual(['credential-1'])

    release()
    await page.waitForTimeout(300)
    await expect(seen.alert).toHaveCount(0)
    await expect(chat.bubbles).toHaveText([CONFIG.greeting])
    await expect(chat.chips).toHaveCount(3)
  })
}

for (const [title, late, holdEnd] of [
  ['a reply', { reply: 'Too late' }, true],
  ['an error', 503, true],
  ['401, the conversation being gone', undefined, false],
] as [string, Failure | { reply: string } | undefined, boolean][]) {
  test(`${title} that comes after the end is let be`, async ({ page, sites }) => {
    const bot = setUp(sites)
    bot.reply = (text) => (text === 'Second' && late !== undefined ? late : { reply: echo(text) })
    const frame = await opened(page)
    const chat = parts(frame)
    const seen = trouble(frame)
    await ask(chat, 'Hello')
    await expect(chat.bubbles).toHaveCount(3)

    const releaseReply = bot.hold('reply')
    const releaseEnd = holdEnd ? bot.hold('end') : () => {}
    await ask(chat, 'Second')
    await expect(chat.dots).toBeVisible()
    await expect.poll(() => bot.said.length).toBe(2)
    await seen.end.click()
    await seen.sure.getByRole('button', { name: WORDS.en.end }).click()
    await expect(chat.bubbles).toHaveText([CONFIG.greeting])
    await expect(chat.dots).toHaveCount(0)
    await expect.poll(() => bot.ended).toEqual(['credential-1'])
    if (!holdEnd) await expect.poll(() => bot.kept.has('credential-1')).toBe(false)

    const answer = answerTo(page)
    releaseReply()
    await settled(page, answer)
    releaseEnd()
    await page.waitForTimeout(200)
    await expect(chat.bubbles).toHaveText([CONFIG.greeting])
    await expect(chat.chips).toHaveCount(3)
    await expect(seen.alert).toHaveCount(0)
    await expect(seen.note).toHaveCount(0)
    expect(bot.opened).toHaveLength(1)
    expect(await stored(frame)).toEqual({})
  })
}

test('ended while a sentence still being answered is asked about every 2 seconds, it is asked about no more', async ({ page, sites }) => {
  await pausedClock(page)
  const bot = setUp(sites)
  bot.reply = () => STILL
  const frame = await opened(page)
  const chat = parts(frame)
  const seen = trouble(frame)
  const answer = answerTo(page)
  await ask(chat, SENTENCE)
  await settled(page, answer)

  await seen.end.click()
  await seen.sure.getByRole('button', { name: WORDS.en.end }).click()
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await page.clock.runFor(70_000)
  await page.waitForTimeout(200)
  expect(bot.said).toHaveLength(1)
  await expect(chat.dots).toHaveCount(0)
  await expect(seen.alert).toHaveCount(0)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
})

test('a lost conversation can be ended: back at the welcome, and not read back again', async ({ page, sites }) => {
  const { bot, frame, chat, seen } = await earlier(page, sites, (server) => server.recallFails.push(503))
  await expect(seen.alert).toBeVisible()
  await seen.end.click()
  await seen.sure.getByRole('button', { name: WORDS.en.end }).click()
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.chips).toHaveCount(3)
  await expect(seen.alert).toHaveCount(0)
  expect(await stored(frame)).toEqual({})
  await expect.poll(() => bot.ended).toEqual(['credential-1'])
  await chat.input.fill('Hello again')
  await expect(chat.send).toBeEnabled()
  expect(bot.recalls).toEqual(['credential-1'])
})

test.describe('on a touch screen', () => {
  test.use({ hasTouch: true, viewport: PHONE })

  test('ended, the focus is left on the window, not the input', async ({ page, sites }) => {
    await touchScreen(page)
    const bot = setUp(sites)
    const frame = await opened(page)
    const chat = parts(frame)
    const seen = trouble(frame)
    await chat.input.fill('Hello')
    await chat.send.tap()
    await expect(chat.bubbles).toHaveCount(3)
    await seen.end.tap()
    await seen.sure.getByRole('button', { name: WORDS.en.end }).tap()
    await expect(chat.bubbles).toHaveText([CONFIG.greeting])
    expect(await active(frame)).toBe('body')
    await expect.poll(() => bot.ended).toEqual(['credential-1'])
  })
})

// --- the words in each language

for (const lang of LANGS) {
  test(`${lang}: lost, End chat and its question, and a fresh start are COPY.md's words`, async ({ page, sites }) => {
    const words = WORDS[lang]
    const bot = setUp(sites, { 'data-lang': lang })
    const first = parts(await opened(page, words.launch), words)
    await ask(first, 'Hello')
    await expect(first.bubbles).toHaveCount(3)

    bot.recallFails.push(503)
    const frame = await reopened(page, words.launch)
    const chat = parts(frame, words)
    const seen = trouble(frame, words)
    await expect(seen.alert).toHaveText(`${words.lost}${words.retry}`)
    await seen.retry.click()
    await expect(chat.bubbles).toHaveCount(3)

    await expect(seen.end).toHaveText(words.end)
    await seen.end.click()
    await expect(seen.sure.getByRole('heading')).toHaveText(words.sure)
    await expect(seen.sure.locator('p')).toHaveText(words.sure2)
    await expect(seen.sure.getByRole('button')).toHaveText([words.end, words.keep])
    await seen.sure.getByRole('button', { name: words.keep }).click()
    await expect(seen.sure).toHaveCount(0)

    bot.kept.clear()
    const again = await reopened(page, words.launch)
    await expect(trouble(again, words).note).toHaveText(words.fresh)
    await expect(parts(again, words).chips).toHaveCount(3)
  })
}
