import type { Locator } from '@playwright/test'
import {
  API,
  CHAT,
  CONFIG,
  DESKTOP,
  LANGS,
  PHONE,
  SITE_KEY,
  STORED,
  UUID,
  WORDS,
  active,
  ask,
  box,
  chatFrame,
  design,
  drawn,
  echo,
  expect,
  focused,
  fromBottom,
  heard,
  heardFromWindow,
  iframe,
  opened,
  parts,
  refused,
  refusedIn,
  reopened,
  setUp,
  stored,
  style,
  test,
  touchScreen,
  visit,
} from './widget'

// The window in the iframe (CHAT-TASK-171): backend/app/widget/frame.html,
// chat.js and chat.css read from disk and served with the frame's CSP of
// DESIGN_WEB_CHAT.md 5.3, inside the real loader on a made-up website; the
// endpoints of section 13 made up in ./widget. The words are COPY.md's and
// the colours chat.css's, both read from docs/design/web-chat/. What does not
// go through, and ending, are widgetTrouble.spec.ts's (CHAT-TASK-172).

// chat.css's variables, as the design has them.
function designVariables(): [string, string][] {
  const root = /:root\s*\{([^}]*)\}/.exec(design('chat.css'))![1]
  return [...root.matchAll(/(--wc-[a-z-]+):\s*([^;]+);/g)].map((found) => [found[1], found[2].trim()])
}

// --- opening

test('opened, it has the name, the greeting, the quick questions, the row on top and the small print, and is ready only once it has the config', async ({ page, sites }) => {
  const bot = setUp(sites)
  const release = bot.hold('config')
  await visit(page)
  await page.getByRole('button', { name: WORDS.en.launch }).click()
  const frame = await chatFrame(page)
  await expect.poll(() => bot.langs).toEqual(['en'])
  await page.waitForTimeout(300)
  expect(await heardFromWindow(page)).toBe(0)
  await expect(iframe(page)).toBeHidden()

  release()
  await expect(iframe(page)).toBeVisible()
  await heard(page, CHAT, 1)
  const chat = parts(frame)
  await expect(frame.getByRole('heading', { name: CONFIG.name })).toBeVisible()
  await expect(frame.locator('.who p')).toHaveText(WORDS.en.role)
  await expect(chat.person).toHaveAttribute('href', CONFIG.whatsapp_url)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  await expect(chat.chips).toHaveText(CONFIG.quick_questions)
  await expect(frame.locator('.notice')).toHaveText(`${WORDS.en.notice} ${WORDS.en.privacy}`)
  await expect(chat.privacy).toHaveAttribute('href', CONFIG.privacy_url)
  await expect(chat.input).toHaveValue('')
  await expect(chat.send).toBeDisabled()
  for (const link of [chat.person, chat.privacy]) {
    await expect(link).toHaveAttribute('target', '_blank')
    await expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  }
  // Only looking: no conversation, nothing kept.
  expect(bot.opened).toEqual([])
  expect(await stored(frame)).toEqual({})
  expect(bot.recalls).toEqual([])
})

for (const [title, config] of [
  ['an error', 503],
  ['no answer at all', null],
] as const) {
  test(`with ${title} for its config it never says it is ready, and draws nothing`, async ({ page, sites }) => {
    const bot = setUp(sites)
    bot.config = config
    await visit(page)
    await page.getByRole('button', { name: WORDS.en.launch }).click()
    const frame = await chatFrame(page)
    await expect.poll(() => bot.langs).toEqual(['en'])
    await page.waitForTimeout(500)
    expect(await heardFromWindow(page)).toBe(0)
    await expect(iframe(page)).toBeHidden()
    await expect(frame.locator('body > *')).toHaveCount(0)
  })
}

test('an earlier conversation read back slowly does not hold up ready; meanwhile the log is empty and Send grey, then it follows the greeting', async ({ page, sites }) => {
  const bot = setUp(sites)
  const first = parts(await opened(page))
  await ask(first, 'Hello')
  await expect(first.bubbles).toHaveText([CONFIG.greeting, 'Hello', echo('Hello')])

  const release = bot.hold('recall')
  const frame = await reopened(page)
  const chat = parts(frame)
  await expect.poll(() => bot.recalls).toEqual(['credential-1'])
  await expect(chat.person).toBeVisible()
  await expect(frame.locator('.log > *')).toHaveCount(0)
  await chat.input.fill('More')
  await expect(chat.send).toBeDisabled()
  await chat.input.press('Enter')
  expect(bot.said).toHaveLength(1)

  release()
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Hello', echo('Hello')])
  await expect(chat.chips).toHaveCount(0)
  await expect(chat.input).toHaveValue('More')
  await expect(chat.send).toBeEnabled()
})

test('an earlier conversation that has ended starts afresh: its credential is gone, and the note, the greeting and the quick questions show', async ({ page, sites }) => {
  const bot = setUp(sites)
  const first = parts(await opened(page))
  await ask(first, 'Hello')
  await expect(first.bubbles).toHaveCount(3)
  bot.kept.clear()

  const frame = await reopened(page)
  const chat = parts(frame)
  await expect(chat.chips).toHaveCount(3)
  await expect(frame.locator('.log .note')).toHaveText(WORDS.en.fresh)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])
  expect(await stored(frame)).toEqual({})
})

// --- the conversation and its credential

test('the first sentence opens the conversation, the next use its credential, each has its own UUID, and a reload brings it back', async ({ page, sites }) => {
  const bot = setUp(sites)
  const frame = await opened(page)
  const chat = parts(frame)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting])

  await ask(chat, 'One')
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'One', echo('One')])
  expect(bot.opened).toEqual([{ language: 'en' }])
  expect(await stored(frame)).toEqual({ [STORED]: 'credential-1' })

  await ask(chat, 'Two')
  await expect(chat.bubbles).toHaveCount(5)
  expect(bot.opened).toHaveLength(1)
  expect(bot.said.map((sentence) => [sentence.text, sentence.credential])).toEqual([
    ['One', 'credential-1'],
    ['Two', 'credential-1'],
  ])
  for (const sentence of bot.said) expect(sentence.message_id).toMatch(UUID)
  expect(bot.said[0].message_id).not.toBe(bot.said[1].message_id)
  for (const address of sites.requests.filter((address) => address.startsWith(API))) {
    expect(new URL(address).searchParams.get('site_key')).toBe(SITE_KEY)
  }

  const again = parts(await reopened(page))
  await expect(again.bubbles).toHaveText([CONFIG.greeting, 'One', echo('One'), 'Two', echo('Two')])
  await expect(again.chips).toHaveCount(0)
  expect(bot.recalls).toEqual(['credential-1'])
  await ask(again, 'Three')
  await expect(again.bubbles).toHaveCount(7)
  expect(bot.opened).toHaveLength(1)
  expect(bot.said[2].credential).toBe('credential-1')
})

test('where localStorage is not allowed it chats all the same, the credential in memory only', async ({ page, sites }) => {
  await page.addInitScript((chat) => {
    if (location.origin !== chat) return
    Object.defineProperty(window, 'localStorage', {
      configurable: true,
      get() {
        throw new DOMException('The operation is insecure.', 'SecurityError')
      },
    })
  }, CHAT)
  const bot = setUp(sites)
  const chat = parts(await opened(page))
  await ask(chat, 'One')
  await expect(chat.bubbles).toHaveCount(3)
  await ask(chat, 'Two')
  await expect(chat.bubbles).toHaveCount(5)
  expect(bot.opened).toHaveLength(1)
  expect(bot.said.map((sentence) => sentence.credential)).toEqual(['credential-1', 'credential-1'])

  // A reload is a new conversation.
  const again = parts(await reopened(page))
  await expect(again.chips).toHaveCount(3)
  expect(bot.recalls).toEqual([])
})

// --- saying something

test('a quick question is said as the visitor’s, and the questions are gone after, a reload too', async ({ page, sites }) => {
  const bot = setUp(sites)
  const frame = await opened(page)
  const chat = parts(frame)
  await chat.chips.nth(1).click()
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, CONFIG.quick_questions[1], echo(CONFIG.quick_questions[1])])
  expect(bot.said.map((sentence) => sentence.text)).toEqual([CONFIG.quick_questions[1]])
  await expect(chat.chips).toHaveCount(0)
  expect(await active(frame)).toBe('textarea')

  const again = parts(await reopened(page))
  await expect(again.bubbles).toHaveCount(3)
  await expect(again.chips).toHaveCount(0)
})

test('while a reply is written there are three dots and Send is grey; the visitor may type on, and Enter sends nothing until it is back', async ({ page, sites }) => {
  const bot = setUp(sites)
  const chat = parts(await opened(page))
  const release = bot.hold('reply')
  await chat.input.fill('First')
  await chat.send.click()
  await expect(chat.dots).toBeVisible()
  await expect(chat.input).toHaveValue('')
  await expect(chat.send).toBeDisabled()

  await chat.input.fill('Second')
  await expect(chat.input).toHaveValue('Second')
  await expect(chat.send).toBeDisabled()
  await chat.input.press('Enter')
  await expect(chat.input).toHaveValue('Second')
  expect(bot.said).toHaveLength(1)

  release()
  await expect(chat.dots).toHaveCount(0)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'First', echo('First')])
  await expect(chat.send).toBeEnabled()
  await chat.send.click()
  await expect(chat.bubbles).toHaveCount(5)
  expect(bot.said.map((sentence) => [sentence.text, sentence.credential])).toEqual([
    ['First', 'credential-1'],
    ['Second', 'credential-1'],
  ])
})

test('Enter sends, Shift+Enter is a new line, and the input grows with its lines', async ({ page, sites }) => {
  const bot = setUp(sites)
  const chat = parts(await opened(page))
  const height = () => chat.input.evaluate((element) => element.getBoundingClientRect().height)
  expect(await height()).toBe(44)
  await chat.input.fill('Line one')
  await chat.input.press('Shift+Enter')
  await chat.input.pressSequentially('line two')
  await expect(chat.input).toHaveValue('Line one\nline two')
  expect(bot.said).toHaveLength(0)
  expect(await height()).toBeGreaterThan(44)

  await chat.input.press('Enter')
  await expect.poll(() => bot.said.map((sentence) => sentence.text)).toEqual(['Line one\nline two'])
  await expect(chat.input).toHaveValue('')
  expect(await height()).toBe(44)
  expect(await chat.bubbles.nth(1).evaluate((element) => element.textContent)).toBe('Line one\nline two')
})

test('an Enter while an input method is choosing does not send', async ({ page, sites }) => {
  const bot = setUp(sites)
  const chat = parts(await opened(page))
  await chat.input.fill('ni hao')
  const composing: { isComposing?: boolean; keyCode?: number }[] = [{ isComposing: true }, { keyCode: 229 }]
  for (const how of composing) {
    await chat.input.evaluate((element, how) => {
      const event = new KeyboardEvent('keydown', {
        key: 'Enter',
        code: 'Enter',
        bubbles: true,
        cancelable: true,
        isComposing: how.isComposing ?? false,
      })
      if (how.keyCode !== undefined) Object.defineProperty(event, 'keyCode', { get: () => how.keyCode })
      element.dispatchEvent(event)
    }, how)
  }
  await page.waitForTimeout(200)
  expect(bot.said).toHaveLength(0)
  await expect(chat.input).toHaveValue('ni hao')

  await chat.input.press('Enter')
  await expect.poll(() => bot.said.map((sentence) => sentence.text)).toEqual(['ni hao'])
})

test.describe('on a touch screen', () => {
  test.use({ hasTouch: true, viewport: PHONE })

  test('Enter is a new line and only Send sends; opened, the focus is left on the window', async ({ page, sites }) => {
    await touchScreen(page)
    const bot = setUp(sites)
    const frame = await opened(page)
    const chat = parts(frame)
    await expect.poll(() => frame.evaluate(() => document.hasFocus())).toBe(true)
    expect(await active(frame)).toBe('body')

    await chat.input.fill('Line one')
    await chat.input.press('Enter')
    await chat.input.pressSequentially('line two')
    await expect(chat.input).toHaveValue('Line one\nline two')
    await page.waitForTimeout(200)
    expect(bot.said).toHaveLength(0)

    await chat.send.tap()
    await expect.poll(() => bot.said.map((sentence) => sentence.text)).toEqual(['Line one\nline two'])
    await expect(chat.bubbles).toHaveCount(3)
  })
})

test('a sentence that did not go through stays where it is, says so, and Send comes back', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.reply = () => 503
  const frame = await opened(page)
  const chat = parts(frame)
  await ask(chat, 'Hello?')
  await expect.poll(() => bot.said).toHaveLength(1)
  await expect(chat.dots).toHaveCount(0)
  await expect(chat.bubbles).toHaveText([CONFIG.greeting, 'Hello?'])
  await expect(frame.getByRole('alert')).toHaveText(`${WORDS.en.failed}${WORDS.en.retry}`)
  await chat.input.fill('Again')
  await expect(chat.send).toBeEnabled()
})

// --- the AI's words

test('tags, scripts and javascript: links in a reply are only text; *bold* and https links are drawn, a new tab with no referrer', async ({ page, sites }) => {
  const reply =
    '<b>Bold?</b> <script>window.ran = 1</script> <img src=x onerror="window.ran = 2"> ' +
    '[here](javascript:window.ran=3) javascript:window.ran=4\n' +
    '*Our hours* are on https://www.example.com/hours?day=mon. Not http://plain.example.com, nor *two\nlines*.'
  const bot = setUp(sites)
  bot.reply = () => ({ reply })
  const frame = await opened(page)
  const chat = parts(frame)
  await ask(chat, '*me* https://www.example.com/mine')
  await expect(chat.bubbles).toHaveCount(3)

  // The visitor's own words are never made into anything.
  expect(await chat.bubbles.nth(1).evaluate((element) => [element.childElementCount, element.textContent])).toEqual([
    0,
    '*me* https://www.example.com/mine',
  ])

  const answer = chat.bubbles.nth(2)
  expect(await answer.evaluate((element) => element.textContent)).toBe(reply.replace('*Our hours*', 'Our hours'))
  expect(await answer.evaluate((element) => Array.from(element.querySelectorAll('*'), (found) => found.tagName))).toEqual([
    'STRONG',
    'A',
  ])
  await expect(answer.locator('strong')).toHaveText('Our hours')
  const link = answer.getByRole('link')
  await expect(link).toHaveText('https://www.example.com/hours?day=mon')
  await expect(link).toHaveAttribute('href', 'https://www.example.com/hours?day=mon')
  await expect(link).toHaveAttribute('target', '_blank')
  await expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  await expect(link).toHaveAttribute('referrerpolicy', 'no-referrer')
  expect(await frame.evaluate(() => (window as unknown as { ran?: number }).ran)).toBeUndefined()
  expect(await refusedIn(frame)).toEqual([])
})

// --- a person

test('a reply for a person has the WhatsApp button under it; after a reload only its words stay, and the row on top', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.reply = (text) => (text === 'Can I speak to someone?' ? { reply: WORDS.en.human, person: true } : { reply: echo(text) })
  const frame = await opened(page)
  const chat = parts(frame)
  await ask(chat, 'What do you build?')
  await expect(chat.bubbles).toHaveCount(3)
  await expect(chat.go).toHaveCount(0)

  await ask(chat, 'Can I speak to someone?')
  await expect(chat.go).toBeVisible()
  await expect(frame.locator('.log > :last-child')).toHaveClass('wa')
  await expect(frame.locator('.msg.ai + .wa')).toHaveCount(1)
  await expect(chat.bubbles.last()).toHaveText(WORDS.en.human)
  await expect(chat.go).toHaveAttribute('href', CONFIG.whatsapp_url)
  await expect(chat.go).toHaveAttribute('target', '_blank')
  await expect(chat.go).toHaveAttribute('rel', 'noopener noreferrer')

  const again = parts(await reopened(page))
  await expect(again.bubbles).toHaveText([CONFIG.greeting, 'What do you build?', echo('What do you build?'), 'Can I speak to someone?', WORDS.en.human])
  await expect(again.go).toHaveCount(0)
  await expect(again.person).toBeVisible()
})

test('a channel with no WhatsApp number has no row on top and no button', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.config = { ...CONFIG, whatsapp_url: null }
  bot.reply = () => ({ reply: WORDS.en.human, person: true })
  const chat = parts(await opened(page))
  await ask(chat, 'Can I speak to someone?')
  await expect(chat.bubbles).toHaveCount(3)
  await expect(chat.person).toHaveCount(0)
  await expect(chat.go).toHaveCount(0)
})

// --- the words, the colours, the sizes, the CSP

for (const lang of LANGS) {
  test(`the words are COPY.md’s in ${lang}`, async ({ page, sites }) => {
    const words = WORDS[lang]
    const bot = setUp(sites, { 'data-lang': lang })
    bot.reply = () => ({ reply: words.human, person: true })
    const frame = await opened(page, words.launch)
    expect(bot.langs).toEqual([lang])
    await expect(frame.locator('html')).toHaveAttribute('lang', lang)
    expect(await frame.title()).toBe(words.launch)

    const chat = parts(frame, words)
    await expect(frame.locator('.who p')).toHaveText(words.role)
    await expect(chat.close).toHaveAttribute('aria-label', words.close)
    await expect(chat.person).toHaveText(words.person)
    await expect(chat.input).toHaveAttribute('placeholder', words.type)
    await expect(chat.input).toHaveAttribute('maxlength', '1000')
    await expect(chat.send).toHaveAttribute('aria-label', words.send)
    await expect(frame.locator('.notice')).toHaveText(`${words.notice} ${words.privacy}`)
    await expect(chat.privacy).toHaveText(words.privacy)

    const release = bot.hold('reply')
    await ask(chat, '?')
    await expect(chat.dots).toHaveAttribute('aria-label', words.typing)
    release()
    await expect(chat.go).toHaveText(words.go)
    expect(bot.opened).toEqual([{ language: lang }])
  })
}

test('the colours and sizes are chat.css’s, the dots move, and the frame’s CSP refuses nothing', async ({ page, sites }) => {
  const bot = setUp(sites)
  bot.reply = () => ({ reply: `${WORDS.en.human} *Soon* https://www.example.com/`, person: true })
  await page.setViewportSize(DESKTOP)
  const frame = await opened(page)
  const chat = parts(frame)

  const variables = designVariables()
  expect(variables.length).toBeGreaterThan(15)
  const computed = await frame.evaluate(
    (names) => names.map((name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()),
    variables.map(([name]) => name),
  )
  expect(computed).toEqual(variables.map(([, value]) => value))

  expect(await style(chat.send, 'background-color', 'color')).toEqual(['rgb(227, 233, 243)', 'rgb(77, 93, 122)'])
  expect(await style(chat.person, 'background-color', 'color', 'min-height')).toEqual(['rgb(230, 247, 237)', 'rgb(11, 92, 55)', '44px'])
  expect(await style(chat.bubbles.first(), 'background-color', 'border-radius')).toEqual(['rgb(237, 242, 251)', '16px 16px 16px 4px'])
  expect(await style(chat.chips.first(), 'color', 'border-color')).toEqual(['rgb(20, 80, 192)', 'rgb(118, 134, 165)'])
  expect(await style(chat.input, 'font-size', 'height', 'border-radius')).toEqual(['16px', '44px', '22px'])

  const release = bot.hold('reply')
  await chat.input.fill('Can I speak to someone?')
  expect(await style(chat.send, 'background-color', 'color')).toEqual(['rgb(21, 87, 224)', 'rgb(255, 255, 255)'])
  await chat.input.press('Enter')
  expect(await style(chat.dots.locator('b').first(), 'animation-name')).toEqual(['wc-dot'])
  release()
  await expect(chat.go).toBeVisible()
  expect(await style(chat.bubbles.nth(1), 'background-color', 'color')).toEqual(['rgb(21, 87, 224)', 'rgb(255, 255, 255)'])
  expect(await style(chat.go, 'background-color', 'color')).toEqual(['rgb(37, 211, 102)', 'rgb(6, 40, 26)'])
  expect(await style(chat.bubbles.last().getByRole('link'), 'color')).toEqual(['rgb(20, 80, 192)'])

  expect(await refusedIn(frame)).toEqual([])
  expect(await refused(page)).toEqual([])
})

test('with reduced motion asked for, the dots stand still', async ({ page, sites }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const bot = setUp(sites)
  const chat = parts(await opened(page))
  const release = bot.hold('reply')
  await ask(chat, 'Hello')
  await expect(chat.dots).toBeVisible()
  expect(await style(chat.dots.locator('b').first(), 'animation-name')).toEqual(['none'])
  release()
  await expect(chat.bubbles).toHaveCount(3)
})

for (const [title, viewport, frameBox] of [
  ['a desktop', DESKTOP, { x: 1016, y: 216, width: 400, height: 660 }],
  ['a phone', PHONE, { x: 0, y: 0, width: 390, height: 844 }],
] as const) {
  test(`on ${title} the window fills its frame, everything to press is big enough and the input’s words 16 pixels`, async ({ page, sites }) => {
    const bot = setUp(sites)
    bot.reply = () => ({ reply: `${WORDS.en.human} https://www.example.com/`, person: true })
    await page.setViewportSize(viewport)
    const frame = await opened(page)
    const chat = parts(frame)
    expect(await box(iframe(page))).toEqual(frameBox)
    expect(await box(frame.locator('.wc'))).toEqual(frameBox)

    const big = async (locator: Locator) => {
      const { width, height } = await box(locator)
      expect([width >= 44, height >= 44]).toEqual([true, true])
    }
    for (const chip of await chat.chips.all()) await big(chip)
    await big(chat.close)
    await big(chat.person)
    await big(chat.send)
    await big(chat.input)
    await ask(chat, 'Can I speak to someone?')
    await expect(chat.go).toBeVisible()
    await big(chat.go)
    const size = await chat.input.evaluate((element) => parseFloat(getComputedStyle(element).fontSize))
    expect(size).toBeGreaterThanOrEqual(16)
  })
}

// --- scrolling, the log, the focus

test('the log is a log; a visitor scrolled up is not pulled down by a new reply, and saying something scrolls to the bottom', async ({ page, sites }) => {
  const long = Array.from({ length: 30 }, (_, i) => `Line ${i + 1}`).join('\n')
  const bot = setUp(sites)
  bot.reply = () => ({ reply: long })
  const frame = await opened(page)
  const chat = parts(frame)
  await expect(chat.log).toHaveAttribute('role', 'log')

  await ask(chat, 'One')
  await expect(chat.bubbles).toHaveCount(3)
  await expect.poll(() => fromBottom(chat.log)).toBeLessThanOrEqual(1)

  const release = bot.hold('reply')
  await ask(chat, 'Two')
  await expect(chat.dots).toBeVisible()
  await expect.poll(() => fromBottom(chat.log)).toBeLessThanOrEqual(1)
  await chat.log.evaluate((element) => {
    element.scrollTop = 0
  })
  await drawn(frame)
  release()
  await expect(chat.bubbles).toHaveCount(5)
  await drawn(frame)
  expect(await chat.log.evaluate((element) => element.scrollTop)).toBe(0)

  await ask(chat, 'Three')
  await expect.poll(() => fromBottom(chat.log)).toBeLessThanOrEqual(1)
  await expect(chat.bubbles).toHaveCount(7)
  await drawn(frame)
  expect(await fromBottom(chat.log)).toBeLessThanOrEqual(1)
})

test('given the focus with nothing in it holding it, the input takes it; coming back it stays where it was; Esc and Close close the window', async ({ page, sites }) => {
  setUp(sites)
  const frame = await opened(page)
  const chat = parts(frame)
  await expect.poll(() => active(frame)).toBe('textarea')

  await chat.chips.first().focus()
  await page.getByRole('textbox', { name: 'Somewhere else' }).click()
  await expect.poll(() => frame.evaluate(() => document.hasFocus())).toBe(false)
  await iframe(page).focus()
  await expect.poll(() => frame.evaluate(() => document.hasFocus())).toBe(true)
  expect(await active(frame)).toBe('button.chip')

  await chat.input.focus()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toBeHidden()
  expect(await focused(page)).toBe('launch')
  await heard(page, CHAT, 2)

  await page.getByRole('button', { name: WORDS.en.launch }).click()
  await expect(iframe(page)).toBeVisible()
  await chat.close.click()
  await expect(page.getByRole('dialog')).toBeHidden()
  expect(await focused(page)).toBe('launch')
  await heard(page, CHAT, 3)
})
